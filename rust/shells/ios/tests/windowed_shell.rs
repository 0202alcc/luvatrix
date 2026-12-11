//! RUST-10 stage A: the windowed shell lane (winit surface) acceptance.
//!
//! winit allows one `EventLoop` per process, so every scenario runs
//! sequentially inside one test, each on its own window. Hosts without a
//! display skip with a printed notice; CI runs this file under `xvfb-run`
//! on lavapipe, and the same contracts run for real on the macOS Metal
//! lane and inside the iOS simulator app (`ios_app`).

use std::path::PathBuf;
use std::sync::Arc;

use luvatrix_ios_shell::{PayloadPolicy, SceneAppBundle, SceneShell, SurfaceGeometry};
use luvatrix_runtime::windowed::WindowedRenderer;

fn display_available() -> bool {
    std::env::var("DISPLAY").is_ok() || std::env::var("WAYLAND_DISPLAY").is_ok()
}

fn event_loop() -> winit::event_loop::EventLoop<()> {
    #[cfg(target_os = "linux")]
    {
        use winit::platform::x11::EventLoopBuilderExtX11;
        winit::event_loop::EventLoop::builder()
            .with_any_thread(true)
            .build()
            .expect("test display must init winit")
    }
    #[cfg(not(target_os = "linux"))]
    {
        winit::event_loop::EventLoop::new().expect("test display must init winit")
    }
}

fn fixture_bundle_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/scene-bundle")
}

fn generated_bundle_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/assistant_native/generated")
}

fn dejavu_font_dir() -> PathBuf {
    PathBuf::from("/usr/share/fonts/truetype/dejavu")
}

const WINDOW_W: u32 = 390;
const WINDOW_H: u32 = 844;

#[test]
fn windowed_shell_presents_bundles_and_meets_the_checksum_contracts() {
    if !display_available() {
        eprintln!("[windowed-shell] skipping: no display (CI runs this under Xvfb)");
        return;
    }
    let event_loop = event_loop();
    let attrs = winit::window::Window::default_attributes()
        .with_inner_size(winit::dpi::PhysicalSize::new(WINDOW_W, WINDOW_H))
        .with_title("luvatrix windowed shell lane");
    #[allow(deprecated)]
    let window = Arc::new(event_loop.create_window(attrs).expect("window must create"));
    let mut renderer =
        WindowedRenderer::new(window).expect("windowed renderer on the local adapter");

    // ── fixture bundle: presents + the #416 two-shot checksum contract ──
    let bundle = SceneAppBundle::load(
        &fixture_bundle_dir(),
        PayloadPolicy::Strict,
        &[dejavu_font_dir()],
    )
    .expect("fixture bundle loads");
    let mut shell = SceneShell::from_bundle(bundle).expect("fixture shell builds");
    renderer.set_asset_table(shell.take_asset_table());
    renderer.set_font_library(shell.font_library());

    renderer.arm_drawable_checksum();
    renderer
        .present(&shell.present_document(&shell.initial_frame()))
        .expect("the initial fixture frame presents");
    // The second shot of an identical frame is what the two-shot
    // contract compares (the scene-gate semantics).
    renderer
        .present(&shell.present_document(&shell.initial_frame()))
        .expect("the fixture frame re-presents");

    let shots = renderer.drawable_checksum_evidence();
    assert!(
        shots.len() >= 2,
        "the armed two-shot readback must fire (got {} shots)",
        shots.len()
    );
    assert!(
        shots[0].distinct_bytes > 0,
        "a blank drawable is a failed render (distinct_bytes={})",
        shots[0].distinct_bytes
    );
    assert_eq!(
        shots[1].changed,
        Some(false),
        "identical inputs must checksum stable frame-to-frame"
    );

    let geo = SurfaceGeometry::new(WINDOW_W, WINDOW_H, 390.0, 844.0);
    // The chip spans logical (24..184, 160..208); the window is 1:1, so
    // the tap feeds logical (96, 180) directly.
    assert!(
        shell.dispatch(geo.pointer_down(96.0, 180.0)).is_none(),
        "the press itself executes nothing"
    );
    let action = shell
        .dispatch(geo.pointer_up(96.0, 180.0))
        .expect("the chip click executes");
    renderer
        .present(&shell.present_document(&action.frame))
        .expect("the recomposed fixture frame presents");

    // ── emitted assistant bundle: substitution + replay on the surface ──
    let bundle = SceneAppBundle::load(
        &generated_bundle_dir(),
        PayloadPolicy::Substitute,
        &[dejavu_font_dir()],
    )
    .expect("the emitted bundle loads in smoke policy");
    let mut shell = SceneShell::from_bundle(bundle).expect("assistant shell builds");
    assert_eq!(shell.substitutions().len(), 2);
    renderer.set_asset_table(shell.take_asset_table());
    renderer.set_font_library(shell.font_library());
    let assistant_initial = shell.initial_frame();
    renderer
        .present(&shell.present_document(&assistant_initial))
        .expect("the assistant initial frame presents");

    // One replay interaction through the mapping: the composer hover flip
    // swaps exactly the variant slice — the composed frame changes.
    let action = shell
        .dispatch(geo.pointer_move(344.0, 768.0))
        .expect("the hover flip must execute");
    assert_eq!(action.executed.len(), 1);
    assert_ne!(
        action.frame.nodes, assistant_initial.nodes,
        "the hover flip swaps the variant slice"
    );
    renderer
        .present(&shell.present_document(&action.frame))
        .expect("the hovered frame presents");

    println!(
        "[windowed-shell] presents=4 adapter={} checksum_shots={} substitutions=2",
        renderer.adapter_name(),
        shots.len()
    );
}
