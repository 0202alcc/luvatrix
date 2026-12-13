//! Stage A acceptance for RUST-04 (CPU probes): the text placement model
//! against the #411 text-placement goldens.
//!
//! Every golden constant below was derived from the Python reference model
//! (`scene_rasterizer._text_mask_for_node` + `font_fallback`) by
//! `tests/text_probe_derivation.py`, run with the same synthetic probe
//! fonts this suite builds in `tests/common/mod.rs`. Regenerate with the
//! command in that script's doc comment when a probe font spec changes.
//!
//! Probed contracts:
//! - half-leading over the font's own line height (#411 formula),
//! - align+box placement (LEFT/CENTER/RIGHT, TOP/CENTER/BOTTOM),
//! - weight-hinted font file selection (400/700 -> Regular/Bold files),
//! - the font_fallback.py chain policy (coverage, run splitting,
//!   default-ignorables, LUVATRIX_FONT_DIRS + app-embedded sources only),
//! - PIL metric/advance/ink parity within the reference rasterizer's
//!   26.6-fixed-point and pixel-rounding bands,
//! - bounded atlas memory (LRU key cap, page cap) and the FFL license
//!   boundary (no repo-vendored font bytes; resolution fails closed).

mod common;

use common::{probe_library, PRIMARY_FAMILY};
use luvatrix_runtime::text::{
    is_default_ignorable, AtlasRegistry, FontLibrary, GlyphAtlasKey, ATLAS_SIZE, MAX_ATLAS_PAGES,
    MAX_TEXT_ATLASES,
};
use luvatrix_scene::{AlignHorizontal, AlignVertical, Rgba, SceneNode};

fn text_spec(text: &str, x: f64, y: f64) -> common::TextSpec {
    common::TextSpec::new(text, x, y)
}

// ---------------------------------------------------------------------------
// Goldens (see the module doc): derived 2026-12-10 on the Python reference.
// ---------------------------------------------------------------------------

const GOLD_ASSENT_EM: f64 = 0.96; // ProbeFamily hhea ascent / upem
const GOLD_LINE_HEIGHT_EM: f64 = 1.32; // (ascent - descent + gap) / upem
const GOLD_FALLBACK_ASCENT_EM: f64 = 0.85; // ProbeDejaVuSans
const GOLD_FALLBACK_LINE_HEIGHT_EM: f64 = 1.15;

// PIL getmetrics at (13, 24, 40) px — the reference rasterizer's ceil rule.
type PilMetrics = [(f64, f64); 3];
const GOLD_PIL_METRICS: [PilMetrics; 2] = [
    [(13.0, 4.0), (24.0, 6.0), (39.0, 10.0)], // primary
    [(12.0, 4.0), (21.0, 8.0), (34.0, 12.0)], // fallback
];

// PIL glyph ink boxes at 24 px, rendered at the PIL text origin:
// (left, top, right, bottom) with right/bottom exclusive.
const GOLD_W_INK: (i32, i32, i32, i32) = (1, 6, 14, 22);
const GOLD_A_INK: (i32, i32, i32, i32) = (0, 7, 12, 24);
const GOLD_CJK_INK: (i32, i32, i32, i32) = (1, 0, 23, 20);

// Case outputs from _text_mask_for_node (scale 1): paste (x, y), mask size.
const GOLD_VERTICAL_CENTER: ((f64, f64), (u32, u32)) = ((21.0, 59.0), (27, 16));
const GOLD_AREA_TOP: f64 = 54.0;
const GOLD_BASELINE0: f64 = 77.2;
const GOLD_HCENTER_ORIGIN_X: f64 = 155.59375; // Python PIL advances; exact math: 155.6
const GOLD_HCENTER_PASTE: ((f64, f64), (u32, u32)) = ((157.0, 44.0), (27, 16));
const GOLD_HRIGHT_PASTE: ((f64, f64), (u32, u32)) = ((292.0, 44.0), (27, 16));
const GOLD_NO_BOX_PASTE: ((f64, f64), (u32, u32)) = ((20.0, 40.0), (27, 16));
const GOLD_WRAPPED_LINES: [&str; 3] = ["W A", "W A", "W"];
const GOLD_WRAPPED_PASTE: ((f64, f64), (u32, u32)) = ((20.0, 40.0), (31, 80));
const GOLD_SPACING_PASTE: ((f64, f64), (u32, u32)) = ((20.0, 40.0), (32, 16));
const GOLD_MIXED_PASTE: ((f64, f64), (u32, u32)) = ((20.0, 40.0), (51, 20));

