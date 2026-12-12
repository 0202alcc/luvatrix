//! Stage A acceptance for RUST-05's transform module: per-node rotation
//! matches the CPU rasterizer's rotation on shared fixtures.
//!
//! The reference is `scene_rasterizer.py`'s text-mask rotation — Pillow's
//! `Image.rotate(angle, resample=BICUBIC, expand=True)` pasted at the
//! original top-left. Every golden below was measured by running that exact
//! operation (Pillow 6.9.x) on a 100x40 source; the same numbers hold for
//! the rasterizer because it is the same code path.
//!
//! The GPU half of the acceptance draws rotated textured quads through the
//! image pipeline (the entry RUST-04's glyph quads reuse) and probes pixels
//! at the placements the CPU-reference math predicts.

use luvatrix_runtime::transform::Rotation;
use luvatrix_runtime::{HeadlessRenderer, RenderError, TexturedQuad};
use luvatrix_scene::Rgba;

const WIDTH: usize = 100;
const HEIGHT: usize = 40;

fn quantize(point: (f64, f64)) -> (i64, i64) {
    (
        (point.0 - 0.5).round() as i64,
        (point.1 - 0.5).round() as i64,
    )
}

/// Where Pillow's rotate(expand=True) lands each source corner pixel of the
/// 100x40 shared fixture, measured per angle (single-pixel markers,
/// `rotate(angle, NEAREST, expand=True)`; the affine geometry is
/// resample-independent). A NEAREST rotation can light more than one output
/// pixel at fractional boundaries, so each golden is the full set of lit
/// pixels and the predicted placement must be a member.
fn measured_corner_placements(angle: f64) -> Option<[Vec<(i64, i64)>; 4]> {
    let sets: [&[(i64, i64)]; 4] = match angle as i64 {
        0 => [&[(0, 0)], &[(99, 0)], &[(99, 39)], &[(0, 39)]],
        15 => [&[(1, 26)], &[(96, 1)], &[(106, 39)], &[(11, 64)]],
        30 => [&[(1, 50)], &[(87, 1)], &[(106, 35)], &[(20, 84)]],
        45 => [&[(1, 71)], &[(71, 1)], &[(98, 28)], &[(28, 98)]],
        90 => [&[(0, 99)], &[(0, 0)], &[(39, 0)], &[(39, 99)]],
        180 => [&[(99, 39)], &[(0, 39)], &[(0, 0)], &[(99, 0)]],
        270 => [&[(39, 0)], &[(39, 99)], &[(0, 99)], &[(0, 0)]],
        -25 => [
            &[(17, 1)],
            &[(106, 43), (107, 43)],
            &[(90, 78)],
            &[(0, 36), (1, 36)],
        ],
        359 => [&[(1, 0)], &[(100, 2)], &[(100, 41)], &[(1, 39)]],
        400 => [
            &[(1, 64), (1, 65)],
            &[(77, 1)],
            &[(102, 30), (102, 31)],
            &[(26, 94)],
        ],
        _ => return None,
    };
    Some([
        sets[0].to_vec(),
        sets[1].to_vec(),
        sets[2].to_vec(),
        sets[3].to_vec(),
    ])
}

#[test]
fn expanded_size_matches_cpu_rasterizer_goldens() {
    // Pillow rotate(expand=True) output sizes for the 100x40 fixture.
    let goldens: [(f64, (f64, f64)); 10] = [
        (0.0, (100.0, 40.0)),
        (15.0, (108.0, 66.0)),
        (30.0, (108.0, 86.0)),
        (45.0, (100.0, 100.0)),
        (90.0, (40.0, 100.0)),
        (180.0, (100.0, 40.0)),
        (270.0, (40.0, 100.0)),
        (-25.0, (108.0, 80.0)),
        (359.0, (102.0, 42.0)),
        (400.0, (104.0, 96.0)),
    ];
    for (degrees, expected) in goldens {
        let rotation = Rotation::new(degrees);
        assert_eq!(
            rotation.expanded_size(WIDTH as f64, HEIGHT as f64),
            expected,
            "expanded size for {degrees} degrees"
        );
    }
}

