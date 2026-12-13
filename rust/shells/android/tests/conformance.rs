//! Stage A acceptance for RUST-11 — the Android + Linux Vulkan
//! conformance lane.
//!
//! Per the ledger row:
//! - **desktop Linux `--render` runs the same runtime over Vulkan**: every
//!   test here drives `AndroidRuntime`, which forces the Vulkan backend —
//!   on this lane that is lavapipe (the software-Vulkan driver the
//!   RUST-03..08 checksum goldens are pinned on) — and the suite must be
//!   green there. The backend assertion never skips silently: no Vulkan
//!   adapter is a failure, not a fallback.
//! - **the Android shell renders the bundled scene with checksum parity vs
//!   M1**: the committed `examples/assistant_native` scene presents through
//!   the binary v1 wire (the Android JNI route) and must produce
//!   byte-identical output to the M1 JSON-path lane on the same device.
//! - **text renders through cosmic-text**: real shaping with app-embedded
//!   font bytes (the proven RUST-04 probe fonts — project-authored
//!   synthetic test data, no third-party typeface bytes, so the FFL
//!   boundary holds) — the 5×7 bitmap font is gone on this path; glyph
//!   stats are the evidence.

// The runtime's proven probe-font test-support module is included by path
// so this lane shapes text with the exact fonts the RUST-04 goldens were
// built on; its `luvatrix_runtime::text` references resolve through the
// shell crate's public re-export (the shell's lib target owns the name).
#[path = "../../../luvatrix-runtime/tests/common/mod.rs"]
mod common;

use std::collections::HashSet;
use std::path::PathBuf;

use luvatrix_rt::HeadlessRenderer;
use luvatrix_runtime::AndroidRuntime;
use luvatrix_scene::binary::encode_document;
use luvatrix_scene::{Rgba, SceneDocument, SceneFrame, SceneNode};

const WIDTH: u32 = 390;
const HEIGHT: u32 = 844;

/// The app-embedded font set (bytes + the registration names the chain
/// policy resolves), identical on both lanes so parity is bit-exact.
fn probe_font_sources() -> Vec<(&'static str, Vec<u8>)> {
    let primary = common::build_probe_ttf(&common::primary_spec());
    vec![
        ("ProbeFamily-Regular.ttf", primary.clone()),
        ("ProbeFamily-Bold.ttf", primary),
        (
            "ProbeDejaVuSans.ttf",
            common::build_probe_ttf(&common::fallback_spec()),
        ),
    ]
}

fn probe_font_library() -> luvatrix_rt::text::FontLibrary {
    let mut library = luvatrix_rt::text::FontLibrary::from_dirs(&[]);
    for (name, bytes) in probe_font_sources() {
        library.add_font_bytes(name, bytes);
    }
    library
}

fn repo_path(relative: &str) -> PathBuf {
    // CARGO_MANIFEST_DIR = rust/shells/android — three levels below the
    // repository root.
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .join(relative)
}

fn bundled_scene_document() -> SceneDocument {
    let text = std::fs::read_to_string(repo_path("examples/assistant_native/generated/scene.json"))
        .expect("bundled scene fixture must exist");
    SceneDocument::from_json_str(&text).expect("bundled scene must parse as scene v0")
}

/// Remap path-bearing manifest ids to the bridge's opaque-key contract —
/// the same remap `tools/figma_parity_gate.py` performs before handing
/// asset bytes to the runtime's fail-closed table.
fn sanitize_asset_id(id: &str) -> String {
    let mut out = String::with_capacity(id.len());
    for ch in id.chars() {
        let keep = ch.is_ascii_alphanumeric() || ch == '.' || ch == '_' || ch == '-';
        out.push(if keep { ch } else { '_' });
    }
    while out.starts_with('.') {
        out.replace_range(..1, "_");
    }
    out
}

/// Rewrite the document's image ids to their opaque keys and return the
/// set of ids that need payloads in the asset table.
fn remap_asset_ids(document: &mut SceneDocument) -> Vec<String> {
    let mut ids: Vec<String> = Vec::new();
    for node in &mut document.frame.nodes {
        if let SceneNode::Image { image_id, .. } = node {
            let sanitized = sanitize_asset_id(image_id);
            if !ids.contains(&sanitized) {
                ids.push(sanitized.clone());
            }
            *image_id = sanitized;
        }
    }
    ids
}

/// One tiny synthetic RGBA payload per asset id (the bytes' content is
/// irrelevant to the parity gate — both lanes draw the same ones).
fn synthetic_payload() -> Vec<u8> {
    let mut rgba = Vec::with_capacity(4 * 4 * 4);
    for index in 0..16u8 {
        rgba.extend_from_slice(&[index * 7, 255 - index * 3, 128 + index, 255]);
    }
    rgba
}