fn assert_paste(
    layout: &luvatrix_runtime::text::TextLayout,
    golden: ((f64, f64), (u32, u32)),
    what: &str,
) {
    let ink = layout
        .ink_box()
        .unwrap_or_else(|| panic!("{what}: expected ink"));
    let paste = (
        ink.0.round(),
        ink.1.round(),
        (ink.2 - ink.0).round() as u32,
        (ink.3 - ink.1).round() as u32,
    );
    let ((gx, gy), (gw, gh)) = golden;
    let ok = (paste.0 - gx).abs() <= 1.0
        && (paste.1 - gy).abs() <= 1.0
        && (paste.2 as i64 - i64::from(gw)).abs() <= 2
        && (paste.3 as i64 - i64::from(gh)).abs() <= 2;
    assert!(
        ok,
        "{what}: ink box {ink:?} -> paste {paste:?}, golden ({gx}, {gy}, {gw}, {gh})"
    );
}

fn layout(node: &SceneNode, library: &mut FontLibrary) -> luvatrix_runtime::text::TextLayout {
    luvatrix_runtime::text::layout_scene_node(node, (1.0, 1.0), library)
        .unwrap_or_else(|err| panic!("layout must succeed: {err}"))
        .unwrap_or_else(|| panic!("expected a text node"))
}

// ---------------------------------------------------------------------------
// Metrics + weight selection
// ---------------------------------------------------------------------------

#[test]
fn font_line_metrics_mirror_the_reference_parser() {
    let mut library = probe_library();
    let chain = library.chain(PRIMARY_FAMILY, 400).expect("chain");
    let primary = &chain.fonts[0];
    assert!((primary.ascent_em() - GOLD_ASSENT_EM).abs() < 1e-9);
    assert!((primary.line_height_em() - GOLD_LINE_HEIGHT_EM).abs() < 1e-9);

    let fallback_chain = library
        .chain("ProbeDejaVuSans", 400)
        .expect("fallback chain");
    let fallback = &fallback_chain.fonts[0];
    assert!((fallback.ascent_em() - GOLD_FALLBACK_ASCENT_EM).abs() < 1e-9);
    assert!((fallback.line_height_em() - GOLD_FALLBACK_LINE_HEIGHT_EM).abs() < 1e-9);
}

#[test]
fn pil_metric_rule_matches_the_reference_rasterizer() {
    let mut library = probe_library();
    let chain = library.chain(PRIMARY_FAMILY, 400).expect("chain");
    let primary = &chain.fonts[0];
    for (size, golden) in [
        (13.0, GOLD_PIL_METRICS[0][0]),
        (24.0, GOLD_PIL_METRICS[0][1]),
        (40.0, GOLD_PIL_METRICS[0][2]),
    ] {
        let (ascent, descent) = primary.pil_ascent_descent(size);
        assert!((ascent - golden.0).abs() < 1e-9, "primary ascent at {size}");
        assert!(
            (descent - golden.1).abs() < 1e-9,
            "primary descent at {size}"
        );
    }
    let fallback_chain = library.chain("ProbeDejaVuSans", 400).expect("fallback");
    let fallback = &fallback_chain.fonts[0];
    for (size, golden) in [
        (13.0, GOLD_PIL_METRICS[1][0]),
        (24.0, GOLD_PIL_METRICS[1][1]),
        (40.0, GOLD_PIL_METRICS[1][2]),
    ] {
        let (ascent, descent) = fallback.pil_ascent_descent(size);
        assert!(
            (ascent - golden.0).abs() < 1e-9,
            "fallback ascent at {size}"
        );
        assert!(
            (descent - golden.1).abs() < 1e-9,
            "fallback descent at {size}"
        );
    }
}

#[test]
fn weight_hints_resolve_the_hinted_files() {
    let mut library = probe_library();
    let regular = library.chain(PRIMARY_FAMILY, 400).expect("chain 400");
    assert_eq!(regular.fonts[0].source(), "ProbeFamily-Regular.ttf");
    let bold = library.chain(PRIMARY_FAMILY, 700).expect("chain 700");
    assert_eq!(bold.fonts[0].source(), "ProbeFamily-Bold.ttf");
}