#[test]
fn corner_pixel_placements_match_cpu_rasterizer_goldens() {
    for angle in [
        0.0, 15.0, 30.0, 45.0, 90.0, 180.0, 270.0, -25.0, 359.0, 400.0,
    ] {
        let rotation = Rotation::new(angle);
        let measured = measured_corner_placements(angle).expect("known angle");
        for (index, (px, py)) in [(0i64, 0i64), (99, 0), (99, 39), (0, 39)]
            .iter()
            .enumerate()
        {
            let dest = rotation.dest_pixel_center(*px, *py, WIDTH as f64, HEIGHT as f64);
            let predicted = quantize(dest);
            assert!(
                measured[index].contains(&predicted),
                "source pixel ({px}, {py}) at {angle} degrees: predicted \
                 {predicted:?}, measured lit pixels {:?}",
                measured[index]
            );
        }
    }
}

#[test]
fn interior_pixel_placements_match_cpu_rasterizer_goldens() {
    // Interior probes measured with a coordinate-encoding mask rotated the
    // same way (out pixel <- source pixel).
    let goldens: [(f64, i64, i64, i64, i64); 11] = [
        (15.0, 50, 20, 54, 33),
        (30.0, 50, 20, 54, 43),
        (45.0, 50, 20, 50, 50),
        (-25.0, 50, 20, 54, 40),
        (-25.0, 6, 6, 20, 9),
        (359.0, 50, 20, 51, 21),
        (359.0, 1, 2, 2, 2),
        (359.0, 4, 7, 5, 7),
        (359.0, 19, 9, 20, 9),
        (359.0, 0, 27, 1, 27),
        (359.0, 0, 0, 1, 0),
    ];
    for (degrees, px, py, out_x, out_y) in goldens {
        let rotation = Rotation::new(degrees);
        let dest = rotation.dest_pixel_center(px, py, WIDTH as f64, HEIGHT as f64);
        assert_eq!(
            quantize(dest),
            (out_x, out_y),
            "source pixel ({px}, {py}) at {degrees} degrees"
        );
    }
}

#[test]
fn rotation_identity_and_normalization() {
    assert!(Rotation::new(0.0).is_identity());
    assert!(Rotation::new(360.0).is_identity());
    assert!(Rotation::new(-720.0).is_identity());
    assert!(!Rotation::new(0.5).is_identity());

    // Pillow folds angles modulo 360 before rotating.
    let wrapped = Rotation::new(400.0).expanded_size(WIDTH as f64, HEIGHT as f64);
    let direct = Rotation::new(40.0).expanded_size(WIDTH as f64, HEIGHT as f64);
    assert_eq!(wrapped, direct);
}

#[test]
fn dest_quad_corners_preserve_geometry_and_anchor() {
    for degrees in [
        0.0, 15.0, 30.0, 45.0, 90.0, 180.0, 270.0, -25.0, 359.0, 400.0,
    ] {
        let rotation = Rotation::new(degrees);
        let (x, y) = (37.0, 53.0);
        let corners = rotation.dest_quad_corners(x, y, WIDTH as f64, HEIGHT as f64);

        // Rotation is rigid: side lengths survive.
        let dist =
            |a: (f64, f64), b: (f64, f64)| ((a.0 - b.0).powi(2) + (a.1 - b.1).powi(2)).sqrt();
        assert!(
            (dist(corners[0], corners[1]) - WIDTH as f64).abs() < 1e-9,
            "top edge length at {degrees} degrees"
        );
        assert!(
            (dist(corners[1], corners[2]) - HEIGHT as f64).abs() < 1e-9,
            "right edge length at {degrees} degrees"
        );

        // The CPU rasterizer pastes the expanded mask's top-left at
        // (x, y), so the content center drifts to (x + expand/2,
        // y + expand/2).
        let (expand_w, expand_h) = rotation.expanded_size(WIDTH as f64, HEIGHT as f64);
        let centroid_x = (corners[0].0 + corners[1].0 + corners[2].0 + corners[3].0) / 4.0;
        let centroid_y = (corners[0].1 + corners[1].1 + corners[2].1 + corners[3].1) / 4.0;
        assert!(
            (centroid_x - (x + expand_w / 2.0)).abs() < 1e-9,
            "centroid x at {degrees} degrees"
        );
        assert!(
            (centroid_y - (y + expand_h / 2.0)).abs() < 1e-9,
            "centroid y at {degrees} degrees"
        );
    }
}

