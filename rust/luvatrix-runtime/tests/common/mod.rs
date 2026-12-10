//! Shared test fixtures for the RUST-04 text pipeline tests.
//!
//! `build_probe_ttf` emits a minimal but conformant TrueType font from the
//! same spec `tests/text_probe_derivation.py` builds its fontTools font
//! from: identical units-per-em, hhea metrics, advances, cmap, and
//! rectangle outlines. The fonts are project-authored synthetic test data
//! (no third-party typeface bytes), so the FFL boundary holds — nothing
//! here is ever committed as a font file, and the runtime only ever loads
//! fonts handed to it through explicit sources.
//!
//! Glyph order: [.notdef, <spec glyphs in order>].

#![allow(dead_code)]

use std::path::PathBuf;

pub const PRIMARY_FAMILY: &str = "ProbeFamily";
pub const FALLBACK_FAMILY: &str = "ProbeDejaVuSans";

pub struct ProbeGlyph {
    pub ch: char,
    pub advance: u16,
    /// Rectangle outline in font units: (x0, x1, y0, y1), y-up, origin at
    /// the baseline. `None` for the space glyph.
    pub box_rect: Option<(i16, i16, i16, i16)>,
}

pub struct ProbeFontSpec {
    pub family: &'static str,
    pub upem: u16,
    pub ascent: i16,
    pub descent: i16,
    pub line_gap: i16,
    pub weight: u16,
    pub glyphs: Vec<ProbeGlyph>,
}

pub fn primary_spec() -> ProbeFontSpec {
    ProbeFontSpec {
        family: PRIMARY_FAMILY,
        upem: 1000,
        ascent: 960,
        descent: -250,
        line_gap: 110,
        weight: 400,
        glyphs: vec![
            ProbeGlyph {
                ch: 'W',
                advance: 600,
                box_rect: Some((50, 550, 100, 750)),
            },
            ProbeGlyph {
                ch: 'A',
                advance: 520,
                box_rect: Some((0, 500, 0, 700)),
            },
            ProbeGlyph {
                ch: ' ',
                advance: 250,
                box_rect: None,
            },
        ],
    }
}

pub fn fallback_spec() -> ProbeFontSpec {
    ProbeFontSpec {
        family: FALLBACK_FAMILY,
        upem: 1000,
        ascent: 850,
        descent: -300,
        line_gap: 0,
        weight: 400,
        glyphs: vec![
            ProbeGlyph {
                ch: 'あ',
                advance: 1000,
                box_rect: Some((50, 950, 50, 850)),
            },
            ProbeGlyph {
                ch: ' ',
                advance: 250,
                box_rect: None,
            },
        ],
    }
}

fn put_u16(out: &mut Vec<u8>, v: u16) {
    out.extend_from_slice(&v.to_be_bytes());
}

fn put_i16(out: &mut Vec<u8>, v: i16) {
    out.extend_from_slice(&v.to_be_bytes());
}

fn put_u32(out: &mut Vec<u8>, v: u32) {
    out.extend_from_slice(&v.to_be_bytes());
}