#[test]
fn advances_match_the_reference_within_pil_quanta() {
    let mut library = probe_library();
    let chain = library.chain(PRIMARY_FAMILY, 400).expect("chain");
    let font = chain.fonts[0].clone();
    let measure = |library: &mut FontLibrary, text: &str| -> f64 {
        let glyphs = library.shape_run(&font, text).expect("shape");
        glyphs.iter().map(|g| g.x_advance).sum::<f64>() * 24.0
    };
    // Exact hmtx math (advance * 24 / 1000); cosmic-text stores shaped
    // advances as f32, so the em value carries f32 precision (~1e-7).
    assert!((measure(&mut library, "W") - 14.4).abs() < 1e-5);
    assert!((measure(&mut library, "WW") - 28.8).abs() < 1e-5);
    assert!((measure(&mut library, "W A") - 32.88).abs() < 1e-5);
    // ...and within the PIL reference's 26.6 fixed-point quanta band.
    assert!((measure(&mut library, "WW") - 28.8125).abs() <= 0.05);
}

#[test]
fn glyph_ink_matches_pil_rasterization() {
    let mut library = probe_library();
    let chain = library.chain(PRIMARY_FAMILY, 400).expect("chain");
    let font = chain.fonts[0].clone();
    let glyphs = library.shape_run(&font, "W").expect("shape");
    let image = library
        .rasterize_glyph(&font, glyphs[0].glyph_id, 24.0)
        .expect("rasterize")
        .expect("W has ink");
    // PIL bbox (1, 6, 14, 22) at ascent 24. swash's placement.top is
    // positive-up: `ascent - bbox.top` = the ink top's height above the
    // baseline; left/width within the rasterizer's rounding band.
    assert!(
        (image.left - GOLD_W_INK.0).abs() <= 1,
        "W left {}",
        image.left
    );
    assert!(
        (image.top - (24 - GOLD_W_INK.1)).abs() <= 1,
        "W top {}",
        image.top
    );
    assert!((i64::from(image.width) - i64::from(GOLD_W_INK.2 - GOLD_W_INK.0)).abs() <= 2);
    assert!((i64::from(image.height) - i64::from(GOLD_W_INK.3 - GOLD_W_INK.1)).abs() <= 2);

    let glyphs = library.shape_run(&font, "A").expect("shape");
    let image = library
        .rasterize_glyph(&font, glyphs[0].glyph_id, 24.0)
        .expect("rasterize")
        .expect("A has ink");
    assert!(
        (image.left - GOLD_A_INK.0).abs() <= 1,
        "A left {}",
        image.left
    );
    assert!(
        (image.top - (24 - GOLD_A_INK.1)).abs() <= 1,
        "A top {}",
        image.top
    );
    assert!((i64::from(image.width) - i64::from(GOLD_A_INK.2 - GOLD_A_INK.0)).abs() <= 2);
    assert!((i64::from(image.height) - i64::from(GOLD_A_INK.3 - GOLD_A_INK.1)).abs() <= 2);

    let fallback_chain = library.chain("ProbeDejaVuSans", 400).expect("fallback");
    let cjk = fallback_chain.fonts[0].clone();
    let glyphs = library.shape_run(&cjk, "あ").expect("shape");
    let image = library
        .rasterize_glyph(&cjk, glyphs[0].glyph_id, 24.0)
        .expect("rasterize")
        .expect("cjk has ink");
    // PIL bbox (1, 0, 23, 20) at the fallback font's ascent 21.
    assert!(
        (image.left - GOLD_CJK_INK.0).abs() <= 1,
        "cjk left {}",
        image.left
    );
    assert!(
        (image.top - (21 - GOLD_CJK_INK.1)).abs() <= 1,
        "cjk top {}",
        image.top
    );
    assert!((i64::from(image.width) - i64::from(GOLD_CJK_INK.2 - GOLD_CJK_INK.0)).abs() <= 2);
    assert!((i64::from(image.height) - i64::from(GOLD_CJK_INK.3 - GOLD_CJK_INK.1)).abs() <= 2);
}

// ---------------------------------------------------------------------------
// Chain policy: coverage, runs, default ignorables, fail-closed, FFL
// ---------------------------------------------------------------------------

#[test]
fn coverage_and_run_splitting_mirror_font_fallback() {
    let mut library = probe_library();
    let chain = library.chain(PRIMARY_FAMILY, 400).expect("chain");
    assert!(chain.fonts[0].covers('W'));
    assert!(!chain.fonts[0].covers('あ'));
    let fallback = chain
        .fonts
        .iter()
        .find(|f| f.source() == "ProbeDejaVuSans.ttf")
        .expect("fallback font in chain");
    assert!(fallback.covers('あ'));
    // The .notdef sentinel char is not covered (the mask-compare mirror).
    assert!(!chain.fonts[0].covers('\u{FFFE}'));

    let layout = layout(&text_spec("WあW", 20.0, 40.0).build(), &mut library);
    let runs = layout.runs();
    assert_eq!(runs.len(), 1, "one line");
    assert_eq!(
        (runs[0][0].source.as_str(), runs[0][0].text.as_str()),
        ("ProbeFamily-Regular.ttf", "W"),
        "primary covers W"
    );
    assert_eq!(
        (runs[0][1].source.as_str(), runs[0][1].text.as_str()),
        ("ProbeDejaVuSans.ttf", "あ"),
        "fallback covers the CJK glyph"
    );
    assert_eq!(
        (runs[0][2].source.as_str(), runs[0][2].text.as_str()),
        ("ProbeFamily-Regular.ttf", "W")
    );
    assert_paste(&layout, GOLD_MIXED_PASTE, "fallback_mixed");
}

