//! Font resolution and shaping: the `font_fallback.py` chain policy over
//! explicit sources only (app-embedded assets + `LUVATRIX_FONT_DIRS`), with
//! cosmic-text as the shaping and rasterization engine.
//!
//! Mirror contract (stage A goldens):
//! - primary resolution mirrors `ui_frame_renderer._resolve_system_font_path`:
//!   normalized family match on file name/stem, weight file hints
//!   (400 -> "regular" .. 900 -> "black"), regular-face preference over
//!   display cuts, and the sans/mono family fallback patterns;
//! - the fallback cascade mirrors `font_fallback.fallback_font_paths`
//!   (platform-curated basenames, first candidate per pattern);
//! - coverage mirrors `ChainFont.covers` (a font covers a char when its cmap
//!   maps it to a glyph other than glyph 0);
//! - per-glyph runs mirror `font_fallback.split_runs` including the
//!   default-ignorable drop;
//! - ascent/descent mirror PIL's metric rule (ceil of the em-scaled values);
//! - when nothing resolves, the layout fails with an actionable error
//!   instead of silently falling back to a host default font.
//!
//! Deviations from the Python policy, both deliberate:
//! - sources are ONLY what the app registered plus `LUVATRIX_FONT_DIRS`
//!   (Python also scans system font dirs — the FFL boundary forbids that
//!   here);
//! - directory scans are sorted by path, where Python relies on the glob
//!   order, so resolution is deterministic on every platform.
//!
//! Shaping pins the chain's chosen font by giving every source its own
//! isolated single-font `FontSystem`: cosmic-text's family matching then
//! has exactly one candidate, so what shapes is what the chain policy
//! picked — never a host font.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;

/// Error text flowing out of the text pipeline; renderers wrap it in
/// `RenderError::Text`.
#[derive(Debug, Clone)]
pub struct TextError(pub String);

impl std::fmt::Display for TextError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "text pipeline: {}", self.0)
    }
}

impl std::error::Error for TextError {}

/// Mirrors `_MONO_FAMILY_HINTS`: a family name containing any of these
/// counts as a monospace request.
const MONO_FAMILY_HINTS: [&str; 6] = [
    "mono",
    "menlo",
    "monaco",
    "courier",
    "console",
    "typewriter",
];

/// Mirrors `_MONO_FALLBACK_PATTERNS`.
const MONO_FALLBACK_PATTERNS: [&str; 6] = [
    "comicmono",
    "menlo",
    "monaco",
    "couriernew",
    "courier",
    "dejavusansmono",
];

/// Mirrors `_SANS_FALLBACK_PATTERNS`.
const SANS_FALLBACK_PATTERNS: [&str; 7] = [
    "helveticaneue",
    "helvetica",
    "arial",
    "liberationsans",
    "freesans",
    "dejavusans",
    "notosans",
];

/// Mirrors `_DISPLAY_FACE_MARKERS` (`_pick_regular_face`).
const DISPLAY_FACE_MARKERS: [&str; 8] = [
    "bold",
    "italic",
    "oblique",
    "thin",
    "light",
    "black",
    "narrow",
    "condensed",
];

/// Mirrors `_WEIGHT_FILE_HINTS`.
fn weight_file_hint(weight: i64) -> Option<&'static str> {
    match weight {
        100 => Some("thin"),
        200 => Some("extralight"),
        300 => Some("light"),
        400 => Some("regular"),
        500 => Some("medium"),
        600 => Some("semibold"),
        700 => Some("bold"),
        800 => Some("extrabold"),
        900 => Some("black"),
        _ => None,
    }
}

/// Mirrors `_FALLBACK_BASENAMES`: the platform-curated fallback cascade.
fn fallback_basename_patterns() -> &'static [&'static str] {
    if cfg!(target_os = "macos") {
        &[
            "applesymbols",
            "hiraginosans",
            "stheiti",
            "arialunicode",
            "arial",
            "helvetica",
            "applecoloremoji",
        ]
    } else {
        &[
            "notosanssymbols2",
            "notosanssymbols",
            "dejavusans",
            "wqymicrohei",
            "notosanscjk",
            "notocoloremoji",
        ]
    }
}

