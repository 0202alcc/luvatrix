//! RUST-10 stage A: the shell core acceptance — surface geometry mapping,
//! the initial composed frame contract (the emitted scene document
//! node-for-node), the RUST-06 engine goldens replayed through the
//! shell's physical→logical mapping, and headless present parity between
//! the shell's frames and the raw scene document.

use std::fs;
use std::path::PathBuf;

use luvatrix_ios_shell::{
    replay::{assistant_golden_sequence, ReplayPhase},
    PayloadPolicy, SceneAppBundle, SceneShell, SurfaceGeometry,
};
use luvatrix_runtime::{AppliedAction, HeadlessRenderer, InteractionEvent};
use luvatrix_scene::{Navigation, SceneDocument, SceneNode, VariableValue};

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

fn fixture_shell() -> SceneShell {
    let bundle = SceneAppBundle::load(
        &fixture_bundle_dir(),
        PayloadPolicy::Strict,
        &[dejavu_font_dir()],
    )
    .expect("fixture bundle must load");
    SceneShell::from_bundle(bundle).expect("fixture shell must build")
}

fn assistant_shell() -> SceneShell {
    let bundle = SceneAppBundle::load(
        &generated_bundle_dir(),
        PayloadPolicy::Substitute,
        &[dejavu_font_dir()],
    )
    .expect("the emitted assistant bundle must load (smoke policy)");
    SceneShell::from_bundle(bundle).expect("assistant shell must build")
}

#[test]
fn geometry_maps_physical_to_logical_across_scales() {
    // 2x Retina-class surface: a tap at physical (688, 1536) is the
    // composer chip's logical (344, 768).
    let geo = SurfaceGeometry::new(780, 1688, 390.0, 844.0);
    assert_eq!(geo.to_logical(688.0, 1536.0), (344.0, 768.0));

    // 3x surface: the same logical point at physical (1032, 2304).
    let geo = SurfaceGeometry::new(1170, 2532, 390.0, 844.0);
    assert_eq!(geo.to_logical(1032.0, 2304.0), (344.0, 768.0));

    // 1x window identity.
    let geo = SurfaceGeometry::new(390, 844, 390.0, 844.0);
    assert_eq!(geo.to_logical(344.0, 768.0), (344.0, 768.0));

    // Zero-size surfaces clamp instead of dividing by zero.
    let geo = SurfaceGeometry::new(0, 0, 390.0, 844.0);
    assert!(geo.physical.0 >= 1 && geo.physical.1 >= 1);
}

#[test]
fn fixture_shell_composes_the_emitted_scene_document_node_for_node() {
    let shell = fixture_shell();
    let scene_text = fs::read_to_string(fixture_bundle_dir().join("scene.json")).expect("read");
    let document = SceneDocument::from_json_str(&scene_text).expect("fixture scene parses");
    let composed = shell.initial_frame();
    assert_eq!(composed.nodes, document.frame.nodes);
    assert_eq!(composed.logical_width, document.frame.logical_width);
    assert_eq!(composed.logical_height, document.frame.logical_height);
    assert_eq!(composed.revision, document.frame.revision);
}

#[test]
fn assistant_shell_initial_frame_equals_the_emitted_scene_document() {
    // The RUST-09 fold-back contract through the shell path: the
    // interpreter's initial composition is the emitted screen.
    let shell = assistant_shell();
    let scene_text = fs::read_to_string(generated_bundle_dir().join("scene.json")).expect("read");
    let document = SceneDocument::from_json_str(&scene_text).expect("emitted scene parses");
    let composed = shell.initial_frame();
    assert_eq!(composed.nodes, document.frame.nodes);
}

#[test]
fn fixture_click_flips_the_variant_through_the_mapping_and_recomposes() {
    let mut shell = fixture_shell();
    let geo = SurfaceGeometry::new(780, 1688, 390.0, 844.0);

    assert!(
        shell.dispatch(geo.pointer_down(96.0, 360.0)).is_none(),
        "the press itself executes nothing"
    );
    let action = shell
        .dispatch(geo.pointer_up(96.0, 360.0))
        .expect("the chip's on_click must execute");
    assert_eq!(
        action.executed,
        vec![AppliedAction::Node {
            navigation: Navigation::ChangeTo,
            destination_id: Some("fixture:chip-active".to_string()),
            transition: None,
        }]
    );
    assert_eq!(
        action.frame.revision, 2,
        "one revision bump per applied action"
    );

    // The recomposed frame paints the active fill, never the default.
    let fills: Vec<luvatrix_scene::Rgba> = action
        .frame
        .nodes
        .iter()
        .filter_map(|node| match node {
            SceneNode::RoundedRect { color_rgba, .. } => Some(*color_rgba),
            _ => None,
        })
        .collect();
    assert_eq!(fills, vec![luvatrix_scene::Rgba(255, 170, 40, 255)]);
}