#[test]
fn identity_quad_corners_are_the_plain_rect() {
    let corners = Rotation::new(0.0).dest_quad_corners(37.0, 53.0, 100.0, 40.0);
    assert_eq!(
        corners,
        [(37.0, 53.0), (137.0, 53.0), (137.0, 93.0), (37.0, 93.0)]
    );
}

// ---------------------------------------------------------------------------
// GPU acceptance: rotated textured quads land where the CPU-reference math
// puts them.
// ---------------------------------------------------------------------------

fn white_asset_table() -> luvatrix_runtime::AssetTable {
    let mut table = luvatrix_runtime::AssetTable::new();
    let (w, h) = (100u32, 40u32);
    let bytes = vec![255u8; (w * h * 4) as usize];
    table
        .insert("white", w, h, bytes)
        .expect("white asset must insert");
    table
}

fn frame_rgba(renderer: &HeadlessRenderer) -> Vec<u8> {
    renderer.frame_rgba().expect("frame readback")
}

fn assert_pixel(rgba: &[u8], width: usize, x: usize, y: usize, expected: [u8; 4], what: &str) {
    let index = (y * width + x) * 4;
    let actual = [
        rgba[index],
        rgba[index + 1],
        rgba[index + 2],
        rgba[index + 3],
    ];
    assert_eq!(
        actual, expected,
        "probe {what} at ({x}, {y}) — got {actual:?}, want {expected:?}"
    );
}

#[test]
fn rotated_textured_quad_lands_where_cpu_rasterizer_puts_it() {
    let mut renderer = HeadlessRenderer::new(220, 200).expect("headless renderer");
    renderer.set_asset_table(white_asset_table());

    // Source rect 100x40 pasted at (37, 53), rotated 30 degrees: the
    // transform math predicts the quad covers its pivot while the
    // unrotated top-left corner region falls outside.
    let quad = TexturedQuad {
        asset_id: "white".to_string(),
        x: 37.0,
        y: 53.0,
        width: 100.0,
        height: 40.0,
        rotation_deg: 30.0,
        opacity: 1.0,
    };
    renderer
        .present_textured_quads(Rgba(0, 0, 0, 255), &[quad])
        .expect("rotated quad must present");

    let rgba = frame_rgba(&renderer);
    let white = [255, 255, 255, 255];
    let black = [0, 0, 0, 255];
    // Pivot: the source center drifts to (37 + 100/2 + expand_x/2,
    // 53 + 40/2 + expand_y/2) = (91, 96) for the measured expand (108, 86).
    assert_pixel(&rgba, 220, 91, 96, white, "rotated quad pivot");
    // Deep interior, well away from every edge.
    assert_pixel(&rgba, 220, 85, 90, white, "rotated quad interior");
    // Unrotated top-left corner region: outside the rotated quad.
    assert_pixel(&rgba, 220, 40, 56, black, "outside rotated quad (top-left)");
    assert_pixel(
        &rgba,
        220,
        52,
        62,
        black,
        "outside rotated quad (left edge)",
    );
}

#[test]
fn unrotated_textured_quad_control_probes() {
    let mut renderer = HeadlessRenderer::new(220, 200).expect("headless renderer");
    renderer.set_asset_table(white_asset_table());
    let quad = TexturedQuad::new("white", 37.0, 53.0, 100.0, 40.0);
    renderer
        .present_textured_quads(Rgba(0, 0, 0, 255), &[quad])
        .expect("quad must present");
    let rgba = frame_rgba(&renderer);
    assert_pixel(
        &rgba,
        220,
        42,
        58,
        [255, 255, 255, 255],
        "interior near top-left",
    );
    assert_pixel(
        &rgba,
        220,
        132,
        88,
        [255, 255, 255, 255],
        "interior near bottom-right",
    );
    assert_pixel(
        &rgba,
        220,
        40,
        56,
        [255, 255, 255, 255],
        "was-outside probe now inside",
    );
    assert_pixel(&rgba, 220, 200, 180, [0, 0, 0, 255], "background");
}

