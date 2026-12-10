//! Stage A acceptance for RUST-04 (GPU lane): headless text rendering on
//! lavapipe.
//!
//! Per the ledger row: cosmic-text-shaped glyphs render through the atlas
//! pass with one draw call per text node per atlas page, an atlas texture
//! per font/size/weight, and text participating in the retained
//! content-offset transform. These tests FAIL when no adapter is
//! available — the headless gate never skips silently.

mod common;

use common::{probe_library, TextSpec};
use luvatrix_runtime::text::layout_scene_node;
use luvatrix_runtime::{HeadlessRenderer, RenderError};
use luvatrix_scene::{Rgba, SceneDocument, SceneFrame, SceneNode};

const WIDTH: i64 = 128;
const HEIGHT: i64 = 128;

fn document(nodes: Vec<SceneNode>) -> SceneDocument {
    let mut all = vec![SceneNode::Clear {
        color_rgba: Rgba(255, 255, 255, 255),
    }];
    all.extend(nodes);
    SceneDocument {
        version: 0,
        frame: SceneFrame {
            revision: 1,
            logical_width: WIDTH,
            logical_height: HEIGHT,
            display_width: WIDTH,
            display_height: HEIGHT,
            ts_ns: 1,
            presentation_mode: None,
            content_offset_x: 0.0,
            content_offset_y: 0.0,
            retained: false,
            nodes: all,
        },
    }
}

fn renderer_with_fonts() -> HeadlessRenderer {
    let mut renderer =
        HeadlessRenderer::new(WIDTH as u32, HEIGHT as u32).expect("headless renderer");
    renderer.set_font_library(probe_library());
    renderer
}

fn pixel(rgba: &[u8], x: usize, y: usize) -> [u8; 4] {
    let index = (y * WIDTH as usize + x) * 4;
    [
        rgba[index],
        rgba[index + 1],
        rgba[index + 2],
        rgba[index + 3],
    ]
}

#[test]
fn text_scene_renders_glyphs() {
    let mut renderer = renderer_with_fonts();
    let text_document = document(vec![TextSpec::new("WW", 20.0, 40.0)
        .color(Rgba(0, 0, 0, 255))
        .build()]);
    renderer.present(&text_document).expect("present");

    let blank = document(vec![]);
    let mut blank_renderer =
        HeadlessRenderer::new(WIDTH as u32, HEIGHT as u32).expect("headless renderer");
    blank_renderer.present(&blank).expect("blank present");
    assert_ne!(
        renderer.checksum().expect("checksum"),
        blank_renderer.checksum().expect("blank checksum"),
        "text must change the frame"
    );

    let rgba = renderer.frame_rgba().expect("readback");
    // Ink anchor at (20, 40), "WW" ink ~27x16 at 24 px: probe deep inside.
    let inside = pixel(&rgba, 26, 46);
    assert!(
        inside[0] < 32 && inside[1] < 32 && inside[2] < 32,
        "glyph interior must be black, got {inside:?}"
    );
    let outside = pixel(&rgba, 10, 100);
    assert_eq!(outside, [255, 255, 255, 255], "background stays clean");
}

#[test]
fn one_draw_call_per_text_node() {
    let mut renderer = renderer_with_fonts();
    let document = document(vec![
        TextSpec::new("WW", 10.0, 20.0).build(),
        TextSpec::new("A", 10.0, 60.0).build(),
    ]);
    renderer.present(&document).expect("present");
    let stats = renderer.last_present_stats();
    assert_eq!(stats.text_draw_calls, 2, "one draw per text node");
    assert_eq!(stats.text_glyphs, 3, "W W + A");
    assert_eq!(
        stats.text_atlas_keys, 1,
        "same font/size/weight shares one atlas"
    );
}

#[test]
fn atlas_keys_track_size_and_weight() {
    let mut renderer = renderer_with_fonts();
    let document = document(vec![
        TextSpec::new("W", 10.0, 20.0).build(),
        TextSpec::new("W", 10.0, 40.0).size(13.0).build(),
        TextSpec::new("W", 10.0, 60.0).weight(700).build(),
    ]);
    renderer.present(&document).expect("present");
    let stats = renderer.last_present_stats();
    assert_eq!(stats.text_atlas_keys, 3, "one atlas per font/size/weight");
    assert_eq!(stats.text_draw_calls, 3);
}

#[test]
fn text_without_a_font_library_fails_with_an_actionable_error() {
    let mut renderer =
        HeadlessRenderer::new(WIDTH as u32, HEIGHT as u32).expect("headless renderer");
    let document = document(vec![TextSpec::new("WW", 20.0, 40.0).build()]);
    let err = renderer.present(&document).expect_err("must fail");
    assert!(
        format!("{err}").to_lowercase().contains("font"),
        "actionable error, got: {err}"
    );
}

#[test]
fn text_draws_over_shapes() {
    let mut renderer = renderer_with_fonts();
    // A red rect over the text area, emitted before the text node: the v0
    // text pass draws after the shape pass, so text stays readable.
    let document = document(vec![
        SceneNode::Rect {
            x: 0.0,
            y: 0.0,
            width: 128.0,
            height: 128.0,
            color_rgba: Rgba(255, 0, 0, 255),
            z_index: 0,
        },
        TextSpec::new("W", 20.0, 40.0)
            .color(Rgba(0, 0, 0, 255))
            .build(),
    ]);
    renderer.present(&document).expect("present");
    let rgba = renderer.frame_rgba().expect("readback");
    let on_text = pixel(&rgba, 26, 46);
    let on_rect = pixel(&rgba, 100, 100);
    assert_eq!(on_rect, [255, 0, 0, 255], "rect still covers the frame");
    assert!(
        on_text[0] < 32 && on_text[1] < 32 && on_text[2] < 32,
        "text over shape, got {on_text:?}"
    );
}