#[test]
fn fixture_timeout_fires_the_timer_entry() {
    let mut shell = fixture_shell();
    let action = shell
        .timeout()
        .expect("the visible timer hit node's after_timeout entry must fire");
    assert_eq!(
        action.executed,
        vec![AppliedAction::SetVariable {
            variable_id: "fixture:tick".to_string(),
        }]
    );
}

#[test]
fn scene_without_interaction_tables_is_a_static_presenter() {
    // A scene-only bundle: dispatch is a no-op, the initial frame is the
    // document's own frame.
    let dir =
        std::env::temp_dir().join(format!("luvatrix-ios-shell-static-{}", std::process::id()));
    fs::create_dir_all(&dir).expect("mkdir");
    fs::copy(
        fixture_bundle_dir().join("scene.json"),
        dir.join("scene.json"),
    )
    .expect("copy scene");
    fs::copy(
        fixture_bundle_dir().join("scene-assets.json"),
        dir.join("scene-assets.json"),
    )
    .expect("copy manifest");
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

    let bundle = SceneAppBundle::load(&dir, PayloadPolicy::Strict, &[dejavu_font_dir()])
        .expect("scene-only bundle loads");
    let mut shell = SceneShell::from_bundle(bundle).expect("shell builds");

    assert!(
        shell
            .dispatch(InteractionEvent::PointerDown { x: 96.0, y: 360.0 })
            .is_none()
            && shell
                .dispatch(InteractionEvent::PointerUp { x: 96.0, y: 360.0 })
                .is_none(),
        "no interaction tables means dispatch never churns"
    );
    let scene_text = fs::read_to_string(fixture_bundle_dir().join("scene.json")).expect("read");
    let document = SceneDocument::from_json_str(&scene_text).expect("scene parses");
    assert_eq!(shell.initial_frame().nodes, document.frame.nodes);
}

#[test]
fn assistant_goldens_replay_through_the_shell_mapping() {
    // The RUST-06 engine goldens (the emitted_prototype transcription),
    // driven through a 3x surface so every tap runs the physical→logical
    // mapping the real iOS shell uses.
    let mut shell = assistant_shell();
    let geo = SurfaceGeometry::new(1170, 2532, 390.0, 844.0);
    let steps = assistant_golden_sequence();
    assert_eq!(
        steps.len(),
        19,
        "the engine golden sequence length is pinned"
    );

    let mut executed_total = 0usize;
    for (index, step) in steps.iter().enumerate() {
        let event = match &step.phase {
            ReplayPhase::Down => geo.pointer_down(step.x * 3.0, step.y * 3.0),
            ReplayPhase::Up => geo.pointer_up(step.x * 3.0, step.y * 3.0),
            ReplayPhase::Move => geo.pointer_move(step.x * 3.0, step.y * 3.0),
            ReplayPhase::Key(key) => InteractionEvent::KeyDown { key: key.clone() },
        };
        let outcome = shell.dispatch(event);
        if step.expected.is_empty() {
            assert!(
                outcome.is_none(),
                "step {index} expects a no-op turn, got {outcome:?}"
            );
        } else {
            let action = outcome.expect("step {index} must execute");
            assert_eq!(
                action.executed, step.expected,
                "step {index} matches the engine golden"
            );
            executed_total += action.executed.len();
        }
    }
    assert_eq!(
        executed_total, 9,
        "nine applied actions across the sequence"
    );
    let final_frame = shell.initial_frame();
    assert_eq!(
        final_frame.revision, 10,
        "1 + 9 applied actions = revision 10"
    );
}

