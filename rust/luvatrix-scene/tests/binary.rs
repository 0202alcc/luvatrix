//! Stage A acceptance for RUST-11's binary scene encoding v1 (resolved D7).
//!
//! The encoding is the LVXS successor: the Android path routes the FULL
//! scene v0 document through it (rounded rects, images, and shadows ride
//! the wire for the first time — the lossy 5-primitive packet dropped
//! them). Every behavior here is externally meaningful:
//! - byte-exact round-trip for every node type and every frame-header
//!   field (no JSON-only defaults leaking in or out);
//! - byte parity with the Python emitter on the committed fixture
//!   (`all_nodes.bin`) — the two implementations can never drift;
//! - strict, fail-closed malformed-input rejection mirroring the JSON
//!   path's validators;
//! - determinism: equal documents encode to equal bytes.

use luvatrix_scene::binary::{
    decode_document, encode_document, BINARY_ENCODING_VERSION, HEADER_LEN, MAGIC,
};
use luvatrix_scene::{
    AlignHorizontal, AlignVertical, Rgba, SceneDocument, SceneFrame, SceneNode, ShaderKind,
};

fn frame(nodes: Vec<SceneNode>) -> SceneFrame {
    SceneFrame {
        revision: 7,
        logical_width: 390,
        logical_height: 844,
        display_width: 390,
        display_height: 844,
        ts_ns: 1234567890,
        presentation_mode: Some(luvatrix_scene::PresentationMode::CropFit),
        content_offset_x: 4.5,
        content_offset_y: -12.25,
        retained: true,
        nodes,
    }
}

fn all_node_types_document() -> SceneDocument {
    let nodes = vec![
        SceneNode::Clear {
            color_rgba: Rgba(1, 2, 3, 255),
        },
        SceneNode::ShaderRect {
            x: 0.0,
            y: 0.0,
            width: 390.5,
            height: 844.25,
            shader: ShaderKind::FullSuiteBackground,
            color_rgba: Rgba(10, 12, 16, 255),
            uniforms: vec![0.5, -1.5],
            z_index: 0,
        },
        SceneNode::Rect {
            x: 1.0,
            y: 2.0,
            width: 30.0,
            height: 40.0,
            color_rgba: Rgba(4, 5, 6, 255),
            z_index: 1,
        },
        SceneNode::RoundedRect {
            x: 12.0,
            y: 12.0,
            width: 200.0,
            height: 80.0,
            radius: 16.0,
            color_rgba: Rgba(255, 255, 255, 255),
            z_index: 2,
            stroke_rgba: Rgba(0, 0, 0, 51),
            stroke_width: 1.5,
            stroke_align: luvatrix_scene::StrokeAlign::Inside,
        },
        SceneNode::Circle {
            cx: 50.5,
            cy: 60.5,
            radius: 12.0,
            fill_rgba: Rgba(0, 122, 255, 255),
            stroke_rgba: Rgba(0, 0, 0, 0),
            stroke_width: 2.0,
            stroke_align: luvatrix_scene::StrokeAlign::Inside,
            z_index: 3,
        },
        SceneNode::Text {
            text: "Hello scene".to_string(),
            x: 12.0,
            y: 120.0,
            font_family: "Comic Mono".to_string(),
            font_size_px: 14.0,
            color_rgba: Rgba(255, 255, 255, 255),
            z_index: 4,
            max_width_px: Some(200.0),
            rotation_deg: -90.0,
            cache_key: Some("text-key".to_string()),
            line_height_px: Some(18.0),
            letter_spacing_px: 0.5,
            font_weight: 700,
            align_horizontal: AlignHorizontal::Center,
            align_vertical: AlignVertical::Center,
            box_width_px: Some(240.0),
            box_height_px: Some(30.0),
        },
        SceneNode::Image {
            image_id: "icon-close".to_string(),
            x: 300.0,
            y: 12.0,
            width: 24.0,
            height: 24.0,
            z_index: 5,
        },
        SceneNode::Shadow {
            x: 12.0,
            y: 12.0,
            width: 200.0,
            height: 80.0,
            radius: 16.0,
            color_rgba: Rgba(0, 0, 0, 77),
            offset_x: 1.0,
            offset_y: 4.0,
            blur_radius: 12.0,
            spread: 0.5,
            z_index: 6,
        },
    ];
    SceneDocument {
        version: 0,
        frame: frame(nodes),
    }
}

