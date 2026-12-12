//! Stage A acceptance for RUST-05's shadow pipeline.
//!
//! Per the ledger row: shadow nodes render via render-to-texture gaussian
//! with a retained bounded cache, following the same CSS/Figma
//! blur/spread/offset semantics as the CPU rasterizer's `ShadowNode` path
//! (`scene_rasterizer.py::_draw_shadow`: sigma = blur/3, spread grows the
//! silhouette, offset shifts it). Bounded caches are tested here, not left
//! as review notes.
//!
//! Checksum goldens are captured on the lavapipe lane; probe pixels are the
//! driver-independent complement.

use luvatrix_runtime::shadows::{MAX_SHADOW_BLUR_RADIUS, SHADOW_CACHE_MAX_ENTRIES};
use luvatrix_runtime::{HeadlessRenderer, RenderError};
use luvatrix_scene::{Rgba, SceneDocument, SceneFrame, SceneNode};

const WIDTH: usize = 390;
const HEIGHT: usize = 844;

// Captured on the lavapipe lane (see tests/fixtures): ubuntu-24.04 with
// mesa-vulkan-drivers 25.2.8 (llvmpipe), the same image the rust-renderer-core
// CI job pins. Updated only when the shadow pipeline's rendered output
// changes, with the change explained in the diff.
const SHADOW_SCENE_CHECKSUM: u64 = 14_075_073_287_012_702_709;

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

#[allow(clippy::too_many_arguments)]
fn shadow_node(
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    radius: f64,
    color: Rgba,
    offset_x: f64,
    offset_y: f64,
    blur: f64,
    spread: f64,
) -> SceneNode {
    SceneNode::Shadow {
        x,
        y,
        width,
        height,
        radius,
        color_rgba: color,
        offset_x,
        offset_y,
        blur_radius: blur,
        spread,
        z_index: 0,
    }
}

fn shadow_document(nodes: Vec<SceneNode>) -> SceneDocument {
    SceneDocument {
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
    }
}

const LIGHT_BG: Rgba = Rgba(220, 220, 220, 255);

fn clear(color: Rgba) -> SceneNode {
    SceneNode::Clear { color_rgba: color }
}

// ---------------------------------------------------------------------------
// Semantics: blend, blur falloff, spread, offset.
// ---------------------------------------------------------------------------

#[test]
fn shadow_scene_matches_checksum_golden() {
    let mut renderer = renderer();
    let document = load_fixture("shadow_scene.json");
    renderer
        .present(&document)
        .expect("shadow scene must present");
    assert_eq!(
        renderer.checksum().expect("checksum"),
        SHADOW_SCENE_CHECKSUM
    );
}

#[test]
fn shadow_body_blends_like_the_cpu_rasterizer() {
    let mut renderer = renderer();
    let document = load_fixture("shadow_scene.json");
    renderer
        .present(&document)
        .expect("shadow scene must present");
    let rgba = renderer.frame_rgba().expect("frame readback");

    // Deep inside the blurred silhouette, the gaussian field is 1: the
    // shadow is src * alpha + dst * (1 - alpha) with alpha = 180/255 over
    // the (10, 12, 16) backdrop — the same blend _draw_shadow computes.
    assert_pixel(&rgba, 70, 100, [3, 4, 5, 255], "shadow body blend");
    // The white rect (z 1) covers the shadow (z 0) where they overlap.
    assert_pixel(
        &rgba,
        140,
        110,
        [255, 255, 255, 255],
        "rect over shadow body",
    );
    // Far outside the blur extent: untouched backdrop.
    assert_pixel(&rgba, 300, 300, [10, 12, 16, 255], "clear backdrop");
}

#[test]
fn shadow_blur_falls_off_monotonically() {
    let mut renderer = renderer();
    let document = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            40.0,
            40.0,
            300.0,
            160.0,
            0.0,
            Rgba(0, 0, 0, 255),
            0.0,
            0.0,
            12.0,
            0.0,
        ),
    ]);
    renderer
        .present(&document)
        .expect("blur shadow must present");
    let rgba = renderer.frame_rgba().expect("frame readback");

    // Probes along the right edge (x = 340) with kernel reach 12: deep
    // interior is fully shadowed, alpha decays with distance outside, and
    // the backdrop returns exactly at the gaussian reach (the tail beyond
    // 11px outside quantizes to zero alpha).
    let interior = pixel(&rgba, 200, 100)[0];
    let just_outside = pixel(&rgba, 342, 100)[0];
    let further_out = pixel(&rgba, 348, 100)[0];
    let backdrop = pixel(&rgba, 368, 100)[0];
    assert_eq!(interior, 0, "deep interior is fully shadowed");
    assert!(
        just_outside > interior && just_outside < LIGHT_BG.0,
        "just outside the edge the field is partial"
    );
    assert!(
        further_out > just_outside && further_out < LIGHT_BG.0,
        "the field decays with distance"
    );
    assert_eq!(
        backdrop, 220,
        "beyond the gaussian reach the backdrop returns"
    );
}

