//! `scene-gate` — the RUST-08 windowed smoke binary for CI lanes.
//!
//! Presents a scene v0 document to a real winit window N times and proves
//! the M1 gate contracts on the actual surface: presents happen (the
//! `--require-scene-frames` analog — the process exits nonzero when a
//! present fails or none complete) and the drawable checksum readback
//! fires when `LUVATRIX_MACOS_DRAWABLE_CHECKSUM` is armed (the #416
//! two-shot log contract, same lines the renderer prints).
//!
//! On the M1 lane this exercises wgpu/Metal; on Linux CI it runs under
//! Xvfb with lavapipe. Evidence is numeric/text only.

use std::process::ExitCode;
use std::sync::Arc;

use luvatrix_runtime::windowed::WindowedRenderer;
use luvatrix_scene::SceneDocument;

/// The default fixture: the all-shapes scene (mobile logical dims
/// 390x844 — the frozen-golden frame's logical size).
const DEFAULT_DOCUMENT: &str = include_str!("../../tests/fixtures/all_shapes_scene.json");

struct Args {
    document: Option<String>,
    presents: u32,
    width: u32,
    height: u32,
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        document: None,
        presents: 3,
        width: 390,
        height: 844,
    };
    let mut raw = std::env::args().skip(1);
    while let Some(flag) = raw.next() {
        match flag.as_str() {
            "--document" => {
                args.document = Some(raw.next().ok_or("--document needs a path")?);
            }
            "--presents" => {
                args.presents = raw
                    .next()
                    .ok_or("--presents needs a count")?
                    .parse()
                    .map_err(|_| "--presents must be a positive integer".to_string())?;
                if args.presents == 0 {
                    return Err("--presents must be > 0".to_string());
                }
            }
            "--window" => {
                let window = raw.next().ok_or("--window needs WxH")?;
                let (w, h) = window
                    .split_once('x')
                    .ok_or("--window needs WxH (e.g. 390x844)".to_string())?;
                args.width = w
                    .parse()
                    .map_err(|_| "--window width must be an integer".to_string())?;
                args.height = h
                    .parse()
                    .map_err(|_| "--window height must be an integer".to_string())?;
                if args.width == 0 || args.height == 0 {
                    return Err("--window dims must be > 0".to_string());
                }
            }
            other => return Err(format!("unknown argument {other:?}")),
        }
    }
    Ok(args)
}

/// The armed checksum contract: when `LUVATRIX_MACOS_DRAWABLE_CHECKSUM`
/// requested the readback proof, the gate fails unless the #416
/// two-shot contract actually fired — a surface that cannot COPY_SRC
/// (or a broken arming path) must not let the smoke leg stay green with
/// zero readback evidence.
fn checksum_contract_met(env_armed: bool, shots: usize) -> bool {
    // Stage-H Bugbot red stub: preserves the current always-pass
    // behavior so the pinned contract below fails for the expected
    // reason before the fix lands.
    let _ = (env_armed, shots);
    true
}

#[cfg(test)]
mod tests {
    use super::checksum_contract_met;

    #[test]
    fn unarmed_gate_never_requires_shots() {
        assert!(checksum_contract_met(false, 0));
        assert!(checksum_contract_met(false, 2));
    }

    #[test]
    fn armed_gate_requires_the_two_shot_contract() {
        assert!(checksum_contract_met(true, 2), "two shots satisfy the contract");
        assert!(
            !checksum_contract_met(true, 1),
            "one shot means the two-shot readback never completed"
        );
        assert!(
            !checksum_contract_met(true, 0),
            "armed with zero shots is exactly the silent-failure the gate exists to catch"
        );
    }
}

fn main() -> ExitCode {
    let args = match parse_args() {
        Ok(args) => args,
        Err(message) => {
            eprintln!("[rust-scene-gate] argument error: {message}");
            return ExitCode::FAILURE;
        }
    };

    let document_text = match &args.document {
        Some(path) => match std::fs::read_to_string(path) {
            Ok(text) => text,
            Err(err) => {
                eprintln!("[rust-scene-gate] cannot read document {path}: {err}");
                return ExitCode::FAILURE;
            }
        },
        None => DEFAULT_DOCUMENT.to_string(),
    };
    let document = match SceneDocument::from_json_str(&document_text) {
        Ok(document) => document,
        Err(err) => {
            eprintln!("[rust-scene-gate] document parse error: {err}");
            return ExitCode::FAILURE;
        }
    };

    let event_loop = match build_event_loop() {
        Ok(event_loop) => event_loop,
        Err(err) => {
            eprintln!("[rust-scene-gate] winit init failed: {err}");
            return ExitCode::FAILURE;
        }
    };
    let attrs = winit::window::Window::default_attributes()
        .with_inner_size(winit::dpi::PhysicalSize::new(args.width, args.height))
        .with_title("luvatrix scene gate");
    // Pre-run window creation is the deprecated winit 0.30 path but the
    // only way to present without entering `run_app` — the same caller-
    // created-window contract the runtime API is built around.
    #[allow(deprecated)]
    let window = match event_loop.create_window(attrs) {
        Ok(window) => Arc::new(window),
        Err(err) => {
            eprintln!("[rust-scene-gate] window creation failed: {err}");
            return ExitCode::FAILURE;
        }
    };

    let mut renderer = match WindowedRenderer::new(window) {
        Ok(renderer) => renderer,
        Err(err) => {
            eprintln!("[rust-scene-gate] renderer init failed: {err}");
            return ExitCode::FAILURE;
        }
    };

    let checksum_armed = WindowedRenderer::drawable_checksum_env_armed();
    if checksum_armed {
        renderer.arm_drawable_checksum();
    }

    let mut presented: u32 = 0;
    for _ in 0..args.presents {
        if let Err(err) = renderer.present(&document) {
            eprintln!("[rust-scene-gate] present failed: {err}");
            return ExitCode::FAILURE;
        }
        presented += 1;
    }

    let shots = renderer.drawable_checksum_evidence();
    if !checksum_contract_met(checksum_armed, shots.len()) {
        eprintln!(
            "[rust-scene-gate] drawable checksum contract not met: armed but {} shot(s) \
             recorded (the two-shot readback must fire)",
            shots.len()
        );
        return ExitCode::FAILURE;
    }
    println!(
        "[rust-scene-gate] presents={presented} window={}x{} adapter={} checksum_shots={}",
        args.width,
        args.height,
        renderer.adapter_name(),
        shots.len()
    );
    ExitCode::SUCCESS
}

fn build_event_loop() -> Result<winit::event_loop::EventLoop<()>, winit::error::EventLoopError> {
    #[cfg(target_os = "linux")]
    {
        use winit::platform::x11::EventLoopBuilderExtX11;
        // CI runs under Xvfb where any-thread creation is the supported
        // path (no session bus assumptions).
        winit::event_loop::EventLoop::builder()
            .with_any_thread(true)
            .build()
    }
    #[cfg(not(target_os = "linux"))]
    {
        winit::event_loop::EventLoop::new()
    }
}
