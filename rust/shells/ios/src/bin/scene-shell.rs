//! `scene-shell` — the RUST-10 smoke binary for the iOS shell lanes.
//!
//! Presents a scene-app bundle to a real winit window and proves the M2
//! gate contracts: presents happen (exit nonzero when a present fails),
//! the #416 two-shot drawable checksum fires when
//! `LUVATRIX_MACOS_DRAWABLE_CHECKSUM` is armed, and the scripted
//! interaction replay reproduces the RUST-06 engine goldens through the
//! shell's coordinate mapping. On the macos lane this exercises
//! wgpu/Metal; on Linux CI it runs under Xvfb with lavapipe; on the iOS
//! simulator lane the same contracts run inside the Xcode wrapper app
//! (`ios_app`). Evidence is numeric/text only.

use std::process::ExitCode;
use std::sync::Arc;

use luvatrix_ios_shell::{
    replay::{assistant_golden_sequence, ReplayPhase},
    PayloadPolicy, SceneAppBundle, SceneShell, ShellError, SurfaceGeometry,
};

struct Args {
    bundle: Option<String>,
    presents: u32,
    width: u32,
    height: u32,
    replay: bool,
    allow_substitution: bool,
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        bundle: None,
        presents: 2,
        width: 390,
        height: 844,
        replay: false,
        allow_substitution: false,
    };
    let mut raw = std::env::args().skip(1);
    while let Some(flag) = raw.next() {
        match flag.as_str() {
            "--bundle" => {
                args.bundle = Some(raw.next().ok_or("--bundle needs a path")?);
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
                    .ok_or("--window needs WxH (e.g. 390x844)")?;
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
            "--replay" => {
                args.replay = true;
            }
            "--allow-asset-substitution" => {
                args.allow_substitution = true;
            }
            other => return Err(format!("unknown argument {other:?}")),
        }
    }
    if args.bundle.is_none() {
        return Err("--bundle <dir> is required (the shell is bundle-driven)".to_string());
    }
    Ok(args)
}

/// The armed checksum contract (the scene-gate gate): when
/// `LUVATRIX_MACOS_DRAWABLE_CHECKSUM` requested the readback proof, the
/// smoke fails unless the #416 two-shot contract actually fired — a
/// surface that cannot COPY_SRC (or a broken arming path) must not let
/// the smoke stay green with zero readback evidence.
fn checksum_contract_met(env_armed: bool, shots: usize) -> bool {
    !env_armed || shots >= 2
}

/// The extra font dirs from `LUVATRIX_FONT_DIRS` (the `font_fallback.py`
/// policy path; the bundle's own `fonts/` dir rides inside the bundle).
fn env_font_dirs() -> Vec<std::path::PathBuf> {
    let raw = std::env::var("LUVATRIX_FONT_DIRS").unwrap_or_default();
    std::env::split_paths(&raw)
        .filter(|dir| !dir.as_os_str().is_empty())
        .collect()
}

#[cfg(target_os = "ios")]
fn main() {
    // On iOS the binary is a valid app executable too (the Xcode wrapper
    // normally enters through the staticlib's exported symbol from
    // main.swift; this keeps the bin target compilable for the target).
    luvatrix_ios_shell::ios_app::luvatrix_scene_shell_main()
}

