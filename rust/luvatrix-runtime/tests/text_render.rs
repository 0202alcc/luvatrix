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
use luvatrix_runtime::HeadlessRenderer;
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
