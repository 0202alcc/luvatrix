//! RUST-10 stage A: scene-app bundle loading acceptance — fail-closed
//! contracts, traversal rejection, strict vs substitute payload policy,
//! and end-to-end loads of the committed fixture bundle and the emitted
//! `examples/assistant_native/generated` tree.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

use luvatrix_ios_shell::{PayloadPolicy, SceneAppBundle, ShellError};

fn workspace_path(relative: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(relative)
}

fn fixture_bundle_dir() -> PathBuf {
    workspace_path("tests/fixtures/scene-bundle")
}

fn generated_bundle_dir() -> PathBuf {
    workspace_path("../../../examples/assistant_native/generated")
}

fn dejavu_font_dir() -> PathBuf {
    PathBuf::from("/usr/share/fonts/truetype/dejavu")
}

/// A throwaway dir per test (no `tempfile` dependency in this row).
fn tempdir(label: &str) -> PathBuf {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let n = NEXT.fetch_add(1, Ordering::SeqCst);
    let dir = std::env::temp_dir().join(format!(
        "luvatrix-ios-shell-{label}-{}-{n}",
        std::process::id()
    ));
    fs::create_dir_all(&dir).expect("tempdir creation");
    dir
}

fn copy_file(src: &Path, dst: &Path, name: &str) {
    fs::copy(src.join(name), dst.join(name))
        .unwrap_or_else(|err| panic!("copy {name} into the test bundle: {err}"));
}

fn fixture_files() -> [&'static str; 3] {
    ["scene.json", "prototype.json", "scene-assets.json"]
}

fn load(dir: &Path, policy: PayloadPolicy) -> Result<SceneAppBundle, ShellError> {
    SceneAppBundle::load(dir, policy, &[dejavu_font_dir()])
}

#[test]
fn fixture_bundle_loads_with_payload_table_and_font_dirs() {
    let bundle = load(&fixture_bundle_dir(), PayloadPolicy::Strict)
        .expect("fixture bundle must load strict");
    assert_eq!(bundle.document.frame.nodes.len(), 6);
    assert!(
        bundle.prototype.is_some(),
        "the fixture carries an interaction prototype"
    );
    assert!(bundle.substitutions.is_empty(), "no substitutions expected");

    let key = luvatrix_ios_shell::synthetic_asset_key("assets/demo/badge.png");
    let asset = bundle
        .assets
        .asset(&key)
        .expect("the manifest asset must be in the table under its synthetic key");
    assert_eq!((asset.width(), asset.height()), (4, 4));
    assert_eq!(
        asset.rgba().len(),
        4 * 4 * 4,
        "payload bytes round-trip at load"
    );
    assert_eq!(
        asset.hash(),
        luvatrix_runtime::fnv1a64(asset.rgba()),
        "hashes compute at load from the payload bytes"
    );

    assert!(
        bundle.font_dirs.contains(&dejavu_font_dir()),
        "explicit font dirs ride into the bundle's font sources"
    );
}

#[test]
fn missing_scene_json_is_a_fail_closed_error() {
    let dir = tempdir("missing-scene");
    let err = load(&dir, PayloadPolicy::Strict).expect_err("empty dir must fail");
    match &err {
        ShellError::MissingFile(path) => {
            assert!(
                path.to_string_lossy().ends_with("scene.json"),
                "the error names scene.json, got {path:?}"
            );
        }
        other => panic!("expected MissingFile, got {other:?}"),
    }
}

#[test]
fn malformed_scene_json_reports_the_file() {
    let dir = tempdir("bad-scene");
    fs::write(dir.join("scene.json"), b"{ not json").expect("write");
    let err = load(&dir, PayloadPolicy::Strict).expect_err("garbage scene must fail");
    match &err {
        ShellError::Parse { file, .. } => assert_eq!(file, "scene.json"),
        other => panic!("expected Parse, got {other:?}"),
    }
}