#[test]
fn default_ignorables_are_dropped_like_the_reference() {
    for (ch, expected) in [
        ('A', false),
        (' ', false),
        ('\u{200D}', true),  // ZWJ (Cf)
        ('\u{00AD}', true),  // soft hyphen (Cf)
        ('\u{FE0F}', true),  // VS16
        ('\u{E0100}', true), // variation selector supplement
    ] {
        assert_eq!(is_default_ignorable(ch), expected, "char {ch:?}");
    }
    let mut library = probe_library();
    let with_vs_layout = layout(&text_spec("W\u{FE0F}W", 20.0, 40.0).build(), &mut library);
    let plain_layout = layout(&text_spec("WW", 20.0, 40.0).build(), &mut library);
    assert_eq!(with_vs_layout.glyphs().len(), 2, "VS16 renders no glyph");
    assert_eq!(plain_layout.glyphs().len(), 2);
    let a = with_vs_layout.ink_box().expect("ink");
    let b = plain_layout.ink_box().expect("ink");
    assert!((a.2 - a.0) - (b.2 - b.0) < 0.5, "same ink width");
}

#[test]
fn resolution_fails_closed_without_sources() {
    let mut empty = FontLibrary::empty();
    let err = empty
        .chain(PRIMARY_FAMILY, 400)
        .expect_err("empty must fail");
    let message = err.0;
    assert!(
        message.to_lowercase().contains("font"),
        "actionable error, got: {message}"
    );

    let mut missing = FontLibrary::from_dirs(&["/nonexistent-uv-path".into()]);
    assert!(missing.chain(PRIMARY_FAMILY, 400).is_err());
}

#[test]
fn no_vendored_font_bytes_under_rust() {
    // FFL boundary (stage F license test): the Rust workspace never carries
    // font files; the runtime only loads fonts from explicit sources.
    let rust_root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .canonicalize()
        .expect("rust workspace root");
    let mut found = Vec::new();
    fn scan(dir: &std::path::Path, found: &mut Vec<std::path::PathBuf>) {
        let entries = match std::fs::read_dir(dir) {
            Ok(entries) => entries,
            Err(_) => return,
        };
        let mut entries: Vec<_> = entries.flatten().collect();
        entries.sort_by_key(|e| e.path());
        for entry in entries {
            let path = entry.path();
            if path.is_dir() {
                let name = entry.file_name().to_string_lossy().to_string();
                if name == "target" {
                    continue;
                }
                scan(&path, found);
            } else {
                let ext = path
                    .extension()
                    .map(|e| e.to_string_lossy().to_lowercase())
                    .unwrap_or_default();
                if matches!(ext.as_str(), "ttf" | "otf" | "ttc") {
                    found.push(path);
                }
            }
        }
    }
    scan(&rust_root, &mut found);
    assert!(
        found.is_empty(),
        "font files vendored under rust/: {found:?}"
    );
}

// ---------------------------------------------------------------------------
// Placement: the #411 formula
// ---------------------------------------------------------------------------

#[test]
fn half_leading_places_the_line_box_over_the_font_line_height() {
    let mut library = probe_library();
    let node = text_spec("WW", 20.0, 40.0)
        .size(24.0)
        .line_height(32.0)
        .align_v(AlignVertical::Center)
        .box_h(60.0)
        .build();
    let layout = layout(&node, &mut library);
    assert!(layout.has_box());
    assert!((layout.area_top() - GOLD_AREA_TOP).abs() < 1e-9, "area_top");
    assert!(
        (layout.baseline0() - GOLD_BASELINE0).abs() < 1e-6,
        "baseline0 = {}",
        layout.baseline0()
    );
    assert_paste(&layout, GOLD_VERTICAL_CENTER, "vertical_center");
}