#[test]
fn shadow_spread_grows_and_shrinks_the_silhouette() {
    let mut renderer = renderer();
    let base = vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            0.0,
            Rgba(0, 0, 0, 255),
            0.0,
            0.0,
            0.0,
            0.0,
        ),
    ];
    renderer
        .present(&shadow_document(base))
        .expect("base shadow must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    assert_pixel(&rgba, 100, 80, [0, 0, 0, 255], "base silhouette interior");
    assert_pixel(
        &rgba,
        158,
        80,
        [220, 220, 220, 255],
        "outside base silhouette",
    );

    // Positive spread grows the silhouette by spread on every side.
    let grown = vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            0.0,
            Rgba(0, 0, 0, 255),
            0.0,
            0.0,
            0.0,
            10.0,
        ),
    ];
    renderer
        .present(&shadow_document(grown))
        .expect("grown shadow must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    assert_pixel(
        &rgba,
        158,
        80,
        [0, 0, 0, 255],
        "inside spread-grown silhouette",
    );
    assert_pixel(
        &rgba,
        166,
        80,
        [220, 220, 220, 255],
        "outside spread-grown silhouette",
    );

    // Negative spread shrinks it.
    let shrunk = vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            0.0,
            Rgba(0, 0, 0, 255),
            0.0,
            0.0,
            0.0,
            -10.0,
        ),
    ];
    renderer
        .present(&shadow_document(shrunk))
        .expect("shrunk shadow must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    assert_pixel(
        &rgba,
        55,
        80,
        [220, 220, 220, 255],
        "base interior now outside shrunk silhouette",
    );
    assert_pixel(&rgba, 90, 80, [0, 0, 0, 255], "shrunk silhouette interior");

    // A spread that consumes the whole box makes the shadow vanish (CSS
    // semantics). The CPU rasterizer instead degenerates to a full-patch
    // rectangle here; that quirk is intentionally not reproduced.
    let vanished = vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            0.0,
            Rgba(0, 0, 0, 255),
            0.0,
            0.0,
            0.0,
            -60.0,
        ),
    ];
    renderer
        .present(&shadow_document(vanished))
        .expect("vanished shadow must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    assert_pixel(
        &rgba,
        100,
        80,
        [220, 220, 220, 255],
        "fully-shrunk shadow paints nothing",
    );
}

#[test]
fn shadow_offset_shifts_the_silhouette() {
    let mut renderer = renderer();
    let document = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            0.0,
            Rgba(0, 0, 0, 255),
            20.0,
            10.0,
            0.0,
            0.0,
        ),
    ]);
    renderer
        .present(&document)
        .expect("offset shadow must present");
    let rgba = renderer.frame_rgba().expect("frame readback");
    // The silhouette shifted to (70..170, 60..120): points inside the
    // original box but outside the offset one stay backdrop.
    assert_pixel(&rgba, 75, 65, [0, 0, 0, 255], "inside offset silhouette");
    assert_pixel(
        &rgba,
        65,
        55,
        [220, 220, 220, 255],
        "inside box, outside offset silhouette",
    );
}

// ---------------------------------------------------------------------------
// Retained bounded cache (stage A test, not a review note).
// ---------------------------------------------------------------------------

#[test]
fn shadow_silhouettes_cache_by_params_not_by_position() {
    let mut renderer = renderer();
    let one = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            8.0,
            Rgba(0, 0, 0, 180),
            0.0,
            4.0,
            12.0,
            0.0,
        ),
    ]);
    renderer.present(&one).expect("first shadow present");
    assert_eq!(renderer.shadow_cache_stats().builds, 1);
    assert_eq!(renderer.shadow_cache_stats().entries, 1);

    // Same params, different position and color: cache hit, no re-render.
    let moved = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            120.0,
            300.0,
            100.0,
            60.0,
            8.0,
            Rgba(20, 20, 80, 90),
            10.0,
            20.0,
            12.0,
            0.0,
        ),
    ]);
    renderer.present(&moved).expect("moved shadow present");
    assert_eq!(
        renderer.shadow_cache_stats().builds,
        1,
        "params, not position, key the cache"
    );
    assert_eq!(renderer.shadow_cache_stats().entries, 1);

    // Re-present: retained, still no re-render.
    renderer.present(&one).expect("re-present");
    assert_eq!(renderer.shadow_cache_stats().builds, 1);

    // Different blur: a new silhouette.
    let reblurred = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            8.0,
            Rgba(0, 0, 0, 180),
            0.0,
            4.0,
            24.0,
            0.0,
        ),
    ]);
    renderer
        .present(&reblurred)
        .expect("re-blurred shadow present");
    assert_eq!(
        renderer.shadow_cache_stats().builds,
        2,
        "new params build a new silhouette"
    );
    assert_eq!(renderer.shadow_cache_stats().entries, 2);
}

