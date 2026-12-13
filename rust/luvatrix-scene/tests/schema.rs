//! Stage A acceptance for RUST-01: the scene v0 schema contract.
//!
//! Two families, per the ledger row:
//! - round-trip: parse → emit must be byte-identical for every checked-in
//!   fixture, and emit must be stable across re-parses (idempotent);
//! - malformed-input rejection mirroring the Python `scene_graph.py`
//!   validators, asserting the mirrored message text.
//!
//! The fixtures under `tests/fixtures/` are the byte-level goldens; the
//! Python emitter (RUST-02) will regenerate and re-check them so the two
//! sides never drift.

use luvatrix_scene::{
    AlignHorizontal, AlignVertical, PresentationMode, Rgba, SceneDocument, SceneError, SceneNode,
    SCENE_FORMAT_VERSION,
};
use std::fs;
use std::path::Path;

fn fixture_text(name: &str) -> String {
    fs::read_to_string(Path::new("tests/fixtures").join(name))
        .unwrap_or_else(|err| panic!("missing fixture {name}: {err}"))
}

fn fixture_names() -> Vec<String> {
    let mut names: Vec<String> = fs::read_dir("tests/fixtures")
        .expect("fixtures directory")
        .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
        .filter(|name| name.ends_with(".json"))
        .collect();
    names.sort();
    names
}

fn parse_ok(text: &str) -> SceneDocument {
    SceneDocument::from_json_str(text).unwrap_or_else(|err| panic!("expected valid scene: {err}"))
}

fn parse_err(text: &str) -> SceneError {
    SceneDocument::from_json_str(text).expect_err("expected the malformed scene to be rejected")
}

fn assert_validation_message(err: &SceneError, expected: &str) {
    let SceneError::Validation(message) = err else {
        panic!("expected a validation error, got a parse error: {err}");
    };
    assert!(
        message.contains(expected),
        "expected message containing {expected:?}, got {message:?}"
    );
}

fn minimal_frame_json() -> String {
    let mut text = fixture_text("minimal_frame.json");
    if text.ends_with('\n') {
        text.pop();
    }
    text
}

#[test]
fn every_fixture_round_trips_byte_identical() {
    for name in fixture_names() {
        let text = fixture_text(&name);
        let trimmed = text.trim_end_matches('\n');
        let document = parse_ok(trimmed);
        assert_eq!(
            document.to_json_pretty(),
            trimmed,
            "fixture {name} must round-trip byte-identically"
        );
    }
}

#[test]
fn minimal_frame_matches_constructed_document() {
    let document = SceneDocument {
        version: SCENE_FORMAT_VERSION,
        frame: luvatrix_scene::SceneFrame {
            revision: 1,
            logical_width: 390,
            logical_height: 844,
            display_width: 390,
            display_height: 844,
            ts_ns: 1000,
            presentation_mode: None,
            content_offset_x: 0.0,
            content_offset_y: 0.0,
            retained: false,
            nodes: vec![
                SceneNode::Clear {
                    color_rgba: Rgba::BLACK,
                },
                SceneNode::Rect {
                    x: 10.0,
                    y: 20.0,
                    width: 100.0,
                    height: 50.0,
                    color_rgba: Rgba(255, 0, 0, 255),
                    z_index: 0,
                },
            ],
        },
    };
    assert_eq!(document.to_json_pretty(), minimal_frame_json());
}

#[test]
fn round_trip_is_idempotent() {
    for name in fixture_names() {
        let first = parse_ok(fixture_text(&name).trim_end_matches('\n')).to_json_pretty();
        let second = parse_ok(&first).to_json_pretty();
        assert_eq!(first, second, "emit must be stable for fixture {name}");
    }
}

#[test]
fn all_node_types_round_trip_with_sorted_z_order() {
    let document = parse_ok(fixture_text("all_nodes.json").trim_end_matches('\n'));
    let z_indices: Vec<i64> = document
        .frame
        .nodes
        .iter()
        .map(|node| node.z_index())
        .collect();
    assert!(z_indices.windows(2).all(|pair| pair[0] <= pair[1]));

    let emitted = document.to_json_pretty();
    let reparsed = SceneDocument::from_json_str(&emitted).expect("re-parse of emitted scene");
    assert_eq!(reparsed, document);
}