/// Unicode Cf (format) ranges, mirroring `unicodedata.category(ch) == "Cf"`
/// as of the Python reference's Unicode data (derived alongside the
/// stage A goldens; see `tests/text_probe_derivation.py`).
const FORMAT_CONTROL_RANGES: [(u32, u32); 21] = [
    (0x00AD, 0x00AD),
    (0x0600, 0x0605),
    (0x061C, 0x061C),
    (0x06DD, 0x06DD),
    (0x070F, 0x070F),
    (0x0890, 0x0891),
    (0x08E2, 0x08E2),
    (0x180E, 0x180E),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x2064),
    (0x2066, 0x206F),
    (0xFEFF, 0xFEFF),
    (0xFFF9, 0xFFFB),
    (0x110BD, 0x110BD),
    (0x110CD, 0x110CD),
    (0x13430, 0x1343F),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0001, 0xE0001),
    (0xE0020, 0xE007F),
];

/// One resolved font source: the bytes (embedded or read from disk), the
/// parsed hhea metrics, and the source name used for chain/atlas keys.
#[derive(Clone)]
pub struct FontSpec {
    source: String,
    path: Option<PathBuf>,
    bytes: Arc<Vec<u8>>,
    face_index: u32,
    family: String,
    ascent_em: f64,
    descent_em: f64,
    line_gap_em: f64,
}

impl std::fmt::Debug for FontSpec {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FontSpec")
            .field("source", &self.source)
            .field("family", &self.family)
            .field("ascent_em", &self.ascent_em)
            .field("line_height_em", &self.line_height_em())
            .finish()
    }
}

impl FontSpec {
    /// The chain/atlas key: the file name for directory sources, the
    /// registered name for app-embedded byte sources.
    pub fn source(&self) -> &str {
        &self.source
    }

    /// The file path for directory sources; `None` for embedded bytes.
    pub fn path(&self) -> Option<&Path> {
        self.path.as_deref()
    }

    /// The name-table family (used to pin the shaping font inside the
    /// isolated fontdb).
    pub fn family(&self) -> &str {
        &self.family
    }

    /// hhea ascent over units-per-em (mirrors `_font_line_metrics`).
    pub fn ascent_em(&self) -> f64 {
        self.ascent_em
    }

    /// hhea natural line height `(ascent - descent + lineGap) / upem`
    /// (mirrors `_font_line_metrics`).
    pub fn line_height_em(&self) -> f64 {
        self.ascent_em - self.descent_em + self.line_gap_em
    }

    /// PIL's metric rule at a requested pixel size:
    /// `(ascent, descent)` in px with each rounded up.
    pub fn pil_ascent_descent(&self, size_px: f64) -> (f64, f64) {
        (
            (self.ascent_em * size_px).ceil(),
            (-self.descent_em * size_px).ceil(),
        )
    }

    /// Coverage mirror of `ChainFont.covers`: the cmap maps the char to a
    /// glyph other than glyph 0 (the .notdef box).
    pub fn covers(&self, ch: char) -> bool {
        match ttf_parser::Face::parse(&self.bytes, self.face_index) {
            Ok(face) => matches!(face.glyph_index(ch), Some(id) if id.0 != 0),
            Err(_) => false,
        }
    }

    /// The weight cosmic-text should match inside the isolated engine —
    /// the source is the only face there, so this is nominal.
    fn cosmic_weight(&self) -> u16 {
        400
    }