/// Build the TrueType binary for a probe spec.
pub fn build_probe_ttf(spec: &ProbeFontSpec) -> Vec<u8> {
    struct Glyph {
        ch: char,
        advance: u16,
        lsb: i16,
        outline: Option<(i16, i16, i16, i16)>,
    }
    let mut glyphs: Vec<Glyph> = Vec::new();
    glyphs.push(Glyph {
        ch: '\0',
        advance: 600,
        lsb: 0,
        outline: None,
    });
    for g in &spec.glyphs {
        glyphs.push(Glyph {
            ch: g.ch,
            advance: g.advance,
            lsb: g.box_rect.map(|(x0, _, _, _)| x0).unwrap_or(0),
            outline: g.box_rect,
        });
    }
    let num_glyphs = glyphs.len() as u16;

    // ---- glyf + loca (long format) ---------------------------------------
    let mut glyf: Vec<u8> = Vec::new();
    let mut loca: Vec<u32> = Vec::with_capacity(usize::from(num_glyphs) + 1);
    for glyph in &glyphs {
        loca.push(glyf.len() as u32);
        match glyph.outline {
            // Empty glyphs are zero-length loca entries (spec-conformant).
            None => {}
            Some((x0, x1, y0, y1)) => {
                put_i16(&mut glyf, 1); // one contour
                put_i16(&mut glyf, x0); // xMin
                put_i16(&mut glyf, y0); // yMin
                put_i16(&mut glyf, x1); // xMax
                put_i16(&mut glyf, y1); // yMax
                                        // Simple glyph flags/points: 4 on-curve points, int16 deltas.
                put_u16(&mut glyf, 3); // endPtsOfContours: last point index
                put_u16(&mut glyf, 0); // instructionLength
                glyf.extend_from_slice(&[0x01; 4]);
                // All x deltas first, then all y deltas (the glyf layout).
                let pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)];
                let mut prev = 0i32;
                for (x, _y) in pts {
                    put_i16(&mut glyf, (i32::from(x) - prev) as i16);
                    prev = i32::from(x);
                }
                let mut prev = 0i32;
                for (_x, y) in pts {
                    put_i16(&mut glyf, (i32::from(y) - prev) as i16);
                    prev = i32::from(y);
                }
            }
        }
        glyf.resize(glyf.len().div_ceil(4) * 4, 0);
    }
    loca.push(glyf.len() as u32);
    let mut loca_bytes = Vec::with_capacity(loca.len() * 4);
    for offset in &loca {
        put_u32(&mut loca_bytes, *offset);
    }

    // ---- hmtx -------------------------------------------------------------
    let mut hmtx: Vec<u8> = Vec::new();
    for glyph in &glyphs {
        put_u16(&mut hmtx, glyph.advance);
        put_i16(&mut hmtx, glyph.lsb);
    }

    // ---- cmap (format 4: one idDelta segment per char + 0xFFFF sentinel) -
    let mut mapped: Vec<(u32, u16)> = glyphs
        .iter()
        .enumerate()
        .skip(1)
        .map(|(i, g)| (g.ch as u32, i as u16))
        .collect();
    mapped.sort();
    let seg_count = mapped.len() + 1;
    let subtable_len = 14 + seg_count * 8 + 2;
    let mut cmap = Vec::new();
    put_u16(&mut cmap, 0); // version
    put_u16(&mut cmap, 1); // numTables
    put_u16(&mut cmap, 3); // platformID: Windows
    put_u16(&mut cmap, 1); // encodingID: Unicode BMP
    put_u32(&mut cmap, 12); // subtable offset
    put_u16(&mut cmap, 4); // format
    put_u16(&mut cmap, subtable_len as u16); // length
    put_u16(&mut cmap, 0); // language
    put_u16(&mut cmap, seg_count as u16 * 2); // segCountX2
    let entry_selector = usize::BITS - seg_count.leading_zeros() - 1; // floor(log2(n))
                                                                      // Format 4 search fields are in u16 units: 2^floor(log2(segCount)) pairs.
    let search_range = 2u16 * (1u16 << entry_selector);
    put_u16(&mut cmap, search_range);
    put_u16(&mut cmap, entry_selector as u16);
    put_u16(&mut cmap, seg_count as u16 * 2 - search_range);
    for (code, _id) in &mapped {
        put_u16(&mut cmap, *code as u16); // endCode
    }
    put_u16(&mut cmap, 0xFFFF);
    put_u16(&mut cmap, 0); // reservedPad
    for (code, _id) in &mapped {
        put_u16(&mut cmap, *code as u16); // startCode
    }
    put_u16(&mut cmap, 0xFFFF);
    for (code, id) in &mapped {
        let delta = i64::from(*id) - i64::from(*code);
        put_u16(&mut cmap, (delta & 0xFFFF) as u16); // idDelta
    }
    put_u16(&mut cmap, 1); // sentinel idDelta (0xFFFF + 1 wraps to glyph 0)
    for _ in 0..seg_count {
        put_u16(&mut cmap, 0); // idRangeOffset: deltas apply
    }

    // ---- head ---------------------------------------------------------------
    let (x_min, y_min, x_max, y_max) = glyphs.iter().filter_map(|g| g.outline).fold(
        (i16::MAX, i16::MAX, i16::MIN, i16::MIN),
        |acc, o| {
            (
                acc.0.min(o.0),
                acc.1.min(o.2),
                acc.2.max(o.1),
                acc.3.max(o.3),
            )
        },
    );
    let (x_min, y_min, x_max, y_max) = (x_min, y_min, x_max, y_max);
    let mut head = Vec::with_capacity(54);
    put_u32(&mut head, 0x00010000); // version
    put_u32(&mut head, 0x00010000); // fontRevision
    put_u32(&mut head, 0); // checkSumAdjustment (filled at the end)
    put_u32(&mut head, 0x5F0F3CF5); // magicNumber
    put_u16(&mut head, 0x0003); // flags
    put_u16(&mut head, spec.upem);
    head.extend_from_slice(&[0u8; 16]); // created + modified
    put_i16(&mut head, x_min);
    put_i16(&mut head, y_min);
    put_i16(&mut head, x_max);
    put_i16(&mut head, y_max);
    put_u16(&mut head, 0); // macStyle
    put_u16(&mut head, 8); // lowestRecPPEM
    put_i16(&mut head, 2); // fontDirectionHint
    put_i16(&mut head, 1); // indexToLocFormat: long
    put_i16(&mut head, 0); // glyphDataFormat

    // ---- hhea ------------------------------------------------------------------
    let mut hhea = Vec::with_capacity(36);
    put_u32(&mut hhea, 0x00010000);
    put_i16(&mut hhea, spec.ascent);
    put_i16(&mut hhea, spec.descent);
    put_i16(&mut hhea, spec.line_gap);
    put_u16(
        &mut hhea,
        glyphs.iter().map(|g| g.advance).max().unwrap_or(0),
    );
    put_i16(&mut hhea, glyphs.iter().map(|g| g.lsb).min().unwrap_or(0));
    put_i16(
        &mut hhea,
        glyphs
            .iter()
            .map(|g| g.advance as i32 - g.lsb as i32)
            .min()
            .unwrap_or(0) as i16,
    );
    put_i16(&mut hhea, x_max); // xMaxExtent
    put_i16(&mut hhea, 1); // caretSlopeRise
    put_i16(&mut hhea, 0); // caretSlopeRun
    put_i16(&mut hhea, 0); // caretOffset
    hhea.extend_from_slice(&[0u8; 8]); // reserved
    put_i16(&mut hhea, 0); // metricDataFormat
    put_u16(&mut hhea, num_glyphs); // numberOfHMetrics

    // ---- maxp ----------------------------------------------------------------
    let mut maxp = Vec::with_capacity(32);
    put_u32(&mut maxp, 0x00010000);
    put_u16(&mut maxp, num_glyphs);
    put_u16(&mut maxp, 4); // maxPoints
    put_u16(&mut maxp, 1); // maxContours
    put_u16(&mut maxp, 0); // maxCompositePoints
    put_u16(&mut maxp, 0); // maxCompositeContours
    put_u16(&mut maxp, 1); // maxZones
    put_u16(&mut maxp, 0); // maxTwilightPoints
    put_u16(&mut maxp, 0); // maxStorage
    put_u16(&mut maxp, 0); // maxFunctionDefs
    put_u16(&mut maxp, 0); // maxInstructionDefs
    put_u16(&mut maxp, 0); // maxStackElements
    put_u16(&mut maxp, 0); // maxSizeOfInstructions
    put_u16(&mut maxp, 0); // maxComponentElements
    put_u16(&mut maxp, 0); // maxComponentDepth

    // ---- name -----------------------------------------------------------------
    let name_strings: [(u16, String); 4] = [
        (1, spec.family.to_string()),
        (2, "Regular".to_string()),
        (4, format!("{} Regular", spec.family)),
        (6, format!("{}-Regular", spec.family)),
    ];
    let mut name_payload: Vec<u8> = Vec::new();
    let mut records: Vec<(u16, u16, u16)> = Vec::new();
    for (id, value) in &name_strings {
        let utf16: Vec<u16> = value.encode_utf16().collect();
        records.push((*id, utf16.len() as u16 * 2, name_payload.len() as u16));
        for unit in utf16 {
            put_u16(&mut name_payload, unit);
        }
    }
    let mut name = Vec::new();
    put_u16(&mut name, 0); // format
    put_u16(&mut name, records.len() as u16);
    put_u16(&mut name, 6 + records.len() as u16 * 12); // stringOffset
    for (id, length, offset) in &records {
        put_u16(&mut name, 3); // platformID
        put_u16(&mut name, 1); // encodingID
        put_u16(&mut name, 0x0409); // languageID
        put_u16(&mut name, *id);
        put_u16(&mut name, *length);
        put_u16(&mut name, *offset);
    }
    name.extend_from_slice(&name_payload);

    // ---- post (format 3.0, no glyph names) ------------------------------------
    let mut post = Vec::with_capacity(32);
    put_u32(&mut post, 0x00030000);
    put_u32(&mut post, 0); // italicAngle (0.0)
    put_i16(&mut post, -100); // underlinePosition
    put_i16(&mut post, 50); // underlineThickness
    put_u32(&mut post, 0); // isFixedPitch
    put_u32(&mut post, 0); // minMemType42
    put_u32(&mut post, 0); // maxMemType42
    put_u32(&mut post, 0); // minMemType1
    put_u32(&mut post, 0); // maxMemType1

    // ---- OS/2 v4 -----------------------------------------------------------------
    let first_char = mapped.first().map(|(c, _)| *c).unwrap_or(0x20) as u16;
    let last_char = mapped
        .iter()
        .rev()
        .find(|(c, _)| *c != 0xFFFF)
        .map(|(c, _)| *c)
        .unwrap_or(0x20) as u16;
    let mut os2 = Vec::with_capacity(96);
    put_u16(&mut os2, 4); // version
    put_i16(&mut os2, 500); // xAvgCharWidth
    put_u16(&mut os2, spec.weight);
    put_u16(&mut os2, 5); // usWidthClass: normal
    put_u16(&mut os2, 0); // fsType: installable
    put_i16(&mut os2, 650); // sSubscriptXSize
    put_i16(&mut os2, 600); // sSubscriptYSize
    put_i16(&mut os2, 0); // sSubscriptXOffset
    put_i16(&mut os2, 75); // sSubscriptYOffset
    put_i16(&mut os2, 650); // sSuperscriptXSize
    put_i16(&mut os2, 700); // sSuperscriptYSize
    put_i16(&mut os2, 0); // sSuperscriptXOffset
    put_i16(&mut os2, 350); // sSuperscriptYOffset
    put_i16(&mut os2, 50); // sStrikeoutSize
    put_i16(&mut os2, 300); // sStrikeoutPosition
    put_i16(&mut os2, 0); // sFamilyClass
    os2.extend_from_slice(&[0u8; 10]); // panose
    put_u32(&mut os2, 1); // ulUnicodeRange1: Basic Latin
    put_u32(&mut os2, 0); // ulUnicodeRange2
    put_u32(&mut os2, 0); // ulUnicodeRange3
    put_u32(&mut os2, 0); // ulUnicodeRange4
    os2.extend_from_slice(b"NONE"); // achVendID
    put_u16(&mut os2, 0x0040); // fsSelection: REGULAR
    put_u16(&mut os2, first_char);
    put_u16(&mut os2, last_char);
    put_i16(&mut os2, spec.ascent); // sTypoAscender
    put_i16(&mut os2, spec.descent); // sTypoDescender
    put_i16(&mut os2, spec.line_gap); // sTypoLineGap
    put_u16(&mut os2, u16::try_from(spec.ascent.max(0)).unwrap_or(0)); // usWinAscent
    put_u16(
        &mut os2,
        u16::try_from(-i32::from(spec.descent)).unwrap_or(0),
    ); // usWinDescent
    put_u32(&mut os2, 1); // ulCodePageRange1: Latin 1
    put_u32(&mut os2, 0); // ulCodePageRange2
    put_i16(&mut os2, 500); // sxHeight
    put_i16(&mut os2, 700); // sCapHeight
    put_u16(&mut os2, 0); // usDefaultChar
    put_u16(&mut os2, 32); // usBreakChar
    put_u16(&mut os2, 1); // usMaxContext

    // ---- assemble the sfnt --------------------------------------------------------
    let mut tables: Vec<(&str, Vec<u8>)> = vec![
        ("OS/2", os2),
        ("cmap", cmap),
        ("glyf", glyf),
        ("head", head),
        ("hhea", hhea),
        ("hmtx", hmtx),
        ("loca", loca_bytes),
        ("maxp", maxp),
        ("name", name),
        ("post", post),
    ];
    tables.sort_by(|a, b| a.0.cmp(b.0));

    let num_tables = tables.len();
    let entry_selector = usize::BITS - num_tables.leading_zeros() - 1;
    let search_range = 16u16 * (1u16 << entry_selector);
    let mut font: Vec<u8> = Vec::new();
    put_u32(&mut font, 0x00010000); // sfnt version
    put_u16(&mut font, num_tables as u16);
    put_u16(&mut font, search_range);
    put_u16(&mut font, entry_selector as u16);
    put_u16(&mut font, num_tables as u16 * 16 - search_range);

    let directory_size = 12 + num_tables * 16;
    let mut offset = directory_size as u32;
    let mut head_offset = 0u32;
    for (tag, data) in &tables {
        if *tag == "head" {
            head_offset = offset;
        }
        put_u32(
            &mut font,
            u32::from_be_bytes(tag.as_bytes()[0..4].try_into().unwrap()),
        );
        put_u32(&mut font, table_checksum(data));
        put_u32(&mut font, offset);
        put_u32(&mut font, data.len() as u32);
        offset += u32::try_from(data.len()).unwrap();
        offset = offset.div_ceil(4) * 4;
    }
    for (_tag, data) in &tables {
        font.extend_from_slice(data);
        let pad = (4 - data.len() % 4) % 4;
        font.resize(font.len() + pad, 0);
    }

    // checkSumAdjustment = 0xB1B0AFBA - checksum(entire font with 0 here)
    let whole = table_checksum(&font);
    let adjustment = 0xB1B0AFBA_u32.wrapping_sub(whole);
    font[(head_offset as usize) + 8..(head_offset as usize) + 12]
        .copy_from_slice(&adjustment.to_be_bytes());
    font
}