#[test]
fn rotated_quad_content_offset_is_transform_only() {
    let mut renderer = HeadlessRenderer::new(220, 200).expect("headless renderer");
    renderer.set_asset_table(white_asset_table());
    let quad = TexturedQuad {
        asset_id: "white".to_string(),
        x: 37.0,
        y: 53.0,
        width: 100.0,
        height: 40.0,
        rotation_deg: 30.0,
        opacity: 1.0,
    };
    renderer
        .present_textured_quads(Rgba(0, 0, 0, 255), &[quad])
        .expect("rotated quad must present");
    let digest_before = renderer.geometry_digest().expect("digest");
    let rgba_before = frame_rgba(&renderer);
    assert_pixel(
        &rgba_before,
        220,
        91,
        96,
        [255, 255, 255, 255],
        "pivot before scroll",
    );
    let uploads_before = renderer.image_cache_stats().builds;

    renderer
        .set_content_offset(10.0, 20.0)
        .expect("transform-only revision");

    assert_eq!(
        renderer.geometry_digest().expect("digest after scroll"),
        digest_before,
        "content offset revisions must not rebuild geometry"
    );
    assert_eq!(
        renderer.image_cache_stats().builds,
        uploads_before,
        "transform-only revisions must not re-upload textures"
    );
    let rgba_after = frame_rgba(&renderer);
    // Content moves up-left by (10, 20): the pivot lands at (81, 76).
    assert_pixel(
        &rgba_after,
        220,
        81,
        76,
        [255, 255, 255, 255],
        "pivot after scroll",
    );
    assert_pixel(
        &rgba_after,
        220,
        91,
        96,
        [0, 0, 0, 255],
        "old pivot now background",
    );
}

#[test]
fn textured_quad_opacity_multiplies_over_the_backplate() {
    let mut renderer = HeadlessRenderer::new(64, 64).expect("headless renderer");
    let mut table = luvatrix_runtime::AssetTable::new();
    let bytes = vec![255u8, 0, 0, 255];
    table
        .insert("dot", 1, 1, bytes)
        .expect("dot asset must insert");
    renderer.set_asset_table(table);

    let half = TexturedQuad {
        asset_id: "dot".to_string(),
        x: 10.0,
        y: 10.0,
        width: 20.0,
        height: 20.0,
        opacity: 0.5,
        rotation_deg: 0.0,
    };
    renderer
        .present_textured_quads(Rgba(255, 255, 255, 255), &[half])
        .expect("half-opacity quad must present");
    let rgba = frame_rgba(&renderer);
    // Straight-alpha source over opaque white: 255 * 0.5 + 255 * 0.5 = 255
    // for the red channel, 0 * 0.5 + 255 * 0.5 = 127.5 for the others —
    // stored truncated, matching the CPU rasterizer's
    // `np.clip(...).astype(np.uint8)` truncation.
    assert_pixel(
        &rgba,
        64,
        20,
        20,
        [255, 127, 127, 255],
        "50% red over white",
    );

    // Opacity clamps to [0, 1]: 2.0 behaves like 1.0.
    let over = TexturedQuad {
        asset_id: "dot".to_string(),
        x: 10.0,
        y: 10.0,
        width: 20.0,
        height: 20.0,
        opacity: 2.0,
        rotation_deg: 0.0,
    };
    renderer
        .present_textured_quads(Rgba(255, 255, 255, 255), &[over])
        .expect("clamped-opacity quad must present");
    let rgba = frame_rgba(&renderer);
    assert_pixel(&rgba, 64, 20, 20, [255, 0, 0, 255], "opacity clamps at 1");

    let under = TexturedQuad {
        asset_id: "dot".to_string(),
        x: 10.0,
        y: 10.0,
        width: 20.0,
        height: 20.0,
        opacity: -1.0,
        rotation_deg: 0.0,
    };
    renderer
        .present_textured_quads(Rgba(255, 255, 255, 255), &[under])
        .expect("clamped-opacity quad must present");
    let rgba = frame_rgba(&renderer);
    assert_pixel(
        &rgba,
        64,
        20,
        20,
        [255, 255, 255, 255],
        "opacity clamps at 0",
    );
}

#[test]
fn textured_quad_with_unknown_asset_fails_closed() {
    let mut renderer = HeadlessRenderer::new(32, 32).expect("headless renderer");
    let quad = TexturedQuad::new("missing", 0.0, 0.0, 8.0, 8.0);
    match renderer.present_textured_quads(Rgba(0, 0, 0, 255), &[quad]) {
        Err(RenderError::MissingAsset { image_id }) => assert_eq!(image_id, "missing"),
        other => panic!("expected MissingAsset, got {other:?}"),
    }
}