#[test]
fn shell_frames_present_identically_to_the_raw_scene_document() {
    // Headless present parity on lavapipe/Metal: presenting the shell's
    // initial frame equals presenting the emitted scene document directly
    // (with the same opaque-key asset remap the parity gate applies — the
    // renderer's AssetTable only accepts synthetic keys). The shell
    // alters no geometry.
    let shell = assistant_shell();
    let scene_text = fs::read_to_string(generated_bundle_dir().join("scene.json")).expect("read");
    let mut document = SceneDocument::from_json_str(&scene_text).expect("scene parses");
    for node in document.frame.nodes.iter_mut() {
        if let SceneNode::Image { image_id, .. } = node {
            *image_id = luvatrix_ios_shell::synthetic_asset_key(image_id);
        }
    }

    let mut renderer =
        HeadlessRenderer::new(390, 844).expect("headless renderer on the local adapter");
    renderer.set_font_library(shell.font_library());
    renderer.set_asset_table(shell_asset_table());
    renderer
        .present(&shell.present_document(&shell.initial_frame()))
        .expect("shell frame presents");
    let shell_checksum = renderer.checksum().expect("checksum");

    let mut renderer =
        HeadlessRenderer::new(390, 844).expect("headless renderer on the local adapter");
    renderer.set_font_library(luvatrix_runtime::text::FontLibrary::from_dirs(&[
        dejavu_font_dir(),
    ]));
    renderer.set_asset_table(shell_asset_table());
    renderer.present(&document).expect("raw document presents");
    let direct_checksum = renderer.checksum().expect("checksum");

    assert_eq!(
        shell_checksum, direct_checksum,
        "the shell's composed initial frame is geometry-identical to the emitted document"
    );
}

fn shell_asset_table() -> luvatrix_runtime::AssetTable {
    let bundle = SceneAppBundle::load(
        &generated_bundle_dir(),
        PayloadPolicy::Substitute,
        &[dejavu_font_dir()],
    )
    .expect("reload bundle for the asset table");
    bundle.assets
}

#[test]
fn replay_driver_replays_the_engine_goldens_with_evidence() {
    // The option-G shell-only smoke contract: the driver replays the
    // engine-transcribed sequence through the shell's dispatch path and
    // reports numeric evidence (the same counts the simulator lane's
    // shell-only step asserts on-device).
    let mut shell = assistant_shell();
    let geometry = SurfaceGeometry::new(1170, 2532, 390.0, 844.0);
    let evidence = luvatrix_ios_shell::replay::drive_replay(
        &mut shell,
        &geometry,
        &luvatrix_ios_shell::replay::assistant_golden_sequence(),
        3.0,
    )
    .expect("the assistant golden sequence must replay without divergence");
    assert_eq!(evidence.executed, 9);
    assert_eq!(evidence.revisions, 10);
    assert_eq!(shell.substitutions().len(), 2);
}

#[test]
fn replay_driver_drives_a_custom_sequence_through_the_mapping() {
    let mut shell = fixture_shell();
    let geometry = SurfaceGeometry::new(780, 1688, 390.0, 844.0);
    let steps = vec![luvatrix_ios_shell::ReplayStep {
        phase: luvatrix_ios_shell::replay::ReplayPhase::Down,
        x: 48.0,
        y: 180.0,
        expected: Vec::new(),
    }];
    let first = luvatrix_ios_shell::replay::drive_replay(&mut shell, &geometry, &steps, 2.0)
        .expect("the press step is a legal no-op turn");
    assert_eq!(first.executed, 0);

    let flip = vec![
        luvatrix_ios_shell::ReplayStep {
            phase: luvatrix_ios_shell::replay::ReplayPhase::Down,
            x: 48.0,
            y: 180.0,
            expected: Vec::new(),
        },
        luvatrix_ios_shell::ReplayStep {
            phase: luvatrix_ios_shell::replay::ReplayPhase::Up,
            x: 48.0,
            y: 180.0,
            expected: vec![AppliedAction::Node {
                navigation: Navigation::ChangeTo,
                destination_id: Some("fixture:chip-active".to_string()),
                transition: None,
            }],
        },
    ];
    let evidence = luvatrix_ios_shell::replay::drive_replay(&mut shell, &geometry, &flip, 2.0)
        .expect("the chip click must replay through the driver");
    assert_eq!(evidence.executed, 1);
    assert_eq!(evidence.revisions, 2);
}