fn table_checksum(data: &[u8]) -> u32 {
    let mut sum = 0u32;
    let mut i = 0;
    while i + 4 <= data.len() {
        sum = sum.wrapping_add(u32::from_be_bytes(data[i..i + 4].try_into().unwrap()));
        i += 4;
    }
    if i < data.len() {
        let mut last = [0u8; 4];
        last[..data.len() - i].copy_from_slice(&data[i..]);
        sum = sum.wrapping_add(u32::from_be_bytes(last));
    }
    sum
}

/// Deletes the directory on Drop.
pub struct TempDirGuard(pub PathBuf);
impl Drop for TempDirGuard {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// Write the probe font set into a fresh directory: ProbeFamily-Regular.ttf,
/// ProbeFamily-Bold.ttf (the weight-700 filename hint), ProbeDejaVuSans.ttf
/// (matches the font_fallback.py "dejavusans" fallback basename pattern).
pub fn write_probe_font_dir() -> std::io::Result<(PathBuf, TempDirGuard)> {
    let dir = std::env::temp_dir().join(format!(
        "luvatrix-text-probes-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.subsec_nanos())
            .unwrap_or(0)
    ));
    std::fs::create_dir_all(&dir)?;
    let primary = build_probe_ttf(&primary_spec());
    std::fs::write(dir.join("ProbeFamily-Regular.ttf"), &primary)?;
    std::fs::write(dir.join("ProbeFamily-Bold.ttf"), &primary)?;
    let fallback = build_probe_ttf(&fallback_spec());
    std::fs::write(dir.join("ProbeDejaVuSans.ttf"), &fallback)?;
    Ok((dir.clone(), TempDirGuard(dir)))
}

/// Build a FontLibrary whose only source is a fresh probe-font directory.
/// The fonts stay on disk for the process lifetime (tests are short-lived;
/// the paths are per-process so they never collide).
pub fn probe_library() -> luvatrix_runtime::text::FontLibrary {
    let (dir, guard) = write_probe_font_dir().expect("probe font dir");
    std::mem::forget(guard);
    luvatrix_runtime::text::FontLibrary::from_dirs(&[dir])
}

/// Ergonomic `SceneNode::Text` builder for the probe suites.
pub struct TextSpec {
    text: String,
    x: f64,
    y: f64,
    font_family: String,
    font_size_px: f64,
    color: luvatrix_scene::Rgba,
    z_index: i64,
    max_width_px: Option<f64>,
    line_height_px: Option<f64>,
    letter_spacing_px: f64,
    font_weight: i64,
    align_horizontal: luvatrix_scene::AlignHorizontal,
    align_vertical: luvatrix_scene::AlignVertical,
    box_width_px: Option<f64>,
    box_height_px: Option<f64>,
}

impl TextSpec {
    pub fn new(text: &str, x: f64, y: f64) -> TextSpec {
        TextSpec {
            text: text.to_string(),
            x,
            y,
            font_family: PRIMARY_FAMILY.to_string(),
            font_size_px: 24.0,
            color: luvatrix_scene::Rgba(0, 0, 0, 255),
            z_index: 0,
            max_width_px: None,
            line_height_px: None,
            letter_spacing_px: 0.0,
            font_weight: 400,
            align_horizontal: luvatrix_scene::AlignHorizontal::Left,
            align_vertical: luvatrix_scene::AlignVertical::Top,
            box_width_px: None,
            box_height_px: None,
        }
    }

