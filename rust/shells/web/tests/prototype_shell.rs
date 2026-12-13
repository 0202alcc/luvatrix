//! The prototype interaction shell exposed to the browser (Alec's Dec 12
//! functionality workstream): a GPU-free wasm-bindgen surface over the
//! RUST-06 interpreter — load the emitted `prototype.json`, dispatch
//! pointer/key events, and hand the caller the recomposed frame to
//! re-present. The shell never renders (the iOS shell's contract);
//! `SceneRuntime::present_scene` stays the render path, so the browser
//! page composes shell dispatch -> present.
//!
//! The goldens asserted here are the same ones
//! `rust/luvatrix-runtime/tests/emitted_prototype.rs` pins against the
//! raw interpreter, driven with the same semantics: clicks are
//! down+up pairs, the hover revert is a state change (no entry fires on
//! leave), and navigation actions land on the release.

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
    assert_eq!(info.frame_id(), "6492:42089", "the prototype's start frame");
    assert_eq!(info.revision(), 1, "the composed initial revision");
    assert_eq!(info.overlays(), 0, "no overlays at start");
    assert_eq!(
        shell.variants_json(),
        "{}",
        "no variant overrides at start (the engine's initial state)"
    );
    let frame_json = shell.frame_json().expect("composed frame json");
    assert!(
        frame_json.contains("\"nodes\""),
        "the composed frame serializes as a scene document"
    );
}

#[test]
fn hover_flip_click_persist_and_leave_revert_replay_the_engine_goldens() {
    let mut shell = shell();

    // The composer node 6492:42122 (hit 326,750 36x36): hover flips the
    // transient variant, leaving reverts it (a state change — no entry
    // fires), and the click persists the flip — the same transcription
    // emitted_prototype.rs replays.
    let (hit_x, hit_y) = (344.0, 768.0);

    let hover = shell
        .dispatch_pointer("move".to_string(), hit_x, hit_y)
        .expect("hover dispatch");
    assert!(
        hover.executed() > 0,
        "the hover fires the transient variant change"
    );
    assert_eq!(
        shell.variants_json(),
        r#"{"6492:42122":"6492:5011"}"#,
        "the hover override is live"
    );

    let leave = shell
        .dispatch_pointer("move".to_string(), 10.0, 10.0)
        .expect("leave dispatch");
    assert_eq!(
        leave.executed(),
        0,
        "leaving fires no entry (the native golden's semantics)"
    );
    assert_eq!(
        shell.variants_json(),
        "{}",
        "hover flips are transient — the override reverts with the leave"
    );

    shell
        .dispatch_pointer("down".to_string(), hit_x, hit_y)
        .expect("press dispatch");
    let release = shell
        .dispatch_pointer("up".to_string(), hit_x, hit_y)
        .expect("release dispatch");
    assert!(
        release.executed() > 0,
        "the click persists the variant change"
    );
    assert_eq!(
        shell.variants_json(),
        r#"{"6492:42122":"6492:5012"}"#,
        "the persistent flip is live"
    );
}

#[test]
fn navigation_back_and_overlay_replay_the_goldens() {
    let mut shell = shell();

    // 6492:42100 (the header hit node 0,0 390x56) navigates to the detail
    // frame 6492:42099 with the verbatim SMART_ANIMATE transition — the
    // action lands on the release of the down+up click pair.
    shell
        .dispatch_pointer("down".to_string(), 195.0, 28.0)
        .expect("nav press");
    let nav = shell
        .dispatch_pointer("up".to_string(), 195.0, 28.0)
        .expect("nav release");
    assert!(nav.executed() > 0, "the navigation fires");
    assert_eq!(nav.frame_id(), "6492:42099", "the detail frame is current");

    // The detail frame's back node 6492:42021 (canvas hit 414,56; the
    // frame sits at x=390, so the frame-local hit is 24..104) — the
    // interpreter hit-tests in current-frame-local coordinates, the same
    // drive the native golden uses.
    shell
        .dispatch_pointer("down".to_string(), 64.0, 72.0)
        .expect("back press");
    let back = shell
        .dispatch_pointer("up".to_string(), 64.0, 72.0)
        .expect("back release");
    assert!(back.executed() > 0, "back fires");
    assert_eq!(
        back.frame_id(),
        "6492:42089",
        "back returned to the start frame"
    );

    // 6492:42131 (the help badge, hit 24,130 8x8) opens the overlay frame
    // 6492:42098; its close node 6492:42022 (hit 62,340) closes it.
    shell
        .dispatch_pointer("down".to_string(), 28.0, 134.0)
        .expect("overlay press");
    let open = shell
        .dispatch_pointer("up".to_string(), 28.0, 134.0)
        .expect("overlay release");
    assert!(open.executed() > 0, "the overlay opens");
    assert_eq!(open.overlays(), 1, "one overlay is open");

    shell
        .dispatch_pointer("down".to_string(), 98.0, 356.0)
        .expect("overlay close press");
    let close = shell
        .dispatch_pointer("up".to_string(), 98.0, 356.0)
        .expect("overlay close release");
    assert!(close.executed() > 0, "the overlay closes");
    assert_eq!(close.overlays(), 0, "no overlays remain");
}

#[test]
fn key_down_dispatch_fires_the_key_golden() {
    let mut shell = shell();
    // Hover the button first (the interpreter's hover state), then the
    // committed key golden: space flips the variant persistently.
    shell
        .dispatch_pointer("move".to_string(), 344.0, 768.0)
        .expect("focus hover");
    let key = shell
        .dispatch_key("space".to_string())
        .expect("key dispatch");
    assert!(key.executed() > 0, "the space key fires the variant change");
}