#[cfg(not(target_os = "ios"))]
fn main() -> ExitCode {
    let args = match parse_args() {
        Ok(args) => args,
        Err(message) => {
            eprintln!("[scene-shell] argument error: {message}");
            return ExitCode::FAILURE;
        }
    };

    let bundle_dir = std::path::PathBuf::from(args.bundle.expect("checked in parse_args"));
    let policy = if args.allow_substitution {
        PayloadPolicy::Substitute
    } else {
        PayloadPolicy::Strict
    };
    let bundle = match SceneAppBundle::load(&bundle_dir, policy, &env_font_dirs()) {
        Ok(bundle) => bundle,
        Err(ShellError::MissingFile(path)) if path.ends_with("scene.json") => {
            eprintln!(
                "[scene-shell] bundle {} is missing scene.json (bundles carry scene.json, \
                 optional prototype.json + scene-assets.json + payloads/ + fonts/)",
                bundle_dir.display()
            );
            return ExitCode::FAILURE;
        }
        Err(err) => {
            eprintln!("[scene-shell] bundle load failed: {err}");
            return ExitCode::FAILURE;
        }
    };
    let mut shell = match SceneShell::from_bundle(bundle) {
        Ok(shell) => shell,
        Err(err) => {
            eprintln!("[scene-shell] shell build failed: {err}");
            return ExitCode::FAILURE;
        }
    };

    let event_loop = match build_event_loop() {
        Ok(event_loop) => event_loop,
        Err(err) => {
            eprintln!("[scene-shell] winit init failed: {err}");
            return ExitCode::FAILURE;
        }
    };
    let attrs = winit::window::Window::default_attributes()
        .with_inner_size(winit::dpi::PhysicalSize::new(args.width, args.height))
        .with_title("luvatrix scene shell");
    #[allow(deprecated)]
    let window = match event_loop.create_window(attrs) {
        Ok(window) => Arc::new(window),
        Err(err) => {
            eprintln!("[scene-shell] window creation failed: {err}");
            return ExitCode::FAILURE;
        }
    };

    let mut renderer = match luvatrix_runtime::WindowedRenderer::new(window) {
        Ok(renderer) => renderer,
        Err(err) => {
            eprintln!("[scene-shell] renderer init failed: {err}");
            return ExitCode::FAILURE;
        }
    };
    renderer.set_asset_table(shell.take_asset_table());
    renderer.set_font_library(shell.font_library());

    let checksum_armed = luvatrix_runtime::WindowedRenderer::drawable_checksum_env_armed();

    let mut presented: u32 = 0;
    if let Err(err) = renderer.present(&shell.present_document(&shell.initial_frame())) {
        eprintln!("[scene-shell] present failed: {err}");
        return ExitCode::FAILURE;
    }
    presented += 1;

    // Optional scripted replay through the physical→logical mapping. The
    // scale derives from the window-vs-frame geometry (the window IS the
    // surface: --window 1170x2532 over a 390x844 frame feeds replay taps
    // at 3x, exactly the Retina-class surface the iOS lane presents on).
    let mut replay_executed: usize = 0;
    let mut replay_revisions: i64 = 1;
    if args.replay {
        let frame = shell.initial_frame();
        let geometry = SurfaceGeometry::new(
            args.width,
            args.height,
            frame.logical_width.max(1) as f64,
            frame.logical_height.max(1) as f64,
        );
        let scale = f64::from(args.width) / frame.logical_width.max(1) as f64;
        for (index, step) in assistant_golden_sequence().iter().enumerate() {
            let event = match &step.phase {
                ReplayPhase::Down => geometry.pointer_down(step.x * scale, step.y * scale),
                ReplayPhase::Up => geometry.pointer_up(step.x * scale, step.y * scale),
                ReplayPhase::Move => geometry.pointer_move(step.x * scale, step.y * scale),
                ReplayPhase::Key(key) => {
                    luvatrix_runtime::InteractionEvent::KeyDown { key: key.clone() }
                }
            };
            match shell.dispatch(event) {
                Some(action) => {
                    if action.executed != step.expected {
                        eprintln!(
                            "[scene-shell] replay step {index} diverged from the engine \
                             golden: executed {:?} expected {:?}",
                            action.executed, step.expected
                        );
                        return ExitCode::FAILURE;
                    }
                    if let Err(err) = renderer.present(&shell.present_document(&action.frame)) {
                        eprintln!("[scene-shell] replay present failed: {err}");
                        return ExitCode::FAILURE;
                    }
                    presented += 1;
                    replay_executed += action.executed.len();
                    replay_revisions = action.frame.revision;
                }
                None => {
                    if !step.expected.is_empty() {
                        eprintln!(
                            "[scene-shell] replay step {index} executed nothing; the engine \
                             golden demands {:?}",
                            step.expected
                        );
                        return ExitCode::FAILURE;
                    }
                }
            }
        }
    }

    // Fill out the requested present count with the current frame (the
    // second present of an unchanged frame is what makes the two-shot
    // checksum's changed=no meaningful).
    while presented < args.presents {
        if let Err(err) = renderer.present(&shell.present_document(&shell.initial_frame())) {
            eprintln!("[scene-shell] present failed: {err}");
            return ExitCode::FAILURE;
        }
        presented += 1;
    }

    // The #416 two-shot stability pass: the run's presents above may span
    // legitimately different frames (the replay flips variants), so the
    // changed=no proof needs a dedicated identical pair at the end.
    if checksum_armed {
        renderer.arm_drawable_checksum();
        for _ in 0..2 {
            let current = shell.initial_frame();
            if let Err(err) = renderer.present(&shell.present_document(&current)) {
                eprintln!("[scene-shell] stability present failed: {err}");
                return ExitCode::FAILURE;
            }
            presented += 1;
        }
    }

    let shots = renderer.drawable_checksum_evidence();
    if !checksum_contract_met(checksum_armed, shots.len()) {
        eprintln!(
            "[scene-shell] drawable checksum contract not met: armed but {} shot(s) recorded \
             (the two-shot readback must fire)",
            shots.len()
        );
        return ExitCode::FAILURE;
    }
    if let (Some(first), Some(second)) = (shots.first(), shots.get(1)) {
        if second.changed == Some(true) {
            eprintln!(
                "[scene-shell] identical inputs checksummed unstable — render is not deterministic"
            );
            return ExitCode::FAILURE;
        }
        if first.distinct_bytes == 0 {
            eprintln!("[scene-shell] blank drawable (distinct_bytes=0) — the scene never drew");
            return ExitCode::FAILURE;
        }
    }

    println!(
        "[scene-shell] presents={presented} window={}x{} adapter={} checksum_shots={} \
         replay={} executed={} revisions={} substitutions={}",
        args.width,
        args.height,
        renderer.adapter_name(),
        shots.len(),
        if args.replay { "ok" } else { "off" },
        replay_executed,
        replay_revisions,
        shell.substitutions().len()
    );
    if let (Some(first), _) = (shots.first(), shots.get(1)) {
        println!(
            "[scene-shell] checksum={:016x} distinct_bytes={}",
            first.digest, first.distinct_bytes
        );
    }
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
        assert!(
            checksum_contract_met(true, 2),
            "two shots satisfy the contract"
        );
        assert!(
            !checksum_contract_met(true, 1),
            "one shot means the two-shot readback never completed"
        );
        assert!(
            !checksum_contract_met(true, 0),
            "armed with zero shots is exactly the silent failure the gate exists to catch"
        );
    }
}