#[test]
fn malformed_prototype_json_reports_the_file() {
    let dir = tempdir("bad-prototype");
    fs::write(dir.join("scene.json"), b"{ not json").expect("write");
    fs::write(dir.join("prototype.json"), b"{ also not json").expect("write");
    // scene.json is malformed first; fix it so the prototype error surfaces
    let scene_text = fs::read_to_string(fixture_bundle_dir().join("scene.json")).expect("read");
    fs::write(dir.join("scene.json"), scene_text).expect("write");
    let err = load(&dir, PayloadPolicy::Strict).expect_err("garbage prototype must fail");
    match &err {
        ShellError::Parse { file, .. } => assert_eq!(file, "prototype.json"),
        other => panic!("expected Parse naming prototype.json, got {other:?}"),
    }
}

#[test]
fn prototype_is_optional() {
    let dir = tempdir("no-prototype");
    copy_file(&fixture_bundle_dir(), &dir, "scene.json");
    copy_file(&fixture_bundle_dir(), &dir, "scene-assets.json");
    fs::create_dir_all(dir.join("payloads")).expect("mkdir payloads");
    fs::copy(
        fixture_bundle_dir().join("payloads/2625d2f62fc714eb.rgba"),
        dir.join("payloads/2625d2f62fc714eb.rgba"),
    )
    .expect("copy payload");
    fs::copy(
        fixture_bundle_dir().join("payloads/2625d2f62fc714eb.json"),
        dir.join("payloads/2625d2f62fc714eb.json"),
    )
    .expect("copy sidecar");

    let bundle =
        load(&dir, PayloadPolicy::Strict).expect("scene-only bundle must load without prototype");
    assert!(bundle.prototype.is_none());
}

#[test]
fn path_traversal_asset_ids_are_rejected() {
    for bad in ["../escape.png", "/etc/passwd", "assets/../../escape.png"] {
        let dir = tempdir("traversal");
        copy_file(&fixture_bundle_dir(), &dir, "scene.json");
        let manifest = format!(
            "{{\"version\":0,\"assets\":[{{\"asset_id\":\"{bad}\",\"node_ids\":[\"x\"],\"source\":\"baked\"}}]}}"
        );
        fs::write(dir.join("scene-assets.json"), manifest).expect("write manifest");
        let err = load(&dir, PayloadPolicy::Strict).expect_err("traversal id must fail");
        assert!(
            err.to_string().contains(bad),
            "the error names the rejected id {bad}: {err}"
        );
    }
}

#[test]
fn strict_policy_rejects_missing_payloads_with_the_asset_id() {
    let dir = tempdir("strict-missing");
    for name in fixture_files() {
        copy_file(&fixture_bundle_dir(), &dir, name);
    }
    let err = load(&dir, PayloadPolicy::Strict).expect_err("missing payload must fail strict");
    match &err {
        ShellError::MissingPayload { asset_id } => {
            assert_eq!(asset_id, "assets/demo/badge.png")
        }
        other => panic!("expected MissingPayload, got {other:?}"),
    }
}

#[test]
fn substitute_policy_records_loud_substitutions_at_node_dims() {
    let dir = tempdir("substitute");
    for name in fixture_files() {
        copy_file(&fixture_bundle_dir(), &dir, name);
    }
    let bundle = load(&dir, PayloadPolicy::Substitute)
        .expect("substitute policy must load the payload-less bundle");
    assert_eq!(
        bundle.substitutions,
        vec![luvatrix_ios_shell::AssetSubstitution {
            asset_id: "assets/demo/badge.png".to_string(),
            width: 64,
            height: 64,
        }],
        "substitutions ride at the referencing node's dimensions"
    );
    assert!(
        bundle
            .assets
            .contains(&luvatrix_ios_shell::synthetic_asset_key(
                "assets/demo/badge.png"
            )),
        "the substituted payload still enters the asset table"
    );
}