#[test]
fn retained_scroll_transforms_text() {
    let mut renderer = renderer_with_fonts();
    let document = document(vec![TextSpec::new("WW", 20.0, 40.0)
        .color(Rgba(0, 0, 0, 255))
        .build()]);
    renderer.present(&document).expect("present");
    let before = renderer.frame_rgba().expect("readback");
    let inside = pixel(&before, 26, 46);
    assert!(inside[0] < 32, "glyph interior before scroll");

    renderer
        .set_content_offset(10.0, 20.0)
        .expect("transform-only revision");
    let after = renderer.frame_rgba().expect("readback");
    // The glyph moved by (10, 20): the old probe point is clean background,
    // the translated one is inside the ink.
    assert_eq!(
        pixel(&after, 26, 46),
        [255, 255, 255, 255],
        "old spot clean"
    );
    let moved = pixel(&after, 26, 26);
    assert!(moved[0] < 32, "glyph moved with the content offset");
}

// ---------------------------------------------------------------------------
// Bugbot pass findings (the fallback chain is the row's point — mixed-font
// nodes must render every glyph, and the bounded-memory caps must fail
// loudly, never drop text silently).
// ---------------------------------------------------------------------------

#[test]
fn mixed_fallback_node_draws_all_glyphs() {
    let node = TextSpec::new("WあW", 10.0, 10.0)
        .color(Rgba(0, 0, 0, 255))
        .build();
    // Expected per-glyph rects from the placement model (same fixtures).
    let mut layout_library = probe_library();
    let layout = layout_scene_node(&node, (1.0, 1.0), &mut layout_library)
        .expect("layout")
        .expect("text");
    let glyphs = layout.glyphs();
    assert_eq!(glyphs.len(), 3, "W + あ + W");
    let centers: Vec<(usize, usize)> = glyphs
        .iter()
        .map(|glyph| {
            (
                (glyph.x + glyph.width / 2.0) as usize,
                (glyph.y + glyph.height / 2.0) as usize,
            )
        })
        .collect();

    let mut renderer = renderer_with_fonts();
    let mixed_document = document(vec![node]);
    renderer.present(&mixed_document).expect("present");
    let stats = renderer.last_present_stats();
    assert_eq!(stats.text_glyphs, 3, "every glyph is submitted");
    assert_eq!(
        stats.text_draw_calls, 2,
        "one node, two atlas keys (primary + fallback)"
    );
    let rgba = renderer.frame_rgba().expect("readback");
    for (index, (cx, cy)) in centers.iter().enumerate() {
        let inside = pixel(&rgba, *cx, *cy);
        assert!(
            inside[0] < 32 && inside[1] < 32 && inside[2] < 32,
            "glyph {index} must render at ({cx}, {cy}), got {inside:?}"
        );
    }
    // Clean background well below and right of the ink.
    assert_eq!(
        pixel(&rgba, 100, 100),
        [255, 255, 255, 255],
        "background stays clean"
    );
}

#[test]
fn atlas_key_cap_fails_loudly() {
    let mut renderer = renderer_with_fonts();
    // 17 distinct font/size/weight keys in one present — over the LRU cap.
    let nodes: Vec<SceneNode> = (0..17)
        .map(|i| {
            TextSpec::new("W", 4.0, 4.0 + f64::from(i) * 7.0)
                .size(24.0 + f64::from(i))
                .color(Rgba(0, 0, 0, 255))
                .build()
        })
        .collect();
    let over_cap = document(nodes);
    match renderer.present(&over_cap) {
        Err(RenderError::Text(detail)) => {
            let lower = detail.to_lowercase();
            assert!(
                lower.contains("atlas") && lower.contains("17") && lower.contains("16"),
                "actionable cap error naming the count and the cap, got: {detail}"
            );
        }
        Err(other) => panic!("expected the atlas cap Text error, got {other:?}"),
        Ok(()) => panic!(
            "present over the atlas key cap must fail loudly, not silently \
             drop glyphs mid-frame"
        ),
    }
}

#[test]
fn embedded_fallbacks_render_through_the_gpu_pipeline() {
    let bytes = [
        (
            "assets/fonts/ProbeFamily-Regular.ttf",
            common::build_probe_ttf(&common::primary_spec()),
        ),
        (
            "assets/fonts/ProbeDejaVuSans.ttf",
            common::build_probe_ttf(&common::fallback_spec()),
        ),
    ];
    let mut library = luvatrix_runtime::text::FontLibrary::empty();
    for (name, bytes) in bytes {
        library.add_font_bytes(name, bytes);
    }
    let mut renderer =
        HeadlessRenderer::new(WIDTH as u32, HEIGHT as u32).expect("headless renderer");
    renderer.set_font_library(library);

    let node = TextSpec::new("WあW", 10.0, 10.0)
        .color(Rgba(0, 0, 0, 255))
        .build();
    let embedded_document = document(vec![node]);
    renderer.present(&embedded_document).expect("present");
    let rgba = renderer.frame_rgba().expect("readback");
    // The あ glyph only exists in the embedded fallback and its ink spans
    // roughly x 25.6..48.8 — the point (30, 20) is covered by あ alone
    // (the first W ends at ~24.4, the trailing W starts at ~39.6).
    let inside_cjk = pixel(&rgba, 30, 20);
    assert!(
        inside_cjk[0] < 32 && inside_cjk[1] < 32 && inside_cjk[2] < 32,
        "the embedded fallback's CJK glyph must render, got {inside_cjk:?}"
    );
}