#[test]
fn parse_sorts_nodes_by_z_index_like_python() {
    // Emitted out of z order on purpose: the Python SceneFrame post-init
    // stable-sorts by z_index, and so must the schema parser.
    let unsorted = r#"{
  "version": 0,
  "frame": {
    "revision": 2,
    "logical_width": 100,
    "logical_height": 100,
    "display_width": 100,
    "display_height": 100,
    "ts_ns": 5,
    "content_offset_x": 0.0,
    "content_offset_y": 0.0,
    "retained": false,
    "nodes": [
      {
        "type": "rect",
        "x": 1.0,
        "y": 1.0,
        "width": 10.0,
        "height": 10.0,
        "color_rgba": [255, 0, 0, 255],
        "z_index": 5
      },
      {
        "type": "rect",
        "x": 2.0,
        "y": 2.0,
        "width": 10.0,
        "height": 10.0,
        "color_rgba": [0, 255, 0, 255],
        "z_index": 1
      },
      {
        "type": "clear",
        "color_rgba": [0, 0, 0, 255]
      },
      {
        "type": "rect",
        "x": 3.0,
        "y": 3.0,
        "width": 10.0,
        "height": 10.0,
        "color_rgba": [0, 0, 255, 255],
        "z_index": 5
      }
    ]
  }
}"#;
    let document = parse_ok(unsorted);
    let z_indices: Vec<i64> = document
        .frame
        .nodes
        .iter()
        .map(|node| node.z_index())
        .collect();
    assert_eq!(z_indices, vec![0, 1, 5, 5]);
    // Stable sort: the z=5 pair keeps emission order.
    assert!(matches!(document.frame.nodes[2], SceneNode::Rect { x, .. } if x == 1.0));
    assert!(matches!(document.frame.nodes[3], SceneNode::Rect { x, .. } if x == 3.0));
}

#[test]
fn unsupported_version_is_rejected() {
    let text = minimal_frame_json().replace("\"version\": 0", "\"version\": 1");
    let err = parse_err(&text);
    assert_validation_message(&err, "unsupported scene format version: 1 (expected 0)");
}

#[test]
fn frame_range_validation_mirrors_python() {
    for (original, replacement, message) in [
        (
            "\"revision\": 1",
            "\"revision\": -1",
            "revision is out of range: -1",
        ),
        (
            "\"logical_width\": 390",
            "\"logical_width\": 0",
            "logical_width is out of range: 0",
        ),
        (
            "\"logical_height\": 844",
            "\"logical_height\": 0",
            "logical_height is out of range: 0",
        ),
        (
            "\"display_width\": 390",
            "\"display_width\": 0",
            "display_width is out of range: 0",
        ),
        (
            "\"display_height\": 844",
            "\"display_height\": 0",
            "display_height is out of range: 0",
        ),
        (
            "\"ts_ns\": 1000",
            "\"ts_ns\": -5",
            "ts_ns is out of range: -5",
        ),
    ] {
        let text = minimal_frame_json().replacen(original, replacement, 1);
        assert_validation_message(&parse_err(&text), message);
    }
}

#[test]
fn rect_and_image_nodes_reject_non_positive_sizes() {
    for (json, message) in [
        (
            r#"{"type":"rect","x":1.0,"y":1.0,"width":0.0,"height":10.0,"color_rgba":[1,2,3,4]}"#,
            "width and height must be > 0",
        ),
        (
            r#"{"type":"rect","x":1.0,"y":1.0,"width":10.0,"height":-3.0,"color_rgba":[1,2,3,4]}"#,
            "width and height must be > 0",
        ),
        (
            r#"{"type":"image","image_id":"icon","x":1.0,"y":1.0,"width":0.0,"height":10.0}"#,
            "width and height must be > 0",
        ),
    ] {
        let text = node_in_frame(json);
        assert_validation_message(&parse_err(&text), message);
    }
}

#[test]
fn rounded_rect_and_circle_reject_negative_radius_and_stroke() {
    for (json, message) in [
        (
            r#"{"type":"rounded_rect","x":1.0,"y":1.0,"width":10.0,"height":10.0,"radius":-1.0,"color_rgba":[1,2,3,4]}"#,
            "radius must be >= 0",
        ),
        (
            r#"{"type":"rounded_rect","x":1.0,"y":1.0,"width":10.0,"height":10.0,"radius":1.0,"color_rgba":[1,2,3,4],"stroke_width":-0.5}"#,
            "stroke_width must be >= 0",
        ),
        (
            r#"{"type":"circle","cx":5.0,"cy":5.0,"radius":-1.0,"fill_rgba":[1,2,3,4]}"#,
            "radius must be >= 0",
        ),
        (
            r#"{"type":"circle","cx":5.0,"cy":5.0,"radius":1.0,"fill_rgba":[1,2,3,4],"stroke_width":-1.0}"#,
            "stroke_width must be >= 0",
        ),
    ] {
        let text = node_in_frame(json);
        assert_validation_message(&parse_err(&text), message);
    }
}