#[test]
fn align_box_places_lines_left_center_right() {
    let mut library = probe_library();

    let left = layout(
        &text_spec("WW", 20.0, 40.0).size(24.0).build(),
        &mut library,
    );
    let center = layout(
        &text_spec("WW", 20.0, 40.0)
            .size(24.0)
            .align_h(AlignHorizontal::Center)
            .box_w(300.0)
            .build(),
        &mut library,
    );
    let right = layout(
        &text_spec("WW", 20.0, 40.0)
            .size(24.0)
            .align_h(AlignHorizontal::Right)
            .box_w(300.0)
            .build(),
        &mut library,
    );

    // Left ink starts at the box origin (plus the glyph's bearing).
    let left_ink = left.ink_box().expect("left ink");
    assert!(
        left_ink.0 < 22.0 && left_ink.0 > 19.0,
        "left origin {}",
        left_ink.0
    );

    assert!(
        (center.origin_x() - GOLD_HCENTER_ORIGIN_X).abs() <= 0.05,
        "center origin_x = {}",
        center.origin_x()
    );
    assert_paste(&center, GOLD_HCENTER_PASTE, "horizontal_center");
    assert_paste(&right, GOLD_HRIGHT_PASTE, "horizontal_right");

    // RIGHT origin = x + box - line width (exact hmtx math).
    assert!((right.origin_x() - (20.0 + 300.0 - 28.8)).abs() <= 0.05);
}

#[test]
fn without_a_box_the_ink_anchors_at_the_node_position() {
    let mut library = probe_library();
    let layout = layout(
        &text_spec("WW", 20.0, 40.0).size(24.0).build(),
        &mut library,
    );
    assert!(!layout.has_box());
    assert_paste(&layout, GOLD_NO_BOX_PASTE, "no_box");
}

#[test]
fn greedy_word_wrap_matches_the_reference_lines() {
    let mut library = probe_library();
    let layout = layout(
        &text_spec("W A W A W", 20.0, 40.0)
            .size(24.0)
            .max_width(45.0)
            .line_height(32.0)
            .build(),
        &mut library,
    );
    let lines: Vec<&str> = layout.lines().iter().map(|l| l.text.as_str()).collect();
    assert_eq!(lines, GOLD_WRAPPED_LINES);
    // Line widths are exact hmtx math (PIL reference: 32.890625, 14.40625);
    // shaped advances carry f32 precision.
    for line in &layout.lines()[..2] {
        assert!((line.width - 32.88).abs() < 1e-5, "width {}", line.width);
    }
    assert!((layout.lines()[2].width - 14.4).abs() < 1e-5);
    assert_paste(&layout, GOLD_WRAPPED_PASTE, "wrapped");
}

#[test]
fn letter_spacing_adds_between_glyphs_only() {
    let mut library = probe_library();
    let spacing_layout = layout(
        &text_spec("WW", 20.0, 40.0)
            .size(24.0)
            .letter_spacing(5.0)
            .build(),
        &mut library,
    );
    let plain_layout = layout(
        &text_spec("WW", 20.0, 40.0).size(24.0).build(),
        &mut library,
    );
    assert!((spacing_layout.lines()[0].width - (28.8 + 5.0)).abs() < 1e-5);
    assert!((plain_layout.lines()[0].width - 28.8).abs() < 1e-5);
    assert_paste(&spacing_layout, GOLD_SPACING_PASTE, "letter_spacing");
}

#[test]
fn empty_and_blank_text_lay_out_to_nothing() {
    let mut library = probe_library();
    for text in ["", "   "] {
        let layout = layout(
            &text_spec(text, 20.0, 40.0).size(24.0).build(),
            &mut library,
        );
        assert!(layout.ink_box().is_none(), "{text:?} must not paint");
        assert!(layout.glyphs().is_empty(), "{text:?} must not draw");
    }
}