    pub fn size(mut self, size: f64) -> Self {
        self.font_size_px = size;
        self
    }

    pub fn line_height(mut self, line_height: f64) -> Self {
        self.line_height_px = Some(line_height);
        self
    }

    pub fn max_width(mut self, width: f64) -> Self {
        self.max_width_px = Some(width);
        self
    }

    pub fn letter_spacing(mut self, spacing: f64) -> Self {
        self.letter_spacing_px = spacing;
        self
    }

    pub fn weight(mut self, weight: i64) -> Self {
        self.font_weight = weight;
        self
    }

    pub fn align_h(mut self, align: luvatrix_scene::AlignHorizontal) -> Self {
        self.align_horizontal = align;
        self
    }

    pub fn align_v(mut self, align: luvatrix_scene::AlignVertical) -> Self {
        self.align_vertical = align;
        self
    }

    pub fn box_w(mut self, width: f64) -> Self {
        self.box_width_px = Some(width);
        self
    }

    pub fn box_h(mut self, height: f64) -> Self {
        self.box_height_px = Some(height);
        self
    }

    pub fn color(mut self, color: luvatrix_scene::Rgba) -> Self {
        self.color = color;
        self
    }

    pub fn build(self) -> luvatrix_scene::SceneNode {
        luvatrix_scene::SceneNode::Text {
            text: self.text,
            x: self.x,
            y: self.y,
            font_family: self.font_family,
            font_size_px: self.font_size_px,
            color_rgba: self.color,
            z_index: self.z_index,
            max_width_px: self.max_width_px,
            rotation_deg: 0.0,
            cache_key: None,
            line_height_px: self.line_height_px,
            letter_spacing_px: self.letter_spacing_px,
            font_weight: self.font_weight,
            align_horizontal: self.align_horizontal,
            align_vertical: self.align_vertical,
            box_width_px: self.box_width_px,
            box_height_px: self.box_height_px,
        }
    }
}