#[test]
fn roundtrip_preserves_every_node_type_and_header_field() {
    let document = all_node_types_document();
    let payload = encode_document(&document);
    let decoded = decode_document(&payload).expect("round-trip must decode");
    assert_eq!(decoded, document);
}

#[test]
fn roundtrip_covers_all_presentation_modes_and_defaults() {
    for mode in [
        None,
        Some(luvatrix_scene::PresentationMode::CropFit),
        Some(luvatrix_scene::PresentationMode::PreserveAspect),
        Some(luvatrix_scene::PresentationMode::Stretch),
    ] {
        let mut document = all_node_types_document();
        document.frame.presentation_mode = mode;
        document.frame.retained = false;
        document.frame.content_offset_x = 0.0;
        document.frame.content_offset_y = 0.0;
        // Defaulted text fields (None options) must survive the wire too.
        if let SceneNode::Text {
            max_width_px,
            cache_key,
            line_height_px,
            box_width_px,
            box_height_px,
            ..
        } = &mut document.frame.nodes[5]
        {
            *max_width_px = None;
            *cache_key = None;
            *line_height_px = None;
            *box_width_px = None;
            *box_height_px = None;
        }
        let payload = encode_document(&document);
        let decoded = decode_document(&payload).expect("round-trip must decode");
        assert_eq!(decoded, document, "mode {mode:?}");
    }
}

#[test]
fn encoded_fixture_matches_python_emitted_bytes() {
    // The committed fixture is produced by the Python emitter
    // (luvatrix_core.core.scene_binary) from all_nodes.json; this suite and
    // tests/test_scene_binary.py both pin it, so the two encoders can
    // never drift apart byte-for-byte.
    let json = std::fs::read_to_string("tests/fixtures/all_nodes.json")
        .expect("all_nodes.json fixture must exist");
    let document =
        SceneDocument::from_json_str(&json).expect("all_nodes.json must parse as scene v0");
    let payload = encode_document(&document);
    let pinned = std::fs::read("tests/fixtures/all_nodes.bin")
        .expect("all_nodes.bin fixture must exist (generated by the Python emitter)");
    assert_eq!(payload, pinned);
    let decoded = decode_document(&pinned).expect("pinned fixture must decode");
    assert_eq!(decoded, document);
}

#[test]
fn encode_is_deterministic() {
    let document = all_node_types_document();
    assert_eq!(encode_document(&document), encode_document(&document));
}

#[test]
fn payload_carries_magic_version_and_strict_header() {
    let payload = encode_document(&all_node_types_document());
    assert!(payload.starts_with(&MAGIC));
    assert_eq!(payload[4], BINARY_ENCODING_VERSION);
    assert_eq!(payload[6], 1, "retained flag must round the wire");
    assert_eq!(payload[7], 0, "reserved byte must be zero");
}

#[test]
fn decode_rejects_bad_magic() {
    let mut payload = encode_document(&all_node_types_document());
    payload[0] = b'X';
    assert!(decode_document(&payload).is_err());
}

#[test]
fn decode_rejects_unsupported_encoding_version() {
    let mut payload = encode_document(&all_node_types_document());
    payload[4] = 2;
    assert!(decode_document(&payload).is_err());
}

#[test]
fn decode_rejects_nonzero_reserved_byte() {
    let mut payload = encode_document(&all_node_types_document());
    payload[7] = 1;
    assert!(decode_document(&payload).is_err());
}