#[test]
fn payload_byte_length_mismatch_is_rejected() {
    let dir = tempdir("short-payload");
    for name in fixture_files() {
        copy_file(&fixture_bundle_dir(), &dir, name);
    }
    fs::create_dir_all(dir.join("payloads")).expect("mkdir");
    fs::write(dir.join("payloads/2625d2f62fc714eb.rgba"), [0u8; 63]).expect("write payload");
    fs::write(
        dir.join("payloads/2625d2f62fc714eb.json"),
        r#"{"width":4,"height":4}"#,
    )
    .expect("write sidecar");
    let err = load(&dir, PayloadPolicy::Strict).expect_err("short payload must fail");
    match &err {
        ShellError::Payload { asset_id, .. } => assert_eq!(asset_id, "assets/demo/badge.png"),
        other => panic!("expected Payload, got {other:?}"),
    }
}

#[test]
fn payload_sidecar_dimension_mismatch_is_rejected() {
    let dir = tempdir("lying-sidecar");
    for name in fixture_files() {
        copy_file(&fixture_bundle_dir(), &dir, name);
    }
    fs::create_dir_all(dir.join("payloads")).expect("mkdir");
    fs::copy(
        fixture_bundle_dir().join("payloads/2625d2f62fc714eb.rgba"),
        dir.join("payloads/2625d2f62fc714eb.rgba"),
    )
    .expect("copy payload");
    fs::write(
        dir.join("payloads/2625d2f62fc714eb.json"),
        r#"{"width":5,"height":4}"#,
    )
    .expect("write lying sidecar");
    let err = load(&dir, PayloadPolicy::Strict).expect_err("sidecar mismatch must fail");
    match &err {
        ShellError::Payload { asset_id, .. } => assert_eq!(asset_id, "assets/demo/badge.png"),
        other => panic!("expected Payload, got {other:?}"),
    }
}

#[test]
fn bundle_local_fonts_dir_joins_the_font_sources() {
    let dir = tempdir("fonts-dir");
    copy_file(&fixture_bundle_dir(), &dir, "scene.json");
    copy_file(&fixture_bundle_dir(), &dir, "scene-assets.json");
    fs::create_dir_all(dir.join("payloads")).expect("mkdir");
    fs::copy(
        fixture_bundle_dir().join("payloads/2625d2f62fc714eb.rgba"),
        dir.join("payloads/2625d2f62fc714eb.rgba"),
    )
    .expect("copy payload");
    fs::copy(
        fixture_bundle_dir().join("payloads/2625d2f62fc714eb.json"),
        dir.join("payloads/2625d2f62fc714eb.json"),
    )
    .expect("copy sidecar");
    fs::create_dir(dir.join("fonts")).expect("fonts dir");

    let bundle = load(&dir, PayloadPolicy::Strict).expect("bundle with a fonts dir must load");
    assert!(
        bundle.font_dirs.contains(&dir.join("fonts")),
        "the bundle-local fonts dir is a font source (FFL: app-embedded)"
    );
}

#[test]
fn the_emitted_assistant_bundle_loads_with_substitution_evidence() {
    let bundle = load(&generated_bundle_dir(), PayloadPolicy::Substitute)
        .expect("the emitted tree must bundle as a scene app");
    assert!(bundle.prototype.is_some());
    assert!(
        bundle.prototype.as_ref().unwrap().warnings.is_empty(),
        "the emitted prototype carries no tolerated drops"
    );
    let mut substituted: Vec<&str> = bundle
        .substitutions
        .iter()
        .map(|s| s.asset_id.as_str())
        .collect();
    substituted.sort();
    assert_eq!(
        substituted,
        vec![
            "assets/baked/unmanifested_logo-6492_42190.svg",
            "assets/icons/list-checks.svg",
        ],
        "both emitted image ids substitute at their node dims (payloads are never in-repo)"
    );
}