#[test]
fn shadow_validation_mirrors_python() {
    for (json, message) in [
        (
            r#"{"type":"shadow","x":1.0,"y":1.0,"width":10.0,"height":10.0,"radius":-1.0,"color_rgba":[1,2,3,4]}"#,
            "radius must be >= 0",
        ),
        (
            r#"{"type":"shadow","x":1.0,"y":1.0,"width":10.0,"height":10.0,"radius":1.0,"color_rgba":[1,2,3,4],"blur_radius":-1.0}"#,
            "blur_radius must be >= 0",
        ),
    ] {
        let text = node_in_frame(json);
        assert_validation_message(&parse_err(&text), message);
    }
}

#[test]
fn text_validation_mirrors_python() {
    let base_text = r#"{"type":"text","text":"hi","x":1.0,"y":1.0"#;
    for (fields, message) in [
        ("\"font_size_px\":0.0", "font_size_px must be > 0"),
        (
            "\"max_width_px\":0.0",
            "max_width_px must be > 0 when provided",
        ),
        (
            "\"line_height_px\":0.0",
            "line_height_px must be > 0 when provided",
        ),
        ("\"font_weight\":0", "font_weight must be > 0"),
        (
            "\"box_width_px\":0.0",
            "box_width_px must be > 0 when provided",
        ),
        (
            "\"box_height_px\":0.0",
            "box_height_px must be > 0 when provided",
        ),
    ] {
        let json = format!("{base_text},{fields}}}");
        let text = node_in_frame(&json);
        assert_validation_message(&parse_err(&text), message);
    }
}

