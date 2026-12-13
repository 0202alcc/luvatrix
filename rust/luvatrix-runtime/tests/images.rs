//! Stage A acceptance for RUST-05's image pipeline.
//!
//! Per the ledger row: image nodes sample from the asset table
//! (`id -> hash -> bytes`) with opacity; uploads retain across frames in a
//! bounded LRU cache; content offset stays a transform-only revision; the
//! parser is fuzzed against path traversal from scene JSON; bounded texture
//! memory is a test, not a review note.
//!
//! Checksum goldens are captured on the lavapipe lane (the CI image pins
//! ubuntu-24.04 + mesa-vulkan-drivers); probe pixels are the
//! driver-independent complement.

use luvatrix_runtime::images::MAX_IMAGE_ID_LEN;
use luvatrix_runtime::{fnv1a64, AssetTable, HeadlessRenderer, RenderError};
use luvatrix_scene::{Rgba, SceneDocument, SceneFrame, SceneNode};

const WIDTH: usize = 390;
const HEIGHT: usize = 844;

// Captured on the lavapipe lane (see tests/fixtures): ubuntu-24.04 with
// mesa-vulkan-drivers 25.2.8 (llvmpipe), the same image the rust-renderer-core
// CI job pins. Updated only when the image pipeline's rendered output
// changes, with the change explained in the diff.
const IMAGE_SCENE_CHECKSUM: u64 = 16_184_787_893_743_668_449;
const MIXED_SCENE_CHECKSUM: u64 = 5_935_107_005_300_596_661;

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

/// The fixture asset table: solid red 40x40 and 50%-alpha green 24x24.
fn fixture_assets() -> AssetTable {
    let mut table = AssetTable::new();
    let red = solid(255, 0, 0, 255, 40, 40);
    table
        .insert("solid-red", 40, 40, red)
        .expect("solid-red asset must insert");
    let green = solid(0, 200, 80, 128, 24, 24);
    table
        .insert("half-green", 24, 24, green)
        .expect("half-green asset must insert");
    table
}

fn solid(r: u8, g: u8, b: u8, a: u8, width: u32, height: u32) -> Vec<u8> {
    let mut bytes = Vec::with_capacity((width * height * 4) as usize);
    for _ in 0..(width * height) {
        bytes.extend_from_slice(&[r, g, b, a]);
    }
    bytes
}

// ---------------------------------------------------------------------------
// Asset table validation (stage F: ids and hashes, no path traversal).
// ---------------------------------------------------------------------------

const TRAVERSAL_CORPUS: &[&str] = &[
    "",
    ".",
    "..",
    "./x",
    "../x",
    "a/../../b",
    "/etc/passwd",
    "a/b",
    "a\\b",
    "..\\win",
    "C:\\x",
    "a\0b",
    "a\nb",
    ".hidden",
];

#[test]
fn asset_table_rejects_traversal_shaped_ids() {
    let mut table = AssetTable::new();
    let bytes = solid(255, 0, 0, 255, 2, 2);
    for id in TRAVERSAL_CORPUS {
        match table.insert(id, 2, 2, bytes.clone()) {
            Err(RenderError::InvalidAssetId { image_id }) => {
                assert_eq!(image_id, *id, "rejected id must round-trip in the error");
            }
            other => panic!("corpus id {id:?} must be rejected, got {other:?}"),
        }
    }
    let long = "a".repeat(MAX_IMAGE_ID_LEN + 1);
    assert!(matches!(
        table.insert(&long, 2, 2, bytes),
        Err(RenderError::InvalidAssetId { .. })
    ));
    // The table stayed empty: nothing was stored under a hostile id.
    assert_eq!(table.len(), 0);
}

#[test]
fn asset_table_accepts_opaque_ids() {
    let mut table = AssetTable::new();
    let bytes = solid(255, 0, 0, 255, 2, 2);
    for id in ["icon-close", "hero@2x", "photo_01", "café", "a.b"] {
        table
            .insert(id, 2, 2, bytes.clone())
            .unwrap_or_else(|err| panic!("id {id:?} must be accepted: {err}"));
        assert!(table.contains(id));
    }
    assert_eq!(table.len(), 5);
}

#[test]
fn asset_table_verifies_content_hashes() {
    let mut table = AssetTable::new();
    let bytes = solid(255, 0, 0, 255, 2, 2);
    let hash = fnv1a64(&bytes);
    table
        .insert_with_hash("red", hash, 2, 2, bytes.clone())
        .expect("matching hash must insert");
    match table.insert_with_hash("bad", hash + 1, 2, 2, bytes) {
        Err(RenderError::AssetHashMismatch {
            image_id,
            expected,
            actual,
        }) => {
            assert_eq!(image_id, "bad");
            assert_eq!(expected, hash + 1);
            assert_eq!(actual, hash);
        }
        other => panic!("expected AssetHashMismatch, got {other:?}"),
    }
    assert_eq!(table.len(), 1);
}