#[test]
fn decode_rejects_truncated_payload() {
    let payload = encode_document(&all_node_types_document());
    for cut in [0usize, 3, HEADER_LEN - 1, payload.len() - 1] {
        assert!(decode_document(&payload[..cut]).is_err(), "cut at {cut}");
    }
}

#[test]
fn decode_rejects_trailing_bytes() {
    let mut payload = encode_document(&all_node_types_document());
    payload.push(0);
    assert!(decode_document(&payload).is_err());
}

#[test]
fn decode_rejects_unknown_node_tag() {
    let payload = encode_document(&all_node_types_document());
    // The first node record starts right after the fixed header.
    let mut tampered = payload.clone();
    tampered[HEADER_LEN] = 200;
    assert!(decode_document(&tampered).is_err());
}

#[test]
fn decode_rejects_node_count_mismatch() {
    let mut payload = encode_document(&all_node_types_document());
    // node_count is the last u32 of the header; bump it by one so the
    // declared records out-run the payload.
    let count_offset = HEADER_LEN - 4;
    let declared = u32::from_le_bytes(
        payload[count_offset..count_offset + 4]
            .try_into()
            .expect("slice"),
    );
    payload[count_offset..count_offset + 4].copy_from_slice(&(declared + 1).to_le_bytes());
    assert!(decode_document(&payload).is_err());
}

#[test]
fn decode_validates_semantics_like_the_json_path() {
    let mut document = all_node_types_document();
    if let SceneNode::Text { font_size_px, .. } = &mut document.frame.nodes[5] {
        *font_size_px = 0.0;
    }
    let payload = encode_document(&document);
    let error =
        decode_document(&payload).expect_err("invalid font_size_px must be rejected on decode");
    assert!(error.to_string().contains("font_size_px"));
}

#[test]
fn decode_sorts_z_order_like_the_json_path() {
    let mut document = all_node_types_document();
    // Hand the encoder an unsorted frame: nodes carry z 0,1,2,... so build
    // a document whose nodes arrive in descending z order.
    let mut nodes = document.frame.nodes.clone();
    nodes.reverse();
    document.frame.nodes = nodes;
    let payload = encode_document(&document);
    let decoded = decode_document(&payload).expect("decode");
    let z: Vec<i64> = decoded
        .frame
        .nodes
        .iter()
        .map(luvatrix_scene::SceneNode::z_index)
        .collect();
    let mut sorted = z.clone();
    sorted.sort();
    assert_eq!(z, sorted, "decoded nodes must be z-sorted");
}

#[test]
fn encode_rejects_non_v0_documents() {
    let mut document = all_node_types_document();
    document.version = 9;
    let error = std::panic::catch_unwind(|| encode_document(&document))
        .expect_err("encode must refuse non-v0 documents");
    let message = panic_message(&error);
    assert!(
        message.contains("version") || message.contains("RUST-11"),
        "panic reason should name the version gate: {message}"
    );
}

#[test]
fn decode_bounds_its_initial_allocation_to_the_payload_size() {
    // A lying node_count on an untrusted payload must fail as an error,
    // never as an allocation amplification: the declared count cannot
    // exceed the payload's byte length (every node record needs at least
    // its tag byte), and the initial capacity is bounded by that.
    let mut payload = encode_document(&all_node_types_document());
    let count_offset = HEADER_LEN - 4;
    payload[count_offset..count_offset + 4].copy_from_slice(&u32::MAX.to_le_bytes());
    // Header only, no node records: the declared 4-billion-node payload
    // must come back as a truncation error.
    let error = decode_document(&payload[..HEADER_LEN])
        .expect_err("a lying node count must be a truncation error, not an allocation");
    assert!(
        error.to_string().contains("truncated"),
        "the failure must name the truncation: {error}"
    );
}

fn panic_message(error: &Box<dyn std::any::Any + Send>) -> String {
    if let Some(text) = error.downcast_ref::<&str>() {
        (*text).to_string()
    } else if let Some(text) = error.downcast_ref::<String>() {
        text.clone()
    } else {
        "unknown panic".to_string()
    }
}
