//! RUST-10 stage A: the locally-gated wiring contracts — the
//! cargo-mobile2 template (`mobile.toml`) and the thin Xcode wrapper
//! (`ios/scene-shell/`) must stay consistent with the crate identity,
//! carry no secrets, and never vendor font bytes (the FFL boundary).
//! The legacy embedded-Python app under `ios/` is untouched by this row;
//! these assertions police only the additive wrapper.

use std::fs;
use std::path::PathBuf;

/// The staticlib link name is the crate name with dashes as underscores.
const STATICLIB_NAME: &str = "luvatrix_ios_shell";

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

fn shell_crate_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn wrapper_dir() -> PathBuf {
    repo_root().join("ios/scene-shell")
}

fn read_or_panic(path: &PathBuf) -> String {
    fs::read_to_string(path)
        .unwrap_or_else(|err| panic!("missing RUST-10 wiring file {}: {err}", path.display()))
}

#[test]
fn mobile_toml_declares_the_shell_identity() {
    let template = read_or_panic(&shell_crate_dir().join("mobile.toml"));
    assert!(
        template.contains("name = \"luvatrix-scene-shell\""),
        "the cargo-mobile2 template names the shell app"
    );
    assert!(
        template.contains("com.luvatrix.scene-shell"),
        "the cargo-mobile2 template carries the wrapper's bundle id"
    );
    assert!(
        template.contains("[ios]"),
        "the cargo-mobile2 template pins the ios section"
    );
}

#[test]
fn xcodegen_wrapper_declares_the_app_target_and_staticlib_link() {
    let spec = read_or_panic(&wrapper_dir().join("project.yml"));
    assert!(
        spec.contains("LuvatrixSceneShell"),
        "the wrapper's app target is named"
    );
    assert!(
        spec.contains("com.luvatrix.scene-shell"),
        "the wrapper's PRODUCT_BUNDLE_IDENTIFIER matches the template identity"
    );
    assert!(
        spec.contains(&format!("-l{STATICLIB_NAME}")),
        "the wrapper links the Rust staticlib by name"
    );
    for framework in ["Metal", "UIKit", "QuartzCore", "CoreGraphics"] {
        assert!(
            spec.contains(framework),
            "the wrapper links {framework} (the wgpu/Metal + winit UIKit surface)"
        );
    }
}

#[test]
fn swift_glue_calls_the_exported_rust_entry() {
    let glue = read_or_panic(&wrapper_dir().join("App/main.swift"));
    assert!(
        glue.contains("luvatrix_scene_shell_main"),
        "main.swift calls the Rust shell entry"
    );
}

#[test]
fn no_secrets_in_the_row_tree() {
    let denylist = [
        "AKIA",
        "ghp_",
        "gho_",
        "xoxb",
        "xoxp",
        "api_key",
        "secret_key",
    ];
    for file in [
        wrapper_dir().join("project.yml"),
        wrapper_dir().join("App/main.swift"),
        shell_crate_dir().join("mobile.toml"),
    ] {
        let text = read_or_panic(&file);
        for needle in denylist {
            assert!(
                !text.contains(needle),
                "{} contains secret-shaped content ({needle})",
                file.display()
            );
        }
    }
}

#[test]
fn no_font_bytes_anywhere_in_the_row_tree() {
    // FFL boundary: fonts are app-embedded, never repo-vendored.
    let font_extensions = ["ttf", "otf", "ttc", "woff", "woff2"];
    for root in [shell_crate_dir(), wrapper_dir()] {
        let mut stack = vec![root];
        while let Some(dir) = stack.pop() {
            let entries =
                fs::read_dir(&dir).unwrap_or_else(|err| panic!("walk {}: {err}", dir.display()));
            for entry in entries {
                let path = entry.expect("walk entry").path();
                if path.is_dir() {
                    stack.push(path);
                } else if let Some(ext) = path.extension().and_then(|e| e.to_str()) {
                    assert!(
                        !font_extensions.contains(&ext.to_ascii_lowercase().as_str()),
                        "font bytes must never be repo-vendored: {}",
                        path.display()
                    );
                }
            }
        }
    }
}