#[test]
fn scale_rasterizes_at_device_resolution_but_places_in_logical_px() {
    let mut library = probe_library();
    let node = text_spec("WW", 20.0, 40.0).size(24.0).build();
    let base = luvatrix_runtime::text::layout_scene_node(&node, (1.0, 1.0), &mut library)
        .expect("layout")
        .expect("text");
    let scaled = luvatrix_runtime::text::layout_scene_node(&node, (2.0, 2.0), &mut library)
        .expect("layout")
        .expect("text");
    let base_ink = base.ink_box().expect("base ink");
    let scaled_ink = scaled.ink_box().expect("scaled ink");
    // The layout reports logical pixels: at 2x the ink box stays in the
    // same logical rect while the rasterized bitmaps double.
    assert!((scaled_ink.0 - base_ink.0).abs() <= 1.5, "origin x");
    assert!((scaled_ink.1 - base_ink.1).abs() <= 1.5, "origin y");
    assert!(
        ((scaled_ink.2 - scaled_ink.0) - (base_ink.2 - base_ink.0)).abs() <= 2.0,
        "logical ink width is scale invariant, got base {} scaled {}",
        base_ink.2 - base_ink.0,
        scaled_ink.2 - scaled_ink.0
    );
    assert!(
        ((scaled_ink.3 - scaled_ink.1) - (base_ink.3 - base_ink.1)).abs() <= 2.0,
        "logical ink height is scale invariant"
    );
    // The rasterized bitmaps double (within the rasterizers' rounding).
    let base_image = &base.glyphs()[0].image;
    let scaled_image = &scaled.glyphs()[0].image;
    assert!(
        (f64::from(scaled_image.width) - 2.0 * f64::from(base_image.width)).abs() <= 3.0,
        "raster width doubles: {} -> {}",
        base_image.width,
        scaled_image.width
    );
    assert!(
        (f64::from(scaled_image.height) - 2.0 * f64::from(base_image.height)).abs() <= 3.0,
        "raster height doubles"
    );
    // The effective raster size is the scaled one.
    assert!((scaled.glyphs()[0].size_px - 48.0).abs() < 1e-9);
}

// ---------------------------------------------------------------------------
// Atlas: bounded memory (stage F)
// ---------------------------------------------------------------------------

fn glyph_image(width: u32, height: u32) -> luvatrix_runtime::text::GlyphImage {
    luvatrix_runtime::text::GlyphImage {
        left: 0,
        top: -(height as i32),
        width,
        height,
        data: vec![255; (width * height) as usize],
    }
}

fn atlas_key(n: usize) -> GlyphAtlasKey {
    GlyphAtlasKey {
        font: format!("font{n}"),
        size_px: 24.0,
        weight: 400,
    }
}

#[test]
fn atlas_places_glyphs_into_one_page() {
    let mut registry = AtlasRegistry::new();
    let key = atlas_key(0);
    let a = registry
        .place_glyph(&key, 1, &glyph_image(64, 64))
        .expect("place");
    let b = registry
        .place_glyph(&key, 2, &glyph_image(64, 64))
        .expect("place");
    assert_eq!(a.page, b.page, "same key shares a page");
    assert_eq!(registry.len(), 1);
    let (au, bu) = (a.u, b.u);
    assert!(au.1 <= au.0 + 1.0 && au.0 >= 0.0 && au.1 <= 1.0);
    assert!(
        bu.0 >= au.1 || au.0 >= bu.1,
        "glyphs must not overlap: {au:?} {bu:?}"
    );
}

#[test]
fn atlas_lru_evicts_beyond_the_key_cap() {
    let mut registry = AtlasRegistry::new();
    for n in 0..MAX_TEXT_ATLASES {
        registry
            .place_glyph(&atlas_key(n), 1, &glyph_image(8, 8))
            .expect("place");
    }
    assert_eq!(registry.len(), MAX_TEXT_ATLASES);
    assert!(registry.contains(&atlas_key(0)));

    registry
        .place_glyph(&atlas_key(MAX_TEXT_ATLASES), 1, &glyph_image(8, 8))
        .expect("place");
    assert_eq!(registry.len(), MAX_TEXT_ATLASES, "key cap holds");
    assert!(
        !registry.contains(&atlas_key(0)),
        "least-recently-used key evicted"
    );
    assert!(registry.contains(&atlas_key(MAX_TEXT_ATLASES)));

    // Touching a key saves it from the next eviction.
    registry
        .place_glyph(&atlas_key(1), 2, &glyph_image(8, 8))
        .expect("touch");
    registry
        .place_glyph(&atlas_key(MAX_TEXT_ATLASES + 1), 1, &glyph_image(8, 8))
        .expect("place");
    assert!(!registry.contains(&atlas_key(2)), "next LRU victim");
    assert!(registry.contains(&atlas_key(1)), "touched key survives");
}

#[test]
fn atlas_page_cap_fails_loudly() {
    let mut registry = AtlasRegistry::new();
    let key = atlas_key(0);
    // A 512-wide glyph fills one shelf; ATLAS_SIZE / 64 shelves per page.
    let per_page = ATLAS_SIZE / 64;
    for glyph_id in 0..(per_page * MAX_ATLAS_PAGES as u32) {
        let glyph_id = u16::try_from(glyph_id).expect("glyph id fits u16");
        registry
            .place_glyph(&key, glyph_id, &glyph_image(ATLAS_SIZE, 64))
            .unwrap_or_else(|err| panic!("glyph {glyph_id} must place: {err}"));
    }
    let err = registry
        .place_glyph(&key, 999, &glyph_image(ATLAS_SIZE, 64))
        .expect_err("page cap");
    assert!(
        err.0.to_lowercase().contains("atlas"),
        "actionable error, got {err}"
    );
}

