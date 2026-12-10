//! Stage A acceptance for RUST-03: the headless wgpu renderer core.
//!
//! Per the ledger row, on the lavapipe lane (software Vulkan):
//! - the scene fixtures render to a texture whose checksum matches a golden;
//! - content-offset revisions are transform-only (no geometry change);
//! - z-order preserves emission order;
//! - plus the stage F contract: the quad count per present is bounded.
//!
//! Checksum goldens are captured on lavapipe with the mesa build pinned in
//! CI (ubuntu-24.04 / mesa-vulkan-drivers); probe pixels are the
//! driver-independent complement. These tests FAIL when no adapter is
//! available — the headless gate never skips silently.

use luvatrix_runtime::{HeadlessRenderer, RenderError, MAX_INSTANCES};
use luvatrix_scene::{Rgba, SceneDocument, SceneFrame, SceneNode};

const WIDTH: usize = 390;
const HEIGHT: usize = 844;

// Captured from the lavapipe lane (see tests/fixtures); updated only when
// shader geometry changes, with the change explained in the diff.
// 9595733128870231885 recaptures the rounded rect with the exact rounded-box
// SDF (the -r term restored); 8176855617433348397 encoded the inset
// square-corner defect. The rect-scene golden is unchanged (radius 0).
const RECT_SCENE_CHECKSUM: u64 = 8661115224757210277;
const ALL_SHAPES_CHECKSUM: u64 = 9595733128870231885;

fn load_fixture(name: &str) -> SceneDocument {
    let text = std::fs::read_to_string(format!("tests/fixtures/{name}"))
        .unwrap_or_else(|err| panic!("missing fixture {name}: {err}"));
    SceneDocument::from_json_str(&text)
        .unwrap_or_else(|err| panic!("fixture {name} must parse: {err}"))
}

fn renderer() -> HeadlessRenderer {
    HeadlessRenderer::new(WIDTH as u32, HEIGHT as u32)
        .unwrap_or_else(|err| panic!("headless adapter must be available: {err}"))
}

fn pixel(rgba: &[u8], x: usize, y: usize) -> [u8; 4] {
    let index = (y * WIDTH + x) * 4;
    [
        rgba[index],
        rgba[index + 1],
        rgba[index + 2],
        rgba[index + 3],
    ]
}

fn assert_pixel(rgba: &[u8], x: usize, y: usize, expected: [u8; 4], what: &str) {
    let actual = pixel(rgba, x, y);
    assert_eq!(
        actual, expected,
        "probe {what} at ({x}, {y}) — got {actual:?}, want {expected:?}"
    );
}

#[test]
fn headless_adapter_is_available() {
    let renderer = renderer();
    assert!(!renderer.adapter_name().is_empty());
}

#[test]
fn rect_scene_matches_checksum_golden() {
    let mut renderer = renderer();
    let document = load_fixture("rect_scene.json");
    renderer
        .present(&document)
        .expect("rect scene must present");
    assert_eq!(renderer.checksum().expect("checksum"), RECT_SCENE_CHECKSUM);
}