#[test]
fn asset_table_validates_payload_shape_and_dims() {
    let mut table = AssetTable::new();
    match table.insert("short", 2, 2, vec![255, 0, 0, 255]) {
        Err(RenderError::AssetBytesMismatch {
            expected, actual, ..
        }) => {
            assert_eq!(expected, 16);
            assert_eq!(actual, 4);
        }
        other => panic!("expected AssetBytesMismatch, got {other:?}"),
    }
    assert!(matches!(
        table.insert("flat", 0, 4, Vec::new()),
        Err(RenderError::AssetDimsInvalid { .. })
    ));
    assert!(matches!(
        table.insert("wide", u32::MAX, 2, Vec::new()),
        Err(RenderError::AssetDimsInvalid { .. })
    ));
    assert_eq!(table.len(), 0);
}

#[test]
fn asset_table_payload_is_bounded() {
    let mut table = AssetTable::new();
    // 4 MiB payloads: 16 fit within the 64 MiB table bound, the 17th fails.
    let block = 1024u32;
    let payload = vec![0u8; (block * block * 4) as usize];
    for index in 0..16u64 {
        let id = format!("asset-{index}");
        table
            .insert(&id, block, block, payload.clone())
            .unwrap_or_else(|err| panic!("asset {index} must insert: {err}"));
    }
    match table.insert("asset-16", block, block, payload) {
        Err(RenderError::AssetTableBytesExceeded { bytes, max }) => {
            assert!(bytes > max, "reported total must exceed the bound");
        }
        other => panic!("expected AssetTableBytesExceeded, got {other:?}"),
    }
}

#[test]
fn asset_replacement_at_a_full_table_fits() {
    let mut table = AssetTable::new();
    // Fill the table to exactly the 64 MiB bound with 16 x 4 MiB assets.
    let block = 1024u32;
    let four_mib = vec![1u8; (block * block * 4) as usize];
    for index in 0..16u64 {
        let id = format!("asset-{index}");
        table
            .insert(&id, block, block, four_mib.clone())
            .unwrap_or_else(|err| panic!("asset {index} must insert: {err}"));
    }
    assert_eq!(table.payload_bytes(), 64 * 1024 * 1024);

    // Re-installing a byte-identical payload under an existing id is a
    // no-op fit: the replaced entry's bytes credit back before the bound
    // is checked, so a full table never spuriously rejects a refresh.
    table
        .insert("asset-0", block, block, four_mib.clone())
        .expect("replacing an asset at a full table must not double-count");
    assert_eq!(table.payload_bytes(), 64 * 1024 * 1024);

    // A smaller replacement payload frees headroom.
    let two_mib = vec![2u8; (512 * 1024 * 4) as usize];
    table
        .insert("asset-0", 512, 1024, two_mib)
        .expect("smaller replacement must fit");
    assert_eq!(table.payload_bytes(), 62 * 1024 * 1024);

    // A larger replacement that would push the table over the bound still
    // fails — crediting back the old payload must not loosen the cap.
    let five_mib = vec![3u8; (1280 * 1024 * 4) as usize];
    match table.insert("asset-0", 1280, 1024, five_mib) {
        Err(RenderError::AssetTableBytesExceeded { bytes, max }) => {
            // 62 MiB - 2 MiB + 5 MiB = 65 MiB over the 64 MiB bound.
            assert_eq!(bytes, 65 * 1024 * 1024);
            assert_eq!(max, 64 * 1024 * 1024);
        }
        other => panic!("expected AssetTableBytesExceeded, got {other:?}"),
    }
}

#[test]
fn scene_image_resolution_fails_closed() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());

    // Valid-shaped but absent id.
    let absent = fixture_with_image_id("not-in-table");
    match renderer.present(&absent) {
        Err(RenderError::MissingAsset { image_id }) => assert_eq!(image_id, "not-in-table"),
        other => panic!("expected MissingAsset, got {other:?}"),
    }

    // Traversal-shaped id straight from scene JSON.
    for hostile in ["../escape", "a/b", "..\\win"] {
        let document = fixture_with_image_id(hostile);
        match renderer.present(&document) {
            Err(RenderError::InvalidAssetId { image_id }) => assert_eq!(image_id, hostile),
            other => panic!("expected InvalidAssetId for {hostile:?}, got {other:?}"),
        }
    }
}