#[test]
fn shadow_cache_is_bounded_under_churn() {
    let mut renderer = renderer();
    // ~1 KiB silhouettes under a 4 KiB budget: three fit. Each frame uses a
    // distinct width — position is not part of the cache key, so varying
    // only the position would hit the cache instead of churning it.
    renderer.set_shadow_cache_budget_bytes(4 * 1024);
    for index in 0..8u32 {
        let document = shadow_document(vec![
            clear(LIGHT_BG),
            shadow_node(
                20.0,
                20.0,
                40.0 + f64::from(index),
                20.0,
                0.0,
                Rgba(0, 0, 0, 255),
                0.0,
                0.0,
                0.0,
                0.0,
            ),
        ]);
        renderer
            .present(&document)
            .expect("churn frame must present");
        let stats = renderer.shadow_cache_stats();
        assert!(
            stats.bytes <= 4 * 1024,
            "cache bytes {stats:?} must stay within the budget"
        );
        assert!(
            stats.entries <= SHADOW_CACHE_MAX_ENTRIES,
            "cache entries must stay within the entry cap"
        );
    }
    assert!(
        renderer.shadow_cache_stats().builds > 3,
        "eviction must force re-renders under churn"
    );
}

#[test]
fn shadow_frame_over_budget_fails_with_actionable_error() {
    let mut renderer = renderer();
    renderer.set_shadow_cache_budget_bytes(1024);
    let document = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            8.0,
            Rgba(0, 0, 0, 180),
            0.0,
            0.0,
            12.0,
            0.0,
        ),
    ]);
    match renderer.present(&document) {
        Err(RenderError::TextureBudgetExceeded { needed, budget }) => {
            assert_eq!(budget, 1024);
            assert!(needed > budget);
        }
        other => panic!("expected TextureBudgetExceeded, got {other:?}"),
    }
}

#[test]
fn shadow_blur_is_capped_with_an_actionable_error() {
    let mut renderer = renderer();
    let document = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            0.0,
            Rgba(0, 0, 0, 180),
            0.0,
            0.0,
            MAX_SHADOW_BLUR_RADIUS + 1.0,
            0.0,
        ),
    ]);
    match renderer.present(&document) {
        Err(RenderError::ShadowBlurUnsupported { blur_radius, max }) => {
            assert_eq!(blur_radius, MAX_SHADOW_BLUR_RADIUS + 1.0);
            assert_eq!(max, MAX_SHADOW_BLUR_RADIUS);
        }
        other => panic!("expected ShadowBlurUnsupported, got {other:?}"),
    }

    // At the cap the shadow still renders.
    let capped = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            50.0,
            50.0,
            100.0,
            60.0,
            0.0,
            Rgba(0, 0, 0, 180),
            0.0,
            0.0,
            MAX_SHADOW_BLUR_RADIUS,
            0.0,
        ),
    ]);
    renderer.present(&capped).expect("capped blur must present");
}

#[test]
fn shadow_texture_dimension_is_capped_not_panicked() {
    let mut renderer = renderer();
    let document = shadow_document(vec![
        clear(LIGHT_BG),
        shadow_node(
            0.0,
            0.0,
            300.0,
            200.0,
            0.0,
            Rgba(0, 0, 0, 180),
            0.0,
            0.0,
            0.0,
            5000.0,
        ),
    ]);
    match renderer.present(&document) {
        Err(RenderError::ShadowTextureTooLarge { width, height, max }) => {
            assert!(width > max || height > max);
        }
        other => panic!("expected ShadowTextureTooLarge, got {other:?}"),
    }
}

// ---------------------------------------------------------------------------
// Transform-only revisions and determinism.
// ---------------------------------------------------------------------------

#[test]
fn shadow_content_offset_is_transform_only() {
    let mut renderer = renderer();
    let document = load_fixture("shadow_scene.json");
    renderer
        .present(&document)
        .expect("shadow scene must present");
    let digest_before = renderer.geometry_digest().expect("digest");
    let builds_before = renderer.shadow_cache_stats().builds;

    renderer
        .set_content_offset(10.0, 20.0)
        .expect("transform-only revision");

    assert_eq!(
        renderer.geometry_digest().expect("digest after scroll"),
        digest_before,
        "content offset revisions must not rebuild geometry"
    );
    assert_eq!(
        renderer.shadow_cache_stats().builds,
        builds_before,
        "transform-only revisions must not re-render silhouettes"
    );
    let rgba = renderer.frame_rgba().expect("frame readback");
    // The body probe moves from (70, 100) to (60, 80).
    assert_pixel(&rgba, 60, 80, [3, 4, 5, 255], "shadow body after scroll");
    // The old body position now shows what was at (80, 120) — inside the
    // fixture's white rect, which covers the shadow there (z 1 over z 0).
    assert_pixel(
        &rgba,
        70,
        100,
        [255, 255, 255, 255],
        "old body position now shows the scrolled-in rect",
    );
}

#[test]
fn shadow_render_is_deterministic() {
    let mut renderer = renderer();
    let document = load_fixture("shadow_scene.json");
    renderer.present(&document).expect("first present");
    let first = renderer.frame_rgba().expect("first readback");
    renderer.present(&document).expect("second present");
    let second = renderer.frame_rgba().expect("second readback");
    assert_eq!(first, second, "double render must be byte-identical");
}