#[test]
fn rect_scene_matches_probe_pixels() {
    let mut renderer = renderer();
    let document = load_fixture("rect_scene.json");
    renderer
        .present(&document)
        .expect("rect scene must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    // Probes sit deep inside/outside shapes, away from AA boundaries.
    assert_pixel(&rgba, 30, 50, [255, 0, 0, 255], "red rect interior");
    assert_pixel(
        &rgba,
        100,
        90,
        [0, 200, 80, 255],
        "green rect over red (z order)",
    );
    assert_pixel(&rgba, 230, 420, [0, 90, 255, 255], "blue rect interior");
    assert_pixel(&rgba, 350, 700, [16, 20, 28, 255], "clear background");
}

#[test]
fn all_shapes_scene_matches_checksum_golden() {
    let mut renderer = renderer();
    let document = load_fixture("all_shapes_scene.json");
    renderer
        .present(&document)
        .expect("all-shapes scene must present");
    assert_eq!(renderer.checksum().expect("checksum"), ALL_SHAPES_CHECKSUM);
}

#[test]
fn all_shapes_scene_matches_probe_pixels() {
    let mut renderer = renderer();
    let document = load_fixture("all_shapes_scene.json");
    renderer
        .present(&document)
        .expect("all-shapes scene must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    assert_pixel(&rgba, 60, 50, [255, 255, 255, 255], "plain rect interior");
    assert_pixel(&rgba, 200, 50, [0, 122, 255, 255], "rounded rect interior");
    // The rounded rect is (150,20,100,60,r=20): full extent x 150..250,
    // y 20..80 with 20px corner arcs (corner centers at (170,40) etc.).
    // These three probes sit inside the true rounded shape but OUTSIDE the
    // rect inset by the radius — they pin the -r term of the SDF and fail
    // if the shape collapses to the inset square box.
    assert_pixel(
        &rgba,
        159,
        29,
        [0, 122, 255, 255],
        "rounded corner arc interior",
    );
    assert_pixel(
        &rgba,
        155,
        50,
        [0, 122, 255, 255],
        "rounded left edge, extent not inset",
    );
    assert_pixel(
        &rgba,
        200,
        25,
        [0, 122, 255, 255],
        "rounded top edge, extent not inset",
    );
    // Inside the rounded bounding box but outside the corner arc.
    assert_pixel(&rgba, 152, 22, [10, 12, 16, 255], "rounded corner cut-out");
    assert_pixel(&rgba, 80, 300, [255, 180, 0, 255], "circle center");
    // Inside the circle bounding box, outside the radius.
    assert_pixel(
        &rgba,
        46,
        266,
        [10, 12, 16, 255],
        "circle corner outside arc",
    );
}

#[test]
fn content_offset_is_transform_only() {
    let mut renderer = renderer();
    let document = load_fixture("offset_scene.json");
    renderer
        .present(&document)
        .expect("offset scene must present");
    let geometry_before = renderer.geometry_digest().expect("digest");
    let rgba_before = renderer.frame_rgba().expect("frame readback");
    // The rect covers (20..120, 20..80).
    assert_pixel(
        &rgba_before,
        115,
        75,
        [255, 0, 0, 255],
        "rect interior before scroll",
    );
    assert_pixel(
        &rgba_before,
        12,
        5,
        [0, 0, 0, 255],
        "background before scroll",
    );

    // Scroll by (10, 20): the rect now covers (10..110, 0..60).
    // set_content_offset is the transform-only revision — it re-renders the
    // retained batch with a new uniform and must not touch geometry.
    renderer
        .set_content_offset(10.0, 20.0)
        .expect("transform-only revision");

    // Geometry is unchanged: same batch digest, same instance bytes.
    assert_eq!(
        renderer.geometry_digest().expect("digest after scroll"),
        geometry_before,
        "content offset revisions must not rebuild geometry"
    );
    let rgba_after = renderer.frame_rgba().expect("frame readback");
    assert_pixel(
        &rgba_after,
        12,
        5,
        [255, 0, 0, 255],
        "rect interior after scroll",
    );
    assert_pixel(
        &rgba_after,
        115,
        75,
        [0, 0, 0, 255],
        "background after scroll",
    );
}

#[test]
fn z_order_preserves_emission_order() {
    let mut renderer = renderer();
    let document = load_fixture("z_order_scene.json");
    renderer
        .present(&document)
        .expect("z-order scene must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    // Equal z_index (2): magenta emitted first, cyan second — cyan wins the
    // overlap (stable sort preserves emission order within a z group).
    assert_pixel(
        &rgba,
        50,
        50,
        [0, 255, 255, 255],
        "same-z later emission on top",
    );
    // z 5 emitted BEFORE z 1: the parser sorts z 1 first, so z 5 (blue)
    // still wins the overlap.
    assert_pixel(
        &rgba,
        140,
        30,
        [0, 0, 255, 255],
        "higher z on top regardless of emission",
    );
}

#[test]
fn render_is_deterministic() {
    let mut renderer = renderer();
    let document = load_fixture("all_shapes_scene.json");
    renderer.present(&document).expect("first present");
    let first = renderer.frame_rgba().expect("first readback");
    let first_checksum = renderer.checksum().expect("first checksum");
    renderer.present(&document).expect("second present");
    let second = renderer.frame_rgba().expect("second readback");
    assert_eq!(first, second, "double render must be byte-identical");
    assert_eq!(
        renderer.checksum().expect("second checksum"),
        first_checksum
    );
}

#[test]
fn quad_count_is_bounded() {
    let mut nodes = vec![SceneNode::Clear {
        color_rgba: Rgba(0, 0, 0, 255),
    }];
    for _ in 0..(MAX_INSTANCES + 1) {
        nodes.push(SceneNode::Rect {
            x: 0.0,
            y: 0.0,
            width: 4.0,
            height: 4.0,
            color_rgba: Rgba(255, 255, 255, 255),
            z_index: 0,
        });
    }
    let document = SceneDocument {
        version: 0,
        frame: SceneFrame {
            revision: 1,
            logical_width: WIDTH as i64,
            logical_height: HEIGHT as i64,
            display_width: WIDTH as i64,
            display_height: HEIGHT as i64,
            ts_ns: 1,
            presentation_mode: None,
            content_offset_x: 0.0,
            content_offset_y: 0.0,
            retained: false,
            nodes,
        },
    };
    let mut renderer = HeadlessRenderer::new(64, 64).expect("headless renderer");
    match renderer.present(&document) {
        Err(RenderError::TooManyQuads { count, max }) => {
            assert_eq!(count, MAX_INSTANCES + 1);
            assert_eq!(max, MAX_INSTANCES);
        }
        other => panic!("expected TooManyQuads, got {other:?}"),
    }
}

#[test]
fn clear_must_be_first_node() {
    let document = SceneDocument {
        version: 0,
        frame: SceneFrame {
            revision: 1,
            logical_width: WIDTH as i64,
            logical_height: HEIGHT as i64,
            display_width: WIDTH as i64,
            display_height: HEIGHT as i64,
            ts_ns: 1,
            presentation_mode: None,
            content_offset_x: 0.0,
            content_offset_y: 0.0,
            retained: false,
            nodes: vec![
                SceneNode::Rect {
                    x: 1.0,
                    y: 1.0,
                    width: 4.0,
                    height: 4.0,
                    color_rgba: Rgba(255, 255, 255, 255),
                    z_index: 0,
                },
                SceneNode::Clear {
                    color_rgba: Rgba(0, 0, 0, 255),
                },
            ],
        },
    };
    let mut renderer = HeadlessRenderer::new(64, 64).expect("headless renderer");
    match renderer.present(&document) {
        Err(RenderError::ClearNotFirst) => {}
        other => panic!("expected ClearNotFirst, got {other:?}"),
    }
}

#[test]
fn unsupported_nodes_are_rejected() {
    for node in [
        SceneNode::Text {
            text: "not yet".to_string(),
            x: 1.0,
            y: 1.0,
            font_family: "Comic Mono".to_string(),
            font_size_px: 14.0,
            color_rgba: Rgba(255, 255, 255, 255),
            z_index: 0,
            max_width_px: None,
            rotation_deg: 0.0,
            cache_key: None,
            line_height_px: None,
            letter_spacing_px: 0.0,
            font_weight: 400,
            align_horizontal: luvatrix_scene::AlignHorizontal::Left,
            align_vertical: luvatrix_scene::AlignVertical::Top,
            box_width_px: None,
            box_height_px: None,
        },
        SceneNode::Image {
            image_id: "icon".to_string(),
            x: 1.0,
            y: 1.0,
            width: 8.0,
            height: 8.0,
            z_index: 0,
        },
        SceneNode::Shadow {
            x: 1.0,
            y: 1.0,
            width: 8.0,
            height: 8.0,
            radius: 2.0,
            color_rgba: Rgba(0, 0, 0, 128),
            offset_x: 0.0,
            offset_y: 2.0,
            blur_radius: 4.0,
            spread: 0.0,
            z_index: 0,
        },
    ] {
        let document = SceneDocument {
            version: 0,
            frame: SceneFrame {
                revision: 1,
                logical_width: WIDTH as i64,
                logical_height: HEIGHT as i64,
                display_width: WIDTH as i64,
                display_height: HEIGHT as i64,
                ts_ns: 1,
                presentation_mode: None,
                content_offset_x: 0.0,
                content_offset_y: 0.0,
                retained: false,
                nodes: vec![
                    SceneNode::Clear {
                        color_rgba: Rgba(0, 0, 0, 255),
                    },
                    node,
                ],
            },
        };
        let mut renderer = HeadlessRenderer::new(64, 64).expect("headless renderer");
        match renderer.present(&document) {
            Err(RenderError::UnsupportedNode(kind)) => {
                assert!(!kind.is_empty());
            }
            other => panic!("expected UnsupportedNode, got {other:?}"),
        }
    }
}

#[test]
fn strokes_are_out_of_scope_and_rejected() {
    let document = SceneDocument {
        version: 0,
        frame: SceneFrame {
            revision: 1,
            logical_width: WIDTH as i64,
            logical_height: HEIGHT as i64,
            display_width: WIDTH as i64,
            display_height: HEIGHT as i64,
            ts_ns: 1,
            presentation_mode: None,
            content_offset_x: 0.0,
            content_offset_y: 0.0,
            retained: false,
            nodes: vec![
                SceneNode::Clear {
                    color_rgba: Rgba(0, 0, 0, 255),
                },
                SceneNode::RoundedRect {
                    x: 1.0,
                    y: 1.0,
                    width: 40.0,
                    height: 40.0,
                    radius: 8.0,
                    color_rgba: Rgba(255, 255, 255, 255),
                    z_index: 0,
                    stroke_rgba: Rgba(255, 0, 0, 255),
                    stroke_width: 2.0,
                },
            ],
        },
    };
    let mut renderer = HeadlessRenderer::new(64, 64).expect("headless renderer");
    match renderer.present(&document) {
        Err(RenderError::UnsupportedNode(kind)) => {
            assert!(kind.contains("stroke"), "unexpected kind: {kind}");
        }
        other => panic!("expected UnsupportedNode(stroke), got {other:?}"),
    }
}