fn fixture_with_image_id(image_id: &str) -> SceneDocument {
    let document = load_fixture("image_scene.json");
    let mut frame = document.frame.clone();
    for node in &mut frame.nodes {
        if let SceneNode::Image { image_id: id, .. } = node {
            *id = image_id.to_string();
        }
    }
    SceneDocument { version: 0, frame }
}

// ---------------------------------------------------------------------------
// Rendering acceptance: probes, retention, bounds, offset, determinism.
// ---------------------------------------------------------------------------

#[test]
fn image_scene_matches_checksum_golden() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("image_scene.json");
    renderer
        .present(&document)
        .expect("image scene must present");
    assert_eq!(renderer.checksum().expect("checksum"), IMAGE_SCENE_CHECKSUM);
}

#[test]
fn image_scene_matches_probe_pixels() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("image_scene.json");
    renderer
        .present(&document)
        .expect("image scene must present");
    let rgba = renderer.frame_rgba().expect("frame readback");

    assert_pixel(&rgba, 40, 40, [255, 0, 0, 255], "opaque red image interior");
    // Straight-alpha texture over the backdrop: 0.502 * green + 0.498 * bg.
    assert_pixel(
        &rgba,
        112,
        52,
        [8, 110, 54, 255],
        "half-alpha green interior",
    );
    // Same asset drawn at a different rect: one texture, stretched.
    assert_pixel(
        &rgba,
        85,
        312,
        [255, 0, 0, 255],
        "stretched red image interior",
    );
    assert_pixel(&rgba, 350, 700, [16, 20, 28, 255], "clear background");
}

#[test]
fn image_uploads_retain_across_presents() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("image_scene.json");

    renderer.present(&document).expect("first present");
    let after_first = renderer.image_cache_stats();
    // Three image nodes, two distinct assets: each asset uploads once.
    assert_eq!(after_first.entries, 2);
    assert_eq!(after_first.builds, 2);
    assert!(after_first.bytes > 0);

    renderer.present(&document).expect("second present");
    let after_second = renderer.image_cache_stats();
    assert_eq!(
        after_second.builds, after_first.builds,
        "re-present must retain textures"
    );
    assert_eq!(after_second.entries, after_first.entries);
}

#[test]
fn image_texture_cache_is_bounded() {
    let mut renderer = HeadlessRenderer::new(64, 64).expect("headless renderer");
    // 1 KiB textures under a 4 KiB budget: only a handful fit.
    renderer.set_image_cache_budget_bytes(4 * 1024);
    let mut table = AssetTable::new();
    for index in 0..12u32 {
        let bytes = vec![index as u8; 16 * 16 * 4];
        table
            .insert(&format!("img-{index}"), 16, 16, bytes)
            .expect("asset must insert");
    }
    renderer.set_asset_table(table);

    // Present one distinct image per frame: the cache keeps at most the
    // budget's worth of entries and never grows past it.
    for index in 0..12u32 {
        let document = single_image_document(&format!("img-{index}"));
        renderer
            .present(&document)
            .expect("image frame must present");
        let stats = renderer.image_cache_stats();
        assert!(
            stats.bytes <= 4 * 1024,
            "cache bytes {stats:?} must stay within the budget"
        );
        assert!(
            stats.entries <= luvatrix_runtime::images::IMAGE_CACHE_MAX_ENTRIES,
            "cache entries must stay within the entry cap"
        );
    }
    // All twelve passed through a 4 KiB budget that holds four entries:
    // builds must exceed four, proving eviction actually ran.
    assert!(
        renderer.image_cache_stats().builds > 4,
        "eviction must force re-builds under churn"
    );
}

#[test]
fn image_frame_over_budget_fails_with_actionable_error() {
    let mut renderer = HeadlessRenderer::new(64, 64).expect("headless renderer");
    renderer.set_image_cache_budget_bytes(1024);
    let mut table = AssetTable::new();
    for index in 0..4u32 {
        let bytes = vec![index as u8; 16 * 16 * 4];
        table
            .insert(&format!("img-{index}"), 16, 16, bytes)
            .expect("asset must insert");
    }
    renderer.set_asset_table(table);

    // One frame needing 4 KiB against a 1 KiB budget.
    let mut nodes = vec![SceneNode::Clear {
        color_rgba: Rgba(0, 0, 0, 255),
    }];
    for index in 0..4u32 {
        nodes.push(SceneNode::Image {
            image_id: format!("img-{index}"),
            x: 0.0,
            y: 0.0,
            width: 8.0,
            height: 8.0,
            z_index: 0,
        });
    }
    let document = SceneDocument {
        version: 0,
        frame: SceneFrame {
            revision: 1,
            logical_width: 64,
            logical_height: 64,
            display_width: 64,
            display_height: 64,
            ts_ns: 1,
            presentation_mode: None,
            content_offset_x: 0.0,
            content_offset_y: 0.0,
            retained: false,
            nodes,
        },
    };
    match renderer.present(&document) {
        Err(RenderError::TextureBudgetExceeded { needed, budget }) => {
            assert_eq!(budget, 1024);
            assert!(needed > budget);
        }
        other => panic!("expected TextureBudgetExceeded, got {other:?}"),
    }
}

