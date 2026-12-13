//! The prototype interaction shell exposed to the browser (Alec's Dec 12
//! functionality workstream): a GPU-free wasm-bindgen surface over the
//! RUST-06 interpreter — load the emitted `prototype.json`, dispatch
//! pointer/key events, and hand the caller the recomposed frame to
//! re-present. The shell never renders (the iOS shell's contract);
//! `SceneRuntime::present_scene` stays the render path, so the browser
//! page composes shell dispatch -> present.
//!
//! Red stage: `PrototypeShell` does not exist yet, so this test fails to
//! compile against the missing surface — the honest red for a missing
//! wiring surface (the ios shell's precedent). The goldens asserted here
//! are the same ones `rust/luvatrix-runtime/tests/emitted_prototype.rs`
//! pins against the raw interpreter: hover transient flip + leave revert,
//! click persistent flip, navigation to the detail frame, back, overlay
//! open/close, and the space-key variant flip — one revision bump per
//! applied action.

use std::path::Path;

const PROTOTYPE_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../examples/assistant_native/generated/prototype.json"
);

fn committed_prototype_json() -> String {
    let path = Path::new(PROTOTYPE_PATH);
    std::fs::read_to_string(path)
        .unwrap_or_else(|err| panic!("committed prototype bundle missing ({path:?}): {err}"))
}

fn shell() -> luvatrix_web::PrototypeShell {
    luvatrix_web::PrototypeShell::new(committed_prototype_json())
        .expect("the committed prototype loads and validates")
}

#[test]
fn initial_composed_frame_matches_the_prototype_start_frame() {
    let shell = shell();
    let info = shell.frame_info();
    assert_eq!(info.frame_id, "6492:42089", "the prototype's start frame");
    assert_eq!(info.revision, 1, "the composed initial revision");
    assert_eq!(info.overlays, 0, "no overlays at start");
    let frame_json = shell.frame_json();
    assert!(
        frame_json.contains("\"nodes\""),
        "the composed frame serializes as a scene document"
    );
}

#[test]
fn hover_flip_click_persist_and_leave_revert_replay_the_engine_goldens() {
    let mut shell = shell();

    // The button node 6492:42122 (hit 326,750 36x36): hover flips the
    // transient variant, click persists it, leaving reverts the hover —
    // the same transcription emitted_prototype.rs replays.
    let (hit_x, hit_y) = (326.0 + 18.0, 750.0 + 18.0);

    let hover = shell.dispatch_pointer("move", hit_x, hit_y);
    assert!(hover.executed > 0, "the hover fires the transient variant change");
    assert!(hover.revision > 1, "one revision bump per applied action");

    let press = shell.dispatch_pointer("down", hit_x, hit_y);
    let release = shell.dispatch_pointer("up", hit_x, hit_y);
    assert!(
        press.executed + release.executed > 0,
        "the click persists the variant change"
    );

    let leave = shell.dispatch_pointer("move", 10.0, 10.0);
    assert!(leave.executed > 0, "leaving the node reverts the hover");
}

#[test]
fn navigation_back_and_overlay_replay_the_goldens() {
    let mut shell = shell();

    // 6492:42100 (the header hit node 0,0 390x56) navigates to the detail
    // frame 6492:42099 with the verbatim SMART_ANIMATE transition.
    let nav = shell.dispatch_pointer("up", 195.0, 28.0);
    assert!(nav.executed > 0, "the navigation fires");
    assert_eq!(nav.frame_id, "6492:42099", "the detail frame is current");

    // The detail frame's back node 6492:42021 (hit 414,56) returns home.
    let back = shell.dispatch_pointer("up", 454.0, 72.0);
    assert!(back.executed > 0, "back fires");
    assert_eq!(back.frame_id, "6492:42089", "back returned to the start frame");

    // 6492:42131 (the help badge, hit 24,130 8x8) opens the overlay frame
    // 6492:42098; its close node 6492:42022 (hit 62,340) closes it.
    let open = shell.dispatch_pointer("up", 28.0, 134.0);
    assert!(open.executed > 0, "the overlay opens");
    assert_eq!(open.overlays, 1, "one overlay is open");

    let close = shell.dispatch_pointer("up", 98.0, 356.0);
    assert!(close.executed > 0, "the overlay closes");
    assert_eq!(close.overlays, 0, "no overlays remain");
}

#[test]
fn key_down_dispatch_fires_the_key_golden() {
    let mut shell = shell();
    // Hover the button first (the interpreter's hover state), then the
    // committed key golden: space flips the variant persistently.
    shell.dispatch_pointer("move", 326.0 + 18.0, 750.0 + 18.0);
    let key = shell.dispatch_key("space".to_string());
    assert!(key.executed > 0, "the space key fires the variant change");
}
