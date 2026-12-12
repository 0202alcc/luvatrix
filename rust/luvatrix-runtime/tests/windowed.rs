//! RUST-08 stage A: the windowed lane (winit surface) acceptance tests.
//!
//! winit allows one `EventLoop` per process, so every scenario runs
//! sequentially inside one test, each on its own window. Hosts without a
//! display skip with a printed notice (the suite stays green on headless
//! machines); CI runs this file under `xvfb-run` on lavapipe, and the
//! macOS smoke runs it on the M1 Metal lane.

use std::sync::Arc;

use luvatrix_runtime::windowed::WindowedRenderer;
use luvatrix_scene::SceneDocument;

/// The cargo windowed lane runs on Linux X11/Wayland surfaces (CI uses
/// Xvfb + lavapipe). winit on macOS requires the main thread, so the M1
/// Metal surface is proven by the `scene-gate` binary smoke instead of
/// this file.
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

const WINDOW_W: u32 = 390;
const WINDOW_H: u32 = 844;

fn window(
    event_loop: &winit::event_loop::EventLoop<()>,
    width: u32,
    height: u32,
) -> Arc<winit::window::Window> {
    let attrs = winit::window::Window::default_attributes()
        .with_inner_size(winit::dpi::PhysicalSize::new(width, height));
    // Pre-run window creation is the deprecated winit 0.30 path but the
    // only way to exercise the lane's caller-created-window contract
    // (the runtime API takes an `Arc<Window>`) outside `run_app`.
    #[allow(deprecated)]
    Arc::new(
        event_loop
            .create_window(attrs)
            .expect("window creation must succeed under the test display"),
    )
}

/// A document whose logical space is exactly 2x the window: every node
/// coordinate below is in the 780x1688 logical space, so the correct
/// display-space placement is half of each coordinate (scale 0.5).
const SCALED_DOC: &str = r#"{
  "version": 0,
  "frame": {
    "revision": 1,
    "logical_width": 780,
    "logical_height": 1688,
    "display_width": 780,
    "display_height": 1688,
    "ts_ns": 1000,
    "content_offset_x": 0.0,
    "content_offset_y": 0.0,
    "retained": true,
    "nodes": [
      {"type": "clear", "color_rgba": [10, 12, 16, 255]},
      {"type": "rect", "x": 40.0, "y": 40.0, "width": 200.0, "height": 120.0, "color_rgba": [255, 255, 255, 255], "z_index": 0},
      {"type": "circle", "cx": 700.0, "cy": 600.0, "radius": 80.0, "fill_rgba": [0, 122, 255, 255], "stroke_rgba": [0, 0, 0, 0], "stroke_width": 0.0, "z_index": 1}
    ]
  }
}"#;

const CONTENT_DOC: &str = r#"{
  "version": 0,
  "frame": {
    "revision": 1,
    "logical_width": 390,
    "logical_height": 844,
    "display_width": 390,
    "display_height": 844,
    "ts_ns": 1000,
    "content_offset_x": 0.0,
    "content_offset_y": 0.0,
    "retained": true,
    "nodes": [
      {"type": "clear", "color_rgba": [10, 12, 16, 255]},
      {"type": "rect", "x": 20.0, "y": 20.0, "width": 100.0, "height": 60.0, "color_rgba": [255, 255, 255, 255], "z_index": 0},
      {"type": "rounded_rect", "x": 150.0, "y": 20.0, "width": 100.0, "height": 60.0, "radius": 20.0, "color_rgba": [0, 122, 255, 255], "z_index": 1},
      {"type": "circle", "cx": 70.0, "cy": 300.0, "radius": 40.0, "fill_rgba": [255, 180, 0, 255], "stroke_rgba": [0, 0, 0, 0], "stroke_width": 0.0, "z_index": 2}
    ]
  }
}"#;