#[test]
fn image_content_offset_is_transform_only() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("image_scene.json");
    renderer
        .present(&document)
        .expect("image scene must present");
    let digest_before = renderer.geometry_digest().expect("digest");
    let uploads_before = renderer.image_cache_stats().builds;
    let rgba_before = renderer.frame_rgba().expect("frame readback");
    assert_pixel(
        &rgba_before,
        40,
        40,
        [255, 0, 0, 255],
        "image interior before scroll",
    );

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
    let rgba_after = renderer.frame_rgba().expect("frame readback");
    assert_pixel(
        &rgba_after,
        30,
        20,
        [255, 0, 0, 255],
        "image interior after scroll",
    );
    assert_pixel(
        &rgba_after,
        40,
        40,
        [16, 20, 28, 255],
        "old position now background",
    );
}

#[test]
fn image_render_is_deterministic() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("image_scene.json");
    renderer.present(&document).expect("first present");
    let first = renderer.frame_rgba().expect("first readback");
    renderer.present(&document).expect("second present");
    let second = renderer.frame_rgba().expect("second readback");
    assert_eq!(first, second, "double render must be byte-identical");
}

#[test]
fn mixed_scene_matches_checksum_and_probes() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("mixed_scene.json");
    renderer
        .present(&document)
        .expect("mixed scene must present");
    assert_eq!(renderer.checksum().expect("checksum"), MIXED_SCENE_CHECKSUM);

    let rgba = renderer.frame_rgba().expect("frame readback");
    assert_pixel(
        &rgba,
        160,
        105,
        [255, 255, 255, 255],
        "rounded rect interior",
    );
    assert_pixel(&rgba, 200, 400, [0, 122, 255, 255], "circle center");
    assert_pixel(&rgba, 190, 240, [255, 0, 0, 255], "image interior");
    // Shadow body deep inside the silhouette, outside every other node:
    // alpha 90/255 over the (16, 20, 28) backdrop.
    assert_pixel(&rgba, 100, 600, [10, 13, 18, 255], "shadow body blend");
    assert_pixel(&rgba, 350, 100, [16, 20, 28, 255], "clear background");
}

#[test]
fn mixed_scene_content_offset_is_transform_only() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("mixed_scene.json");
    renderer
        .present(&document)
        .expect("mixed scene must present");
    let digest_before = renderer.geometry_digest().expect("digest");
    let shadow_builds_before = renderer.shadow_cache_stats().builds;
    let image_builds_before = renderer.image_cache_stats().builds;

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
        shadow_builds_before,
        "transform-only revisions must not re-render shadows"
    );
    assert_eq!(
        renderer.image_cache_stats().builds,
        image_builds_before,
        "transform-only revisions must not re-upload images"
    );
    let rgba = renderer.frame_rgba().expect("frame readback");
    // Content shifted up-left by (10, 20): the shadow body probe moves from
    // (100, 600) to (90, 580).
    assert_pixel(
        &rgba,
        90,
        580,
        [10, 13, 18, 255],
        "shadow body after scroll",
    );
    assert_pixel(
        &rgba,
        150,
        85,
        [255, 255, 255, 255],
        "rounded rect after scroll",
    );
}

#[test]
fn mixed_scene_render_is_deterministic() {
    let mut renderer = renderer();
    renderer.set_asset_table(fixture_assets());
    let document = load_fixture("mixed_scene.json");
    renderer.present(&document).expect("first present");
    let first = renderer.frame_rgba().expect("first readback");
    renderer.present(&document).expect("second present");
    let second = renderer.frame_rgba().expect("second readback");
    assert_eq!(first, second, "double render must be byte-identical");
}

