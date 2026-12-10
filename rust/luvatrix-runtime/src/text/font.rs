//! Font resolution and shaping: the `font_fallback.py` chain policy over
//! explicit sources only (app-embedded assets + `LUVATRIX_FONT_DIRS`), with
//! cosmic-text as the shaping and rasterization engine.
//!
//! Mirror contract (stage A goldens):
//! - primary resolution mirrors `ui_frame_renderer._resolve_system_font_path`:
//!   normalized family match on file name/stem, weight file hints
//!   (400 -> "regular" .. 900 -> "black"), regular-face preference over
//!   display cuts, and the sans/mono family fallback patterns;
//! - the fallback cascade mirrors `font_fallback.fallback_font_paths`:
//!   platform-curated basenames, first candidate per pattern;
//! - coverage mirrors `ChainFont.covers` (a font covers a char when its cmap
//!   maps it to a glyph other than glyph 0);
//! - per-glyph runs mirror `font_fallback.split_runs` including the
//!   default-ignorable drop;
//! - ascent/descent mirror PIL's metric rule (ceil of the em-scaled values);
//! - when nothing resolves, the layout fails with an actionable error
//!   instead of silently falling back to a host default font.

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

    fn from_bytes(
        source: String,
        path: Option<PathBuf>,
        bytes: Vec<u8>,
        face_index: u32,
    ) -> Result<FontSpec, TextError> {
        let face = ttf_parser::Face::parse(&bytes, face_index)
            .map_err(|err| TextError(format!("font {source} failed to parse: {err}")))?;
        let upem = f64::from(face.units_per_em());
        if upem <= 0.0 {
            return Err(TextError(format!("font {source} has invalid units-per-em")));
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
    todo!("green: Cf range table + variation selector ranges")
}

/// The font library: explicit sources (app-embedded bytes + font dirs),
/// cached chain resolution, and the cosmic-text engines (one isolated
/// single-font `FontSystem` per source, so shaping always uses the font
/// the chain policy picked).
pub struct FontLibrary {
    embedded: Vec<(String, Arc<Vec<u8>>)>,
    dirs: Vec<PathBuf>,
    chain_cache: HashMap<(String, i64), FontChainSpec>,
    engines: HashMap<String, cosmic_text::FontSystem>,
    swash: cosmic_text::SwashCache,
}

impl FontLibrary {
    /// No sources at all — resolving any family fails. This is the FFL
    /// boundary made structural: there is no implicit system or repo scan.
    pub fn empty() -> FontLibrary {
        todo!("green")
    }

    /// Sources from explicit directories (app-embedded asset dirs).
    pub fn from_dirs(dirs: &[PathBuf]) -> FontLibrary {
        todo!("green")
    }

    /// Sources from the `LUVATRIX_FONT_DIRS` environment variable
    /// (`os::pathsep`-separated, mirroring `_font_dirs`).
    pub fn from_env() -> FontLibrary {
        todo!("green")
    }

    /// Register an app-embedded font asset directory.
    pub fn add_dir(&mut self, dir: &Path) {
        todo!("green")
    }

    /// Register an app-embedded in-memory font (name keys the chain/atlas
    /// source; TTC collections are loaded per face).
    pub fn add_font_bytes(&mut self, name: &str, bytes: Vec<u8>) {
        todo!("green")
    }

    /// Resolve the chain for (family, weight): primary + fallbacks, mirrors
    /// `font_fallback.get_font_chain`.
    pub fn chain(&mut self, family: &str, weight: i64) -> Result<FontChainSpec, TextError> {
        todo!("green")
    }

    /// Shape a run with the given font (one isolated single-font engine per
    /// source, `Shaping::Advanced`), returning em-unit glyphs.
    pub fn shape_run(
        &mut self,
        font: &FontSpec,
        text: &str,
    ) -> Result<Vec<ShapedGlyph>, TextError> {
        todo!("green")
    }

    /// Rasterize one glyph at the requested pixel size through cosmic-text's
    /// swash cache (R8 mask).
    pub fn rasterize_glyph(
        &mut self,
        font: &FontSpec,
        glyph_id: u16,
        size_px: f64,
    ) -> Result<GlyphImage, TextError> {
        todo!("green")
    }
}