#[test]
fn image_requires_non_empty_id() {
    let text =
        node_in_frame(r#"{"type":"image","image_id":"","x":1.0,"y":1.0,"width":4.0,"height":4.0}"#);
    assert_validation_message(&parse_err(&text), "image_id must be non-empty");
}

#[test]
fn align_enums_reject_unknown_values() {
    let text =
        node_in_frame(r#"{"type":"text","text":"hi","x":1.0,"y":1.0,"align_horizontal":"MIDDLE"}"#);
    assert!(matches!(parse_err(&text), SceneError::Parse(_)));
}

#[test]
fn rgba_requires_exactly_four_channels() {
    let text = node_in_frame(
        r#"{"type":"rect","x":1.0,"y":1.0,"width":4.0,"height":4.0,"color_rgba":[1,2,3]}"#,
    );
    let err = parse_err(&text);
    assert!(
        err.to_string()
            .contains("RGBA color must have exactly 4 channels"),
        "got: {err}"
    );

    let text = node_in_frame(
        r#"{"type":"rect","x":1.0,"y":1.0,"width":4.0,"height":4.0,"color_rgba":[1,2,3,4,5]}"#,
    );
    assert!(parse_err(&text)
        .to_string()
        .contains("RGBA color must have exactly 4 channels"));
}

#[test]
fn rgba_channels_clamp_to_0_255() {
    let text = node_in_frame(
        r#"{"type":"rect","x":1.0,"y":1.0,"width":4.0,"height":4.0,"color_rgba":[300,-5,128,999]}"#,
    );
    let document = parse_ok(&text);
    // The clear node sorts first (z_index 0, stable order), so the rect is last.
    assert!(matches!(
        document.frame.nodes.last(),
        Some(SceneNode::Rect {
            color_rgba: Rgba(255, 0, 128, 255),
            ..
        })
    ));
    let emitted = document.to_json_pretty();
    assert!(emitted
        .contains("[\n          255,\n          0,\n          128,\n          255\n        ]"));
}

#[test]
fn finite_checks_reject_nan_and_infinity() {
    let mut document = parse_ok(&minimal_frame_json());
    document.frame.nodes.push(SceneNode::Text {
        text: "nan rotation".to_string(),
        x: 0.0,
        y: 0.0,
        font_family: "Comic Mono".to_string(),
        font_size_px: 14.0,
        color_rgba: Rgba::WHITE,
        z_index: 0,
        max_width_px: None,
        rotation_deg: f64::NAN,
        cache_key: None,
        line_height_px: None,
        letter_spacing_px: 0.0,
        font_weight: 400,
        align_horizontal: AlignHorizontal::Left,
        align_vertical: AlignVertical::Top,
        box_width_px: None,
        box_height_px: None,
    });
    let err = document
        .validate()
        .expect_err("NaN rotation must be rejected");
    assert_validation_message(&err, "rotation_deg must be finite");

    let mut document = parse_ok(&minimal_frame_json());
    document.frame.nodes.push(SceneNode::ShaderRect {
        x: 0.0,
        y: 0.0,
        width: 10.0,
        height: 10.0,
        shader: luvatrix_scene::ShaderKind::Solid,
        color_rgba: Rgba::BLACK,
        uniforms: vec![1.0, f64::INFINITY],
        z_index: 0,
    });
    let err = document
        .validate()
        .expect_err("infinite uniform must be rejected");
    assert_validation_message(&err, "uniform must be finite");

    let mut document = parse_ok(&minimal_frame_json());
    document.frame.nodes.push(SceneNode::Rect {
        x: f64::NEG_INFINITY,
        y: 0.0,
        width: 10.0,
        height: 10.0,
        color_rgba: Rgba::BLACK,
        z_index: 0,
    });
    let err = document
        .validate()
        .expect_err("infinite x must be rejected");
    assert_validation_message(&err, "x must be finite");
}

#[test]
fn presentation_mode_values_round_trip() {
    for mode in [
        PresentationMode::CropFit,
        PresentationMode::PreserveAspect,
        PresentationMode::Stretch,
    ] {
        let mut document = parse_ok(&minimal_frame_json());
        document.frame.presentation_mode = Some(mode);
        let emitted = document.to_json_pretty();
        let reparsed = parse_ok(&emitted);
        assert_eq!(reparsed.frame.presentation_mode, Some(mode));
    }
}

#[test]
fn z_index_accessor_mirrors_python_getattr_default() {
    let document = parse_ok(&minimal_frame_json());
    assert_eq!(document.frame.nodes[1].z_index(), 0);
}

fn node_in_frame(node_json: &str) -> String {
    let text = minimal_frame_json();
    let marker = "      {\n        \"type\": \"rect\",\n        \"x\": 10.0,\n        \"y\": 20.0,\n        \"width\": 100.0,\n        \"height\": 50.0,\n        \"color_rgba\": [\n          255,\n          0,\n          0,\n          255\n        ],\n        \"z_index\": 0\n      }\n";
    assert!(text.contains(marker), "minimal fixture rect node missing");
    let replacement = format!("      {node_json}\n");
    text.replace(marker, &replacement)
}

#[test]
fn stroke_align_round_trips_and_defaults_to_inside() {
    // Figma's strokeAlign vocabulary rides the scene schema: INSIDE is the
    // default when the field is absent, every value round-trips through
    // emit, and unknown values are rejected at parse.
    for align in ["INSIDE", "CENTER", "OUTSIDE"] {
        let text = node_in_frame(&format!(
            r#"{{"type":"rounded_rect","x":1.0,"y":1.0,"width":10.0,"height":10.0,"radius":2.0,"color_rgba":[1,2,3,4],"stroke_width":1.5,"stroke_align":"{align}"}}"#
        ));
        let document = parse_ok(&text);
        let SceneNode::RoundedRect { stroke_align, .. } = &document.frame.nodes[1] else {
            panic!("expected a rounded rect");
        };
        let expected = match align {
            "INSIDE" => luvatrix_scene::StrokeAlign::Inside,
            "CENTER" => luvatrix_scene::StrokeAlign::Center,
            _ => luvatrix_scene::StrokeAlign::Outside,
        };
        assert_eq!(*stroke_align, expected);
        let emitted = document.to_json_pretty();
        assert!(
            emitted.contains(&format!("\"stroke_align\": \"{align}\"")),
            "emit must carry the alignment: {emitted}"
        );
        let reparsed = parse_ok(&emitted);
        assert_eq!(reparsed, document);
    }
    let absent = node_in_frame(
        r#"{"type":"rounded_rect","x":1.0,"y":1.0,"width":10.0,"height":10.0,"radius":2.0,"color_rgba":[1,2,3,4],"stroke_width":1.5}"#,
    );
    let document = parse_ok(&absent);
    let SceneNode::RoundedRect { stroke_align, .. } = &document.frame.nodes[1] else {
        panic!("expected a rounded rect");
    };
    assert_eq!(*stroke_align, luvatrix_scene::StrokeAlign::Inside);

    let circle = node_in_frame(
        r#"{"type":"circle","cx":5.0,"cy":5.0,"radius":4.0,"fill_rgba":[1,2,3,4],"stroke_width":1.0}"#,
    );
    let document = parse_ok(&circle);
    let SceneNode::Circle { stroke_align, .. } = &document.frame.nodes[1] else {
        panic!("expected a circle");
    };
    assert_eq!(*stroke_align, luvatrix_scene::StrokeAlign::Inside);

    let invalid = node_in_frame(
        r#"{"type":"circle","cx":5.0,"cy":5.0,"radius":4.0,"fill_rgba":[1,2,3,4],"stroke_width":1.0,"stroke_align":"SIDEWAYS"}"#,
    );
    let err = parse_err(&invalid);
    assert!(
        err.to_string().contains("INSIDE"),
        "the parse error must name the accepted vocabulary: {err}"
    );
}