fn insert_assets_into_headless(renderer: &mut HeadlessRenderer, ids: &[String]) {
    for id in ids {
        renderer
            .insert_asset(id, 4, 4, synthetic_payload())
            .expect("synthetic asset must insert");
    }
}

fn insert_assets_into_android(runtime: &AndroidRuntime, ids: &[String]) {
    for id in ids {
        runtime
            .insert_asset(id, 4, 4, synthetic_payload())
            .expect("synthetic asset must insert");
    }
}

fn register_probe_fonts(runtime: &AndroidRuntime) {
    for (name, bytes) in probe_font_sources() {
        runtime
            .add_font_bytes(name, bytes)
            .expect("probe font bytes must register");
    }
}

fn distinct_colors(rgba: &[u8]) -> usize {
    rgba.chunks_exact(4)
        .map(|pixel| [pixel[0], pixel[1], pixel[2], pixel[3]])
        .collect::<HashSet<_>>()
        .len()
}

#[test]
fn vulkan_backend_is_forced_and_reported() {
    let runtime = AndroidRuntime::new(WIDTH, HEIGHT).expect("Vulkan runtime must initialize");
    assert_eq!(runtime.adapter_backend_name(), "vulkan");
    assert!(!runtime.adapter_name().is_empty());
}

#[test]
fn bundled_scene_checksum_parity_vs_m1_json_path() {
    let mut document = bundled_scene_document();
    let asset_ids = remap_asset_ids(&mut document);

    // The M1 lane: canonical JSON in through the default headless target.
    let mut m1 = HeadlessRenderer::new(WIDTH, HEIGHT).expect("headless adapter");
    m1.set_font_library(probe_font_library());
    insert_assets_into_headless(&mut m1, &asset_ids);
    m1.present(&document).expect("M1 JSON-path present");
    let m1_checksum = m1.checksum().expect("M1 checksum");
    let m1_frame = m1.frame_rgba().expect("M1 frame readback");

    // The Android/Linux Vulkan lane: binary encoding v1 in through the
    // forced-Vulkan shell runtime, with the same font sources registered.
    let runtime = AndroidRuntime::new(WIDTH, HEIGHT).expect("Vulkan runtime");
    register_probe_fonts(&runtime);
    insert_assets_into_android(&runtime, &asset_ids);
    let payload = encode_document(&document);
    runtime
        .present_document_binary(&payload)
        .expect("binary-path present");
    let shell_checksum = runtime.checksum().expect("shell checksum");
    let mut shell_frame = vec![0u8; WIDTH as usize * HEIGHT as usize * 4];
    runtime
        .frame_rgba_into(&mut shell_frame)
        .expect("shell frame readback");

    assert_eq!(
        m1_checksum, shell_checksum,
        "the binary v1 Vulkan lane must match the M1 JSON lane bit for bit"
    );
    assert_eq!(m1_frame, shell_frame, "frames must be byte-identical");
    assert!(
        distinct_colors(&shell_frame) > 1,
        "the bundled scene must not render blank"
    );

    // Stable frame-to-frame under identical input (the #416 contract).
    runtime
        .present_document_binary(&payload)
        .expect("second present");
    assert_eq!(
        runtime.checksum().expect("second checksum"),
        shell_checksum,
        "identical presents must produce identical checksums"
    );
}

#[test]
fn text_renders_through_cosmic_text_with_app_font_bytes() {
    // The probe font's glyph set: W, A, space (the RUST-04 spec).
    let text = SceneNode::Text {
        text: "WA W".to_string(),
        x: 20.0,
        y: 60.0,
        font_family: common::PRIMARY_FAMILY.to_string(),
        font_size_px: 24.0,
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
    };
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
                    color_rgba: Rgba(10, 12, 16, 255),
                },
                text,
            ],
        },
    };
    let payload = encode_document(&document);
    let runtime = AndroidRuntime::new(WIDTH, HEIGHT).expect("Vulkan runtime");

    // Text without configured fonts fails loudly, never silently skips.
    runtime
        .present_document_binary(&payload)
        .expect_err("text nodes without font sources must fail");

    // The app-embedded FFL path: font bytes in, cosmic-text shaping out.
    register_probe_fonts(&runtime);
    runtime
        .present_document_binary(&payload)
        .expect("text present");
    let stats = runtime.last_text_stats();
    assert!(
        stats.text_glyphs > 0,
        "cosmic-text must shape at least one glyph (stats: {stats:?})"
    );
    assert!(
        stats.text_draw_calls >= 1,
        "the text pass must record draw calls (stats: {stats:?})"
    );

    // And the text actually paints: the frame differs from the clear-only
    // document it sits on.
    let text_checksum = runtime.checksum().expect("text frame checksum");
    let mut clear_only = document.clone();
    clear_only.frame.nodes.truncate(1);
    runtime
        .present_document_binary(&encode_document(&clear_only))
        .expect("clear-only present");
    let clear_checksum = runtime.checksum().expect("clear-only checksum");
    assert_ne!(
        text_checksum, clear_checksum,
        "shaped text must change the frame"
    );
}