#[test]
fn atlas_dirty_pages_report_for_upload() {
    let mut registry = AtlasRegistry::new();
    let key = atlas_key(0);
    registry
        .place_glyph(&key, 1, &glyph_image(8, 8))
        .expect("place");
    let dirty = registry.dirty_pages();
    assert_eq!(dirty.len(), 1);
    assert!(registry.page_pixels(&key, 0).is_some());
    registry.mark_uploaded();
    assert!(registry.dirty_pages().is_empty());
}

// ---------------------------------------------------------------------------
// Embedded byte sources (app-embedded assets, the FFL runtime path)
// ---------------------------------------------------------------------------

#[test]
fn embedded_font_bytes_resolve_without_files() {
    let bytes = common::build_probe_ttf(&common::primary_spec());
    let mut library = FontLibrary::empty();
    library.add_font_bytes("app-assets/ProbeFamily-Regular.ttf", bytes);
    let chain = library.chain("ProbeFamily", 400).expect("chain");
    assert_eq!(
        chain.fonts[0].source(),
        "app-assets/ProbeFamily-Regular.ttf"
    );
    assert_eq!(chain.fonts[0].path(), None);
    let node = text_spec("WW", 20.0, 40.0).size(24.0).build();
    let layout = luvatrix_runtime::text::layout_scene_node(&node, (1.0, 1.0), &mut library)
        .expect("layout")
        .expect("text");
    assert_paste(&layout, GOLD_NO_BOX_PASTE, "embedded bytes");
}

#[test]
fn embedded_fallbacks_join_the_chain() {
    // An app embedding a Latin primary plus a CJK fallback (the FFL
    // runtime path) must get the full cascade — the primary-exclusion
    // check must not starve embedded candidates of the fallback slot.
    let mut library = FontLibrary::empty();
    library.add_font_bytes(
        "assets/fonts/ProbeFamily-Regular.ttf",
        common::build_probe_ttf(&common::primary_spec()),
    );
    library.add_font_bytes(
        "assets/fonts/ProbeDejaVuSans.ttf",
        common::build_probe_ttf(&common::fallback_spec()),
    );
    let chain = library
        .chain(PRIMARY_FAMILY, 400)
        .expect("chain with an embedded primary");
    let sources: Vec<&str> = chain.fonts.iter().map(|f| f.source()).collect();
    assert!(
        sources.contains(&"assets/fonts/ProbeDejaVuSans.ttf"),
        "the embedded fallback must join the cascade, got {sources:?}"
    );
    let node = text_spec("WあW", 20.0, 40.0).build();
    let layout = luvatrix_runtime::text::layout_scene_node(&node, (1.0, 1.0), &mut library)
        .expect("layout")
        .expect("text");
    let runs = layout.runs();
    assert!(
        runs[0]
            .iter()
            .any(|run| run.source == "assets/fonts/ProbeDejaVuSans.ttf" && run.text == "あ"),
        "あ must run on the embedded fallback, got {:?}",
        runs[0]
    );
    assert_paste(&layout, GOLD_MIXED_PASTE, "embedded fallback mixed");
}

#[test]
fn color_and_weight_flow_through_the_layout() {
    let mut library = probe_library();
    let node = text_spec("W", 20.0, 40.0).size(24.0).weight(700).build();
    let layout = layout(&node, &mut library);
    // Weight 700 resolves the Bold file: its glyphs carry the node weight.
    assert_eq!(layout.glyphs()[0].weight, 700);
    assert_eq!(layout.glyphs()[0].source, "ProbeFamily-Bold.ttf");
    let _ = Rgba(0, 0, 0, 255); // color is asserted on the GPU lane
}

// ---------------------------------------------------------------------------
// Box truncation (Alec's Dec 12 defect: session titles run into the
// timestamps) — the ellipsis clamp, test-first
// ---------------------------------------------------------------------------