#[test]
fn replay_driver_maps_through_non_uniform_surfaces() {
    // The real iPhone 16 Pro simulator screen (1206x2334 physical, a
    // 402x778 logical screen) against the 390x844 scene frame: the
    // aspect ratios differ, exactly like the on-device lane (proven on
    // CI run 48694083866, where the scalar-scale driver diverged at
    // step 0). The driver must map each axis through the geometry so
    // golden taps land where the rendered content sits.
    let mut shell = assistant_shell();
    let geometry = SurfaceGeometry::new(1206, 2334, 390.0, 844.0);
    let evidence = luvatrix_ios_shell::replay::drive_replay(
        &mut shell,
        &geometry,
        &luvatrix_ios_shell::replay::assistant_golden_sequence(),
        1206.0 / 390.0,
    )
    .expect("the goldens must replay through the mismatched-aspect surface");
    assert_eq!(evidence.executed, 9);
    assert_eq!(evidence.revisions, 10);
}

#[test]
fn replay_driver_reports_divergence_with_the_step_and_both_sides() {
    // A golden that demands the wrong outcome fails loudly with the
    // step index, the executed actions, and the expectation — the smoke
    // lanes never pass a diverging replay.
    let mut shell = fixture_shell();
    let geometry = SurfaceGeometry::new(390, 844, 390.0, 844.0);
    let lying = vec![
        luvatrix_ios_shell::ReplayStep {
            phase: luvatrix_ios_shell::replay::ReplayPhase::Down,
            x: 96.0,
            y: 180.0,
            expected: Vec::new(),
        },
        luvatrix_ios_shell::ReplayStep {
            phase: luvatrix_ios_shell::replay::ReplayPhase::Up,
            x: 96.0,
            y: 180.0,
            expected: vec![AppliedAction::Node {
                navigation: Navigation::ChangeTo,
                destination_id: Some("fixture:chip-wrong-variant".to_string()),
                transition: None,
            }],
        },
    ];
    let divergence = luvatrix_ios_shell::replay::drive_replay(&mut shell, &geometry, &lying, 1.0)
        .expect_err("the golden demands a different variant than the engine executes");
    assert_eq!(divergence.index, 1, "the divergence names the lying step");
    assert_eq!(
        divergence.executed,
        vec![AppliedAction::Node {
            navigation: Navigation::ChangeTo,
            destination_id: Some("fixture:chip-active".to_string()),
            transition: None,
        }]
    );
    assert_eq!(divergence.expected.len(), 1);

    // And a golden demanding execution from a no-op step diverges too.
    let mut shell = fixture_shell();
    let noop_demanding = vec![luvatrix_ios_shell::ReplayStep {
        phase: luvatrix_ios_shell::replay::ReplayPhase::Up,
        x: 10.0,
        y: 700.0,
        expected: vec![AppliedAction::Node {
            navigation: Navigation::Back,
            destination_id: None,
            transition: None,
        }],
    }];
    let divergence =
        luvatrix_ios_shell::replay::drive_replay(&mut shell, &geometry, &noop_demanding, 1.0)
            .expect_err("an empty tap that the golden claims executed must diverge");
    assert_eq!(divergence.index, 0);
    assert!(divergence.executed.is_empty());
    assert_eq!(divergence.expected.len(), 1);
}

#[test]
fn the_assistant_conditional_sets_the_transcribed_variables() {
    let mut shell = assistant_shell();
    let geo = SurfaceGeometry::new(1170, 2532, 390.0, 844.0);
    shell.dispatch(geo.pointer_down(120.0, 288.0));
    let action = shell
        .dispatch(geo.pointer_up(120.0, 288.0))
        .expect("the badge chip must execute");
    assert_eq!(
        action.executed,
        vec![
            AppliedAction::SetVariable {
                variable_id: "VariableID:demo/badge-on".to_string(),
            },
            AppliedAction::Conditional {
                conditional_id: "cond-badge".to_string(),
            },
        ]
    );
    assert!(
        shell.variable("VariableID:demo/badge-on") == Some(&VariableValue::Bool(true))
            && shell.variable("VariableID:demo/badge-log")
                == Some(&VariableValue::String("seen".to_string())),
        "the conditional's then branch executed through the shell"
    );
}

#[test]
fn substitutions_report_from_the_shell() {
    let shell = assistant_shell();
    assert_eq!(shell.substitutions().len(), 2);
}