fn single_image_document(image_id: &str) -> SceneDocument {
    SceneDocument {
        version: 0,
        frame: SceneFrame {
            revision: 1,
            logical_width: 64,
            logical_height: 64,
            display_width: 64,
            display_height: 64,
            ts_ns: 1,
            presentation_mode: None,
            content_offset_x: 0.0,
            content_offset_y: 0.0,
            retained: false,
            nodes: vec![
                SceneNode::Clear {
                    color_rgba: Rgba(0, 0, 0, 255),
                },
                SceneNode::Image {
                    image_id: image_id.to_string(),
                    x: 4.0,
                    y: 4.0,
                    width: 8.0,
                    height: 8.0,
                    z_index: 0,
                },
            ],
        },
    }
}

// ---------------------------------------------------------------------------
// Stage F fuzz: hostile scene JSON and hostile table inserts, bounded and
// deterministic (fixed seed), asserting fail-closed classification and no
// panics.
// ---------------------------------------------------------------------------

struct Lcg(u64);

impl Lcg {
    fn next(&mut self) -> u64 {
        self.0 = self
            .0
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1_442_695_040_888_963_407);
        self.0
    }

    fn below(&mut self, bound: u64) -> u64 {
        self.next() % bound
    }
}

#[test]
fn scene_json_image_ids_fuzz_fail_closed() {
    let mut rng = Lcg(0x1u64);
    let mut renderer = HeadlessRenderer::new(32, 32).expect("headless renderer");
    renderer.set_asset_table(fixture_assets());
    let template = std::fs::read_to_string("tests/fixtures/image_scene.json")
        .expect("image fixture must exist");

    for _ in 0..240 {
        // Mutate the image ids: corpus splices and random id strings.
        let mut text = template.clone();
        let choice = rng.below(3);
        let replacement = if choice == 0 {
            let corpus = TRAVERSAL_CORPUS[rng.below(TRAVERSAL_CORPUS.len() as u64) as usize];
            corpus.to_string()
        } else {
            let len = rng.below(20) as usize;
            (0..len)
                .map(|_| {
                    let byte = rng.below(96) as u8 + 32;
                    byte as char
                })
                .collect::<String>()
        };
        text = text.replace("\"solid-red\"", &format!("{replacement:?}"));
        if choice == 2 {
            text = text.replace("\"half-green\"", &format!("{replacement:?}"));
        }

        // Parse must never panic; hostile ids must classify as table errors.
        if let Ok(mut document) = SceneDocument::from_json_str(&text) {
            document.frame.revision = 1;
            match renderer.present(&document) {
                Ok(()) => {
                    // Only genuinely valid opaque ids already in the table
                    // can render; the fixture table holds exactly
                    // solid-red and half-green.
                    for node in &document.frame.nodes {
                        if let SceneNode::Image { image_id, .. } = node {
                            assert!(
                                image_id == "solid-red" || image_id == "half-green",
                                "unexpected render for id {image_id:?}"
                            );
                        }
                    }
                }
                Err(RenderError::InvalidAssetId { .. }) | Err(RenderError::MissingAsset { .. }) => {
                }
                other => panic!("unexpected present outcome for hostile id: {other:?}"),
            }
        }
    }
}

#[test]
fn asset_table_insert_fuzz_fails_closed() {
    let mut rng = Lcg(0x2u64);
    let mut table = AssetTable::new();
    for _ in 0..240 {
        let len = rng.below(24) as usize;
        let id: String = (0..len)
            .map(|_| {
                let byte = (rng.below(110) as u8).saturating_add(20);
                byte as char
            })
            .collect();
        let width = rng.below(8) as u32;
        let height = rng.below(8) as u32;
        let bytes = vec![0u8; rng.below(40) as usize];
        let hash = rng.next();
        // Every combination must either insert (valid shape, hash, dims,
        // bytes) or reject with a specific table error — never a panic and
        // never a hostile id stored.
        let outcome = table.insert_with_hash(&id, hash, width, height, bytes);
        match outcome {
            Ok(()) => {
                assert!(table.contains(&id));
                assert!(table.asset(&id).is_ok());
            }
            Err(RenderError::InvalidAssetId { .. })
            | Err(RenderError::AssetHashMismatch { .. })
            | Err(RenderError::AssetBytesMismatch { .. })
            | Err(RenderError::AssetDimsInvalid { .. })
            | Err(RenderError::AssetTooLarge { .. })
            | Err(RenderError::AssetTableBytesExceeded { .. }) => {}
            other => panic!("unexpected insert outcome: {other:?}"),
        }
        if let Err(err) = table.asset(&id) {
            assert!(matches!(
                err,
                RenderError::InvalidAssetId { .. } | RenderError::MissingAsset { .. }
            ));
        }
    }
}