    fn from_source(
        source: String,
        path: Option<PathBuf>,
        bytes: Vec<u8>,
        face_index: u32,
    ) -> Result<FontSpec, TextError> {
        let face = ttf_parser::Face::parse(&bytes, face_index)
            .map_err(|err| TextError(format!("font source {source} failed to parse: {err}")))?;
        let upem = f64::from(face.units_per_em());
        if upem <= 0.0 {
            return Err(TextError(format!(
                "font source {source} has invalid units-per-em"
            )));
        }
        let ascent_em = f64::from(face.ascender()) / upem;
        let descent_em = f64::from(face.descender()) / upem;
        let line_gap_em = f64::from(face.line_gap()) / upem;
        let family = face
            .names()
            .into_iter()
            .filter(|name| name.name_id == ttf_parser::name_id::FAMILY)
            .find_map(|name| name.to_string())
            .unwrap_or_else(|| source.clone());
        Ok(FontSpec {
            source,
            path,
            bytes: Arc::new(bytes),
            face_index,
            family,
            ascent_em,
            descent_em,
            line_gap_em,
        })
    }
}

/// One shaped glyph: advances and offsets in em units (multiply by the
/// pixel size to scale), mirroring how cosmic-text normalizes shaped runs.
#[derive(Debug, Clone, Copy)]
pub struct ShapedGlyph {
    pub glyph_id: u16,
    pub x_advance: f64,
    pub x_offset: f64,
    pub y_offset: f64,
    /// The glyph's start byte offset into the run text (cosmic-text's
    /// cluster start) — the box-truncation uses it to rebuild the kept
    /// text prefix when a line clamps with an ellipsis.
    pub start_byte: usize,
}

/// A rasterized glyph mask: an R8 coverage image plus its placement around
/// the pen origin (`left` right of the pen, `top` above the baseline as a
/// negative value), the swash image contract.
#[derive(Debug, Clone)]
pub struct GlyphImage {
    pub left: i32,
    pub top: i32,
    pub width: u32,
    pub height: u32,
    pub data: Vec<u8>,
}

/// The resolved chain for one (family, weight): primary first, then the
/// platform-curated fallback cascade. Mirrors `font_fallback.FontChain`.
#[derive(Debug, Clone)]
pub struct FontChainSpec {
    pub fonts: Vec<FontSpec>,
}

/// Mirrors `font_fallback._is_default_ignorable`: format controls (Cf) and
/// variation selectors carry no visible glyph and are dropped before runs.
pub fn is_default_ignorable(ch: char) -> bool {
    let cp = u32::from(ch);
    if (0xFE00..=0xFE0F).contains(&cp) || (0xE0100..=0xE01EF).contains(&cp) {
        return true;
    }
    FORMAT_CONTROL_RANGES
        .iter()
        .any(|&(lo, hi)| cp >= lo && cp <= hi)
}

/// A candidate font source discovered in the registered sources.
#[derive(Clone)]
struct Candidate {
    source: String,
    path: Option<PathBuf>,
    embedded_index: Option<usize>,
}

/// One isolated shaping engine: a `FontSystem` over a single-font fontdb.
struct Engine {
    system: cosmic_text::FontSystem,
    face_id: fontdb::ID,
}

struct ChainCache {
    order: Vec<(String, i64)>,
    entries: HashMap<(String, i64), FontChainSpec>,
}

impl ChainCache {
    fn new() -> ChainCache {
        ChainCache {
            order: Vec::new(),
            entries: HashMap::new(),
        }
    }

    fn insert(&mut self, key: (String, i64), chain: FontChainSpec) {
        if !self.entries.contains_key(&key) {
            // Mirror the Python cache cap (32), evicting the oldest entry.
            if self.entries.len() >= 32 {
                if let Some(oldest) = self.order.first().cloned() {
                    self.entries.remove(&oldest);
                    self.order.remove(0);
                }
            }
            self.order.push(key.clone());
        }
        self.entries.insert(key, chain);
    }
}

struct EngineCache {
    order: Vec<String>,
    entries: HashMap<String, Engine>,
}

impl EngineCache {
    fn new() -> EngineCache {
        EngineCache {
            order: Vec::new(),
            entries: HashMap::new(),
        }
    }