#[test]
fn retained_offset_transform_is_geometry_preserving() {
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
            retained: true,
            nodes: vec![
                SceneNode::Clear {
                    color_rgba: Rgba(0, 0, 0, 255),
                },
                SceneNode::RoundedRect {
                    x: 10.0,
                    y: 10.0,
                    width: 200.0,
                    height: 80.0,
                    radius: 16.0,
                    color_rgba: Rgba(255, 255, 255, 255),
                    z_index: 0,
                    stroke_rgba: Rgba(0, 0, 0, 0),
                    stroke_width: 0.0,
                    stroke_align: luvatrix_scene::StrokeAlign::Inside,
                },
                SceneNode::Rect {
                    x: 5.0,
                    y: 500.0,
                    width: 380.0,
                    height: 80.0,
                    color_rgba: Rgba(10, 12, 16, 255),
                    z_index: 1,
                },
            ],
        },
    };
    let payload = encode_document(&document);
    let runtime = AndroidRuntime::new(WIDTH, HEIGHT).expect("Vulkan runtime");
    runtime
        .present_document_binary(&payload)
        .expect("initial present");
    let digest_before = runtime.geometry_digest().expect("digest before");

    // Transform-only revision: geometry must not rebuild, the frame moves.
    runtime
        .set_content_offset(4.0, 8.0)
        .expect("transform revision");
    let digest_after = runtime.geometry_digest().expect("digest after");
    assert_eq!(
        digest_before, digest_after,
        "content-offset revisions must not rebuild geometry"
    );
    let mut transform_frame = vec![0u8; WIDTH as usize * HEIGHT as usize * 4];
    runtime
        .frame_rgba_into(&mut transform_frame)
        .expect("transform frame readback");

    // A full re-present with the same offset lands on the same pixels —
    // the transform-only path is equivalent to the full path.
    let mut offset_document = document.clone();
    offset_document.frame.content_offset_x = 4.0;
    offset_document.frame.content_offset_y = 8.0;
    offset_document.frame.revision = 2;
    runtime
        .present_document_binary(&encode_document(&offset_document))
        .expect("offset full present");
    let mut full_frame = vec![0u8; WIDTH as usize * HEIGHT as usize * 4];
    runtime
        .frame_rgba_into(&mut full_frame)
        .expect("full frame readback");
    assert_eq!(
        transform_frame, full_frame,
        "transform-only and full re-present must be pixel-identical"
    );
}

#[test]
fn frame_readback_validates_buffer_bounds() {
    let runtime = AndroidRuntime::new(WIDTH, HEIGHT).expect("Vulkan runtime");
    register_probe_fonts(&runtime);
    let mut document = bundled_scene_document();
    let asset_ids = remap_asset_ids(&mut document);
    insert_assets_into_android(&runtime, &asset_ids);
    runtime
        .present_document_binary(&encode_document(&document))
        .expect("present");

    let mut short = vec![0u8; WIDTH as usize * 4];
    assert!(
        runtime.frame_rgba_into(&mut short).is_err(),
        "a short readback buffer must be rejected, never truncated"
    );
    let mut exact = vec![0u8; WIDTH as usize * HEIGHT as usize * 4];
    runtime
        .frame_rgba_into(&mut exact)
        .expect("an exact buffer must be accepted");
}

#[test]
fn malformed_document_payloads_fail_closed() {
    let runtime = AndroidRuntime::new(WIDTH, HEIGHT).expect("Vulkan runtime");
    let err = runtime
        .present_document_binary(b"not a scene")
        .expect_err("garbage payloads must be rejected");
    assert!(!err.to_string().is_empty());

    let mut document = bundled_scene_document();
    let asset_ids = remap_asset_ids(&mut document);
    insert_assets_into_android(&runtime, &asset_ids);
    let payload = encode_document(&document);
    assert!(
        runtime
            .present_document_binary(&payload[..payload.len() / 2])
            .is_err(),
        "truncated payloads must be rejected"
    );
}

#[test]
fn missing_assets_fail_closed_on_present() {
    let runtime = AndroidRuntime::new(WIDTH, HEIGHT).expect("Vulkan runtime");
    let mut document = bundled_scene_document();
    let _asset_ids = remap_asset_ids(&mut document); // intentionally NOT inserted
    let error = runtime
        .present_document_binary(&encode_document(&document))
        .expect_err("presents referencing absent assets must fail");
    assert!(
        error.to_string().contains("asset"),
        "the failure must name the asset contract: {error}"
    );
}