const OTHER_DOC: &str = r#"{
  "version": 0,
  "frame": {
    "revision": 2,
    "logical_width": 390,
    "logical_height": 844,
    "display_width": 390,
    "display_height": 844,
    "ts_ns": 2000,
    "content_offset_x": 0.0,
    "content_offset_y": 0.0,
    "retained": true,
    "nodes": [
      {"type": "clear", "color_rgba": [10, 12, 16, 255]},
      {"type": "rect", "x": 200.0, "y": 400.0, "width": 120.0, "height": 120.0, "color_rgba": [255, 180, 0, 255], "z_index": 0}
    ]
  }
}"#;

const BLANK_DOC: &str = r#"{
  "version": 0,
  "frame": {
    "revision": 1,
    "logical_width": 390,
    "logical_height": 844,
    "display_width": 390,
    "display_height": 844,
    "ts_ns": 1000,
    "content_offset_x": 0.0,
    "content_offset_y": 0.0,
    "retained": true,
    "nodes": [
      {"type": "clear", "color_rgba": [32, 32, 32, 255]}
    ]
  }
}"#;

fn pixel(rgba: &[u8], x: usize, y: usize) -> [u8; 4] {
    let index = (y * WINDOW_W as usize + x) * 4;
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
        "windowed probe {what} at ({x}, {y}) — got {actual:?}, want {expected:?}"
    );
}