    fn get_or_insert_with<F>(&mut self, key: String, build: F) -> Result<(), TextError>
    where
        F: FnOnce() -> Result<Engine, TextError>,
    {
        if self.entries.contains_key(&key) {
            return Ok(());
        }
        let engine = build()?;
        self.order.push(key.clone());
        // Bounded engine count; drop the oldest when over the cap.
        if self.entries.len() >= 64 {
            if let Some(oldest) = self.order.first().cloned() {
                self.entries.remove(&oldest);
                self.order.remove(0);
            }
        }
        self.entries.insert(key, engine);
        Ok(())
    }
}

/// The font library: explicit sources (app-embedded bytes + font dirs),
/// cached chain resolution, and the cosmic-text engines (one isolated
/// single-font `FontSystem` per source, so shaping always uses the font
/// the chain policy picked).
pub struct FontLibrary {
    embedded: Vec<(String, Arc<Vec<u8>>)>,
    dirs: Vec<PathBuf>,
    chain_cache: ChainCache,
    engines: EngineCache,
    swash: cosmic_text::SwashCache,
    candidates: Option<Vec<Candidate>>,
}

impl Default for FontLibrary {
    fn default() -> Self {
        FontLibrary::empty()
    }
}

impl FontLibrary {
    /// No sources at all — resolving any family fails. This is the FFL
    /// boundary made structural: there is no implicit system or repo scan.
    pub fn empty() -> FontLibrary {
        FontLibrary {
            embedded: Vec::new(),
            dirs: Vec::new(),
            chain_cache: ChainCache::new(),
            engines: EngineCache::new(),
            swash: cosmic_text::SwashCache::new(),
            candidates: None,
        }
    }

    /// Sources from explicit directories (app-embedded asset dirs).
    pub fn from_dirs(dirs: &[PathBuf]) -> FontLibrary {
        let mut library = FontLibrary::empty();
        for dir in dirs {
            library.add_dir(dir);
        }
        library
    }

    /// Sources from the `LUVATRIX_FONT_DIRS` environment variable
    /// (`os::pathsep`-separated, mirroring `_font_dirs`).
    pub fn from_env() -> FontLibrary {
        let mut library = FontLibrary::empty();
        let raw = std::env::var("LUVATRIX_FONT_DIRS").unwrap_or_default();
        for dir in std::env::split_paths(&raw) {
            if !dir.as_os_str().is_empty() {
                library.add_dir(&dir);
            }
        }
        library
    }

    /// Register an app-embedded font asset directory.
    pub fn add_dir(&mut self, dir: &Path) {
        self.dirs.push(dir.to_path_buf());
        self.candidates = None;
    }

    /// Register an app-embedded in-memory font (name keys the chain/atlas
    /// source). The name is matched by the same policy as file names.
    pub fn add_font_bytes(&mut self, name: &str, bytes: Vec<u8>) {
        self.embedded.push((name.to_string(), Arc::new(bytes)));
        self.candidates = None;
    }

    /// Resolve the chain for (family, weight): primary + fallbacks, mirrors
    /// `font_fallback.get_font_chain`.
    pub fn chain(&mut self, family: &str, weight: i64) -> Result<FontChainSpec, TextError> {
        let cache_key = (family.to_string(), weight);
        if let Some(chain) = self.chain_cache.entries.get(&cache_key) {
            return Ok(chain.clone());
        }
        let candidates = self.scan_candidates().to_vec();
        let primary = resolve_primary(family, weight, &candidates).ok_or_else(|| {
            TextError(format!(
                "no font found for family `{family}` (weight {weight}); register app-embedded \
                 font assets or set LUVATRIX_FONT_DIRS"
            ))
        })?;
        let primary_spec = self.load_spec(&primary)?;
        let mut fonts = vec![primary_spec];

        // The fallback cascade: platform basenames, first candidate per
        // pattern, skipping the primary itself (mirrors fallback_font_paths
        // plus the exclusion in get_font_chain). The exclusion compares
        // candidate identity, not path equality: app-embedded sources all
        // have no path, so a path-only check would starve the cascade of
        // every embedded fallback when the primary is embedded too.
        for pattern in fallback_basename_patterns() {
            let found = candidates.iter().find(|candidate| {
                let name = norm(&candidate.source);
                let stem = norm(&stem_of(&candidate.source));
                let is_primary = match (candidate.embedded_index, primary.embedded_index) {
                    (Some(a), Some(b)) => a == b,
                    (None, None) => candidate.path == primary.path,
                    _ => false,
                };
                (name.contains(pattern) || stem.contains(pattern)) && !is_primary
            });
            let Some(found) = found else { continue };
            // Unparseable fallback files are skipped, like _load_chain_font.
            if let Ok(spec) = self.load_spec(found) {
                if !fonts.iter().any(|font| font.source() == spec.source()) {
                    fonts.push(spec);
                }
            }
        }

        let chain = FontChainSpec { fonts };
        self.chain_cache.insert(cache_key, chain.clone());
        Ok(chain)
    }