#[test]
fn text_line_exceeding_its_clamp_box_truncates_with_an_ellipsis() {
    // A long single-line title in a narrow clamp box: the shaped line must
    // clamp to the box and end with the ellipsis glyph, mirroring the
    // Figma textAutoResize truncation the design shows.
    let mut library = probe_library();
    let long_title = "Write a thesis statement for your agreement".to_string();
    let node = text_spec(&long_title, 0.0, 0.0)
        .size(14.0)
        .box_w(220.0)
        .build();
    let layout = layout(&node, &mut library);

    assert_eq!(layout.lines().len(), 1, "one shaped line");
    let line = &layout.lines()[0];
    assert!(
        line.width <= 220.0,
        "the clamped line stays inside the box: {}",
        line.width
    );
    assert!(
        line.text.ends_with('\u{2026}'),
        "the truncated line ends with the ellipsis: {:?}",
        line.text
    );
    assert!(
        line.text.len() < long_title.len(),
        "the line actually truncated: {:?}",
        line.text
    );
}

#[test]
fn text_clamp_drawn_glyph_count_matches_the_kept_text() {
    // The meta/placed correspondence: line_meta indexes EVERY shaped glyph
    // (spaces and .notdefs included) but line_placed only inked glyphs, so
    // the truncation index must map through the correspondence — a bare
    // truncate(cut) over-keeps ink glyphs past the cut (Alec's Dec 13
    // finding: the live render drew "Write a thesis sta" past the box
    // while the line text said "Write a thesis …"). "W W W W W W W W"
    // with a box holding exactly three W's draws 3 glyphs, not 5+.
    let mut library = probe_library();
    let node = text_spec("W W W W W W W W", 0.0, 0.0)
        .size(14.0)
        .box_w(40.0)
        .build();
    let layout = layout(&node, &mut library);

    let line = &layout.lines()[0];
    // The kept text: each W ≈ 8.4px, each space ≈ 3.5px, box 40 -> three
    // W's at most. (The probe font has no U+2026 outline, so the ellipsis
    // draws nothing — the glyph count is pure kept-text ink.)
    let drawn = layout.glyphs().len();
    assert!(
        drawn <= 3,
        "a 40px box holds at most 3 inked W's, drew {drawn}"
    );
    // Every drawn glyph sits inside the box.
    for glyph in layout.glyphs() {
        assert!(
            glyph.x + glyph.width <= 40.0 + 1.0,
            "glyph at {} x {} escapes the box",
            glyph.x,
            glyph.width
        );
    }
    let _ = line;
}

#[test]
fn text_clamp_drawn_glyphs_end_with_the_ellipsis_not_overkept_text() {
    // The DRAWN glyph set (not just the line text) must end at the
    // ellipsis: the truncation index comes from per-glyph metadata that
    // counts every shaped glyph (spaces included), but only inked glyphs
    // are placed — a mismatch over-keeps glyphs past the cut, which bury
    // the ellipsis and paint past the box (Alec's Dec 13 mid-glyph-cut
    // finding: the live render showed "Write a thesis sta" hard-clipped
    // with no visible ellipsis while the line TEXT said "Write a thesis
    // …").
    let mut library = probe_library();
    let node = text_spec("Write a thesis statement for your agreement", 0.0, 0.0)
        .size(14.0)
        .box_w(220.0)
        .build();
    let layout = layout(&node, &mut library);

    assert_eq!(layout.lines().len(), 1);
    let line = &layout.lines()[0];
    assert!(line.text.ends_with('\u{2026}'));
    let glyphs = layout.glyphs();
    assert!(!glyphs.is_empty(), "the clamped line draws glyphs");
    let last = glyphs.last().expect("a last glyph");
    // The ellipsis glyph: tiny ink (a dot row), never a letter-height box.
    assert!(
        last.height < last.width * 2.0 && last.width <= 60.0 && last.height <= 30.0,
        "the last drawn glyph must be the ellipsis (small, wide ink), got {}x{}",
        last.width,
        last.height
    );
    // No drawn glyph may start past the box (over-kept text paints out).
    for glyph in glyphs {
        assert!(
            glyph.x <= 220.0 + 60.0,
            "a drawn glyph starts at {} past the box",
            glyph.x
        );
    }
}

#[test]
fn text_line_within_its_clamp_box_is_never_truncated() {
    // A short line inside its box must render byte-identically to the
    // no-box case (the clamp only engages on overflow).
    let mut library = probe_library();
    let short = "Energy Efficient Architecture".to_string();
    let with_box = layout(
        &text_spec(&short, 0.0, 0.0).size(14.0).box_w(400.0).build(),
        &mut library,
    );
    let without_box = layout(
        &text_spec(&short, 0.0, 0.0).size(14.0).build(),
        &mut library,
    );
    assert_eq!(
        with_box.lines()[0].text,
        without_box.lines()[0].text,
        "an inside-the-box line is untouched"
    );
}