#[test]
fn windowed_lane_gate_acceptance() {
    if !display_available() {
        eprintln!("skipped: no display (set DISPLAY or run under xvfb-run)");
        return;
    }
    let event_loop = event_loop();

    // ── shapes honor the document's logical space at display != logical ──
    // The window is half the document's logical size (scale 0.5): the white
    // rect logical (40, 40)-(240, 160) must land at display (20, 20)-(120, 80)
    // and the circle center at (350, 300). The pre-fix uniform carried the
    // surface's display dims, drawing shapes 1:1 at output pixels instead.
    {
        let doc = SceneDocument::from_json_str(SCALED_DOC).expect("scaled doc parses");
        let mut renderer =
            WindowedRenderer::new(window(&event_loop, WINDOW_W, WINDOW_H)).expect("renderer");
        renderer.capture_next_present();
        renderer.present(&doc).expect("scaled present");
        let rgba = renderer.frame_rgba().expect("capture bytes");
        assert_pixel(&rgba, 25, 25, [255, 255, 255, 255], "scaled rect interior");
        assert_pixel(
            &rgba,
            130,
            100,
            [10, 12, 16, 255],
            "outside the scaled rect",
        );
        assert_pixel(&rgba, 350, 300, [0, 122, 255, 255], "scaled circle center");
    }

    // ── drawable checksum: non-blank, stable, and change-detecting ────────
    {
        let content = SceneDocument::from_json_str(CONTENT_DOC).expect("content doc parses");
        let other = SceneDocument::from_json_str(OTHER_DOC).expect("other doc parses");
        let blank = SceneDocument::from_json_str(BLANK_DOC).expect("blank doc parses");

        let mut renderer =
            WindowedRenderer::new(window(&event_loop, WINDOW_W, WINDOW_H)).expect("renderer");
        renderer.arm_drawable_checksum();
        renderer.present(&content).expect("first present");
        renderer.present(&content).expect("second present");
        let shots = renderer.drawable_checksum_evidence();
        assert_eq!(
            shots.len(),
            2,
            "two-shot contract: exactly the first two presents"
        );
        assert_eq!(shots[0].width, WINDOW_W);
        assert_eq!(shots[0].height, WINDOW_H);
        assert!(
            shots[0].distinct_bytes > 4,
            "a rendered drawable must expose more distinct bytes than a blank one"
        );
        assert_eq!(
            shots[0].changed, None,
            "the first shot has nothing to compare"
        );
        assert_eq!(
            shots[1].changed,
            Some(false),
            "identical re-present is stable"
        );
        assert_eq!(shots[1].digest, shots[0].digest);

        renderer.arm_drawable_checksum();
        renderer.present(&content).expect("third present");
        renderer.present(&other).expect("changed present");
        let shots = renderer.drawable_checksum_evidence();
        assert_eq!(shots.len(), 2);
        assert_eq!(
            shots[1].changed,
            Some(true),
            "changed content must flip the flag"
        );
        assert_ne!(shots[1].digest, shots[0].digest);

        // A blank (clear-only) drawable is provable: a uniform clear color
        // yields at most 4 distinct byte values in the sampled window.
        let mut blank_renderer =
            WindowedRenderer::new(window(&event_loop, WINDOW_W, WINDOW_H)).expect("renderer");
        blank_renderer.arm_drawable_checksum();
        blank_renderer.present(&blank).expect("blank present");
        let shots = blank_renderer.drawable_checksum_evidence();
        assert_eq!(shots.len(), 1);
        assert!(
            shots[0].distinct_bytes <= 4,
            "a clear-only drawable must stay in the blank byte range, got {}",
            shots[0].distinct_bytes
        );
    }

    // ── content offset: transform-only, scaled into display space ─────────
    // Offset (20, 10) is in logical units; at scale 0.5 the display shift
    // is (10, 5): the rect moves from display (20, 20)-(120, 80) to
    // (30, 25)-(130, 85). The pre-fix path applied the logical offset
    // against display-space quads, under-shifting text and shapes alike.
    {
        let doc = SceneDocument::from_json_str(SCALED_DOC).expect("scaled doc parses");
        let mut renderer =
            WindowedRenderer::new(window(&event_loop, WINDOW_W, WINDOW_H)).expect("renderer");
        renderer.capture_next_present();
        renderer.present(&doc).expect("scaled present");
        let before = renderer.frame_rgba().expect("capture before offset");
        assert_pixel(&before, 25, 25, [255, 255, 255, 255], "rect before offset");
        renderer.capture_next_present();
        renderer
            .set_content_offset(20.0, 10.0)
            .expect("offset revision");
        let after = renderer.frame_rgba().expect("capture after offset");
        assert_pixel(
            &after,
            115,
            78,
            [10, 12, 16, 255],
            "old rect corner cleared",
        );
        assert_pixel(
            &after,
            105,
            40,
            [255, 255, 255, 255],
            "rect interior after the scaled shift",
        );
        assert_pixel(
            &after,
            5,
            12,
            [10, 12, 16, 255],
            "outside the correctly shifted rect",
        );
        // Transform-only stability: re-applying the same offset keeps the
        // presented bytes identical (no geometry rebuild, no drift).
        renderer.capture_next_present();
        renderer
            .set_content_offset(20.0, 10.0)
            .expect("repeat offset");
        let repeat = renderer.frame_rgba().expect("capture repeat offset");
        assert_eq!(repeat, after, "transform-only revision is byte-stable");
    }

    // ── evidence is numeric/text: adapter name is reported ────────────────
    {
        let renderer =
            WindowedRenderer::new(window(&event_loop, WINDOW_W, WINDOW_H)).expect("renderer");
        assert!(
            !renderer.adapter_name().is_empty(),
            "adapter must be reported"
        );
    }

    // ── the scene-gate binary proves the checksum contract end to end ────
    // The smoke binary must exit success AND report the two-shot count
    // when the env gate is armed — the CI leg's evidence is only as good
    // as this being discriminating (the stage-H Bugbot finding).
    {
        let output = std::process::Command::new(env!("CARGO_BIN_EXE_scene-gate"))
            .arg("--presents")
            .arg("3")
            .env("LUVATRIX_MACOS_DRAWABLE_CHECKSUM", "1")
            .output()
            .expect("scene-gate binary must run");
        let stdout = String::from_utf8_lossy(&output.stdout).to_string();
        let stderr = String::from_utf8_lossy(&output.stderr).to_string();
        assert!(
            output.status.success(),
            "scene-gate must exit success under the test display; stderr: {stderr}"
        );
        assert!(
            stdout.contains("checksum_shots=2"),
            "the armed run must report exactly the two-shot contract, got: {stdout}"
        );
    }
}