    /// Shape a run with the given font (one isolated single-font engine per
    /// source, `Shaping::Advanced`), returning em-unit glyphs.
    pub fn shape_run(
        &mut self,
        font: &FontSpec,
        text: &str,
    ) -> Result<Vec<ShapedGlyph>, TextError> {
        let engine = self.engine_for(font)?;
        let attrs = cosmic_text::Attrs::new()
            .family(cosmic_text::Family::Name(font.family()))
            .weight(cosmic_text::Weight(font.cosmic_weight()));
        let attrs_list = cosmic_text::AttrsList::new(attrs);
        let shaped = cosmic_text::ShapeLine::new(
            &mut engine.system,
            text,
            &attrs_list,
            cosmic_text::Shaping::Advanced,
            8,
        );
        let mut glyphs = Vec::new();
        for span in shaped.spans {
            for word in span.words {
                for glyph in word.glyphs {
                    glyphs.push(ShapedGlyph {
                        glyph_id: glyph.glyph_id,
                        x_advance: f64::from(glyph.x_advance),
                        x_offset: f64::from(glyph.x_offset),
                        y_offset: f64::from(glyph.y_offset),
                        start_byte: glyph.start,
                    });
                }
            }
        }
        Ok(glyphs)
    }

    /// Rasterize one glyph at the requested pixel size through cosmic-text's
    /// swash cache (R8 mask). `Ok(None)` for glyphs with no rasterizable
    /// outline (spaces, empty .notdef) — the reference draws nothing there.
    pub fn rasterize_glyph(
        &mut self,
        font: &FontSpec,
        glyph_id: u16,
        size_px: f64,
    ) -> Result<Option<GlyphImage>, TextError> {
        let source = font.source().to_string();
        if !self.engines.entries.contains_key(&source) {
            let path = font.path().map(Path::to_path_buf);
            let embedded = self.embedded_bytes_for(&source);
            let engine = build_engine(path.as_deref(), &source, embedded)?;
            self.engines
                .get_or_insert_with(source.clone(), || Ok(engine))?;
        }
        // Split borrows: the engines map and the swash cache are disjoint
        // fields, and both are borrowed at once below.
        let FontLibrary { engines, swash, .. } = self;
        let engine = engines.entries.get_mut(&source).expect("engine present");
        let (cache_key, _x, _y) = cosmic_text::CacheKey::new(
            engine.face_id,
            glyph_id,
            size_px as f32,
            (0.0, 0.0),
            cosmic_text::CacheKeyFlags::empty(),
        );
        let Some(image) = swash.get_image_uncached(&mut engine.system, cache_key) else {
            return Ok(None);
        };
        let placement = image.placement;
        let data = match image.content {
            cosmic_text::SwashContent::Mask => image.data.to_vec(),
            // v0 limitation: subpixel and color content collapse to alpha
            // coverage (documented in the RUST-04 PR).
            cosmic_text::SwashContent::SubpixelMask => {
                let mut alpha = Vec::with_capacity((placement.width * placement.height) as usize);
                for px in image.data.chunks_exact(3) {
                    alpha
                        .push(((u16::from(px[0]) + u16::from(px[1]) + u16::from(px[2])) / 3) as u8);
                }
                alpha
            }
            cosmic_text::SwashContent::Color => {
                let mut alpha = Vec::with_capacity((placement.width * placement.height) as usize);
                for px in image.data.chunks_exact(4) {
                    alpha.push(px[3]);
                }
                alpha
            }
        };
        Ok(Some(GlyphImage {
            left: placement.left,
            top: placement.top,
            width: placement.width,
            height: placement.height,
            data,
        }))
    }

    fn engine_for(&mut self, font: &FontSpec) -> Result<&mut Engine, TextError> {
        let source = font.source().to_string();
        if !self.engines.entries.contains_key(&source) {
            // Snapshot the build inputs before the mutable engines borrow.
            let path = font.path().map(Path::to_path_buf);
            let embedded = self.embedded_bytes_for(font.source());
            let engine = build_engine(path.as_deref(), &source, embedded)?;
            self.engines
                .get_or_insert_with(source.clone(), || Ok(engine))?;
        }
        Ok(self
            .engines
            .entries
            .get_mut(font.source())
            .expect("engine just inserted"))
    }

    fn embedded_bytes_for(&self, source: &str) -> Option<Arc<Vec<u8>>> {
        self.embedded
            .iter()
            .find(|(name, _)| name == source)
            .map(|(_, bytes)| bytes.clone())
    }

    fn scan_candidates(&mut self) -> &[Candidate] {
        if self.candidates.is_none() {
            let mut candidates: Vec<Candidate> = Vec::new();
            for (index, (name, _bytes)) in self.embedded.iter().enumerate() {
                candidates.push(Candidate {
                    source: name.clone(),
                    path: None,
                    embedded_index: Some(index),
                });
            }
            for dir in &self.dirs {
                scan_font_dir(dir, &mut candidates);
            }
            // Sorted by source name for deterministic resolution on every
            // platform (the Python policy relies on glob order).
            candidates.sort_by(|a, b| a.source.cmp(&b.source));
            self.candidates = Some(candidates);
        }
        self.candidates.as_deref().expect("candidates present")
    }

    fn load_spec(&self, candidate: &Candidate) -> Result<FontSpec, TextError> {
        let bytes = match candidate.embedded_index {
            Some(index) => {
                let (_, bytes) = self.embedded.get(index).ok_or_else(|| {
                    TextError(format!("embedded font vanished: {}", candidate.source))
                })?;
                bytes.as_ref().clone()
            }
            None => std::fs::read(
                candidate
                    .path
                    .as_ref()
                    .ok_or_else(|| TextError(format!("no path for {}", candidate.source)))?,
            )
            .map_err(|err| TextError(format!("font {} unreadable: {err}", candidate.source)))?,
        };
        FontSpec::from_source(candidate.source.clone(), candidate.path.clone(), bytes, 0)
    }
}

/// Recursive, sorted scan for ttf/otf/ttc files (mirrors the rglob in
/// `_font_dirs`).
fn scan_font_dir(dir: &Path, out: &mut Vec<Candidate>) {
    let entries = match std::fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(_) => return,
    };
    let mut paths: Vec<PathBuf> = entries.flatten().map(|entry| entry.path()).collect();
    paths.sort();
    for path in paths {
        if path.is_dir() {
            scan_font_dir(&path, out);
            continue;
        }
        let ext = path
            .extension()
            .map(|e| e.to_string_lossy().to_lowercase())
            .unwrap_or_default();
        if matches!(ext.as_str(), "ttf" | "otf" | "ttc") {
            out.push(Candidate {
                source: path
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_default(),
                path: Some(path),
                embedded_index: None,
            });
        }
    }
}

/// `font_fallback._norm`: lower-case, spaces/dashes/underscores removed.
fn norm(text: &str) -> String {
    text.to_lowercase().replace([' ', '-', '_'], "")
}

/// `path.stem` lower-cased with spaces removed (the match-loop form).
fn stem_of(source: &str) -> String {
    let stem = source
        .rsplit_once('.')
        .map(|(stem, _)| stem)
        .unwrap_or(source);
    stem.to_lowercase().replace(' ', "")
}

/// Stem with spaces/dashes/underscores removed (the weight-hint form).
fn norm_stem_hints(source: &str) -> String {
    let stem = source
        .rsplit_once('.')
        .map(|(stem, _)| stem)
        .unwrap_or(source);
    norm(stem)
}

/// `_pick_regular_face`: prefer the regular upright face over
/// Bold/Italic/Oblique/display cuts.
fn pick_regular_face<'a>(matches: &[&'a Candidate]) -> &'a Candidate {
    for candidate in matches {
        let stem = candidate
            .source
            .rsplit_once('.')
            .map(|(stem, _)| stem)
            .unwrap_or(&candidate.source)
            .to_lowercase()
            .replace([' ', '-'], "");
        if !DISPLAY_FACE_MARKERS
            .iter()
            .any(|marker| stem.contains(marker))
        {
            return candidate;
        }
    }
    matches[0]
}

/// Mirrors `_resolve_system_font_path` over the library's explicit sources.
fn resolve_primary(family: &str, weight: i64, candidates: &[Candidate]) -> Option<Candidate> {
    let trimmed = family.trim();
    let wanted = if trimmed.is_empty() {
        "comicmono".to_string()
    } else {
        trimmed.to_lowercase().replace(' ', "")
    };
    let is_mono_request = MONO_FAMILY_HINTS.iter().any(|hint| wanted.contains(hint));
    let mut patterns: Vec<String> = vec![wanted];
    if is_mono_request {
        patterns.extend(MONO_FALLBACK_PATTERNS.iter().map(|p| p.to_string()));
    } else {
        patterns.extend(SANS_FALLBACK_PATTERNS.iter().map(|p| p.to_string()));
        patterns.extend(MONO_FALLBACK_PATTERNS.iter().map(|p| p.to_string()));
    }
    for pattern in &patterns {
        let pattern = pattern.as_str();
        let mut matches: Vec<&Candidate> = Vec::new();
        for candidate in candidates {
            let name = candidate.source.to_lowercase().replace(' ', "");
            let stem = stem_of(&candidate.source);
            if !name.contains(pattern) && !stem.contains(pattern) {
                continue;
            }
            // A sans pattern must not land on a mono cut
            // (dejavusans must not match dejavusansmono).
            if !pattern.contains("mono") && stem.contains("mono") {
                continue;
            }
            matches.push(candidate);
        }
        if !matches.is_empty() {
            if let Some(hint) = weight_file_hint(weight) {
                let hinted: Vec<&Candidate> = matches
                    .iter()
                    .copied()
                    .filter(|candidate| norm_stem_hints(&candidate.source).contains(hint))
                    .collect();
                if !hinted.is_empty() {
                    return Some(pick_regular_face(&hinted).clone());
                }
            }
            return Some(pick_regular_face(&matches).clone());
        }
    }
    // Python's last resort: any candidate at all.
    candidates.first().cloned()
}

fn build_engine(
    path: Option<&Path>,
    source: &str,
    embedded: Option<Arc<Vec<u8>>>,
) -> Result<Engine, TextError> {
    let mut database = fontdb::Database::new();
    match (path, embedded) {
        (Some(path), _) => {
            database
                .load_font_file(path)
                .map_err(|err| TextError(format!("font {source} failed to load: {err}")))?;
        }
        (None, Some(bytes)) => {
            database.load_font_data(bytes.as_ref().clone());
        }
        (None, None) => {
            return Err(TextError(format!(
                "font source {source} has neither a path nor embedded bytes"
            )));
        }
    }
    let face = database
        .faces()
        .next()
        .ok_or_else(|| TextError(format!("font {source} exposes no faces")))?;
    let face_id = face.id;
    let system = cosmic_text::FontSystem::new_with_locale_and_db("en".to_string(), database);
    Ok(Engine { system, face_id })
}
