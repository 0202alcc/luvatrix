//! The iOS app entry: winit's UIKit backend behind the thin Xcode
//! wrapper's `main.swift` glue (D5 — cargo-mobile2 + thin Xcode wrapper).
//!
//! The same contracts as the desktop `scene-shell` smoke binary run on
//! the simulator lane: presents happen, the #416 two-shot drawable
//! checksum fires when armed, and `--smoke --replay` drives the RUST-06
//! engine goldens through the physical→logical mapping before exiting
//! with evidence. Without `--smoke` the app runs interactively: touches
//! dispatch through the shell core and re-present executed actions —
//! the scene app with **no embedded Python anywhere** (the 3.12 pin is
//! gone from this path).
//!
//! Smoke mode is event-driven (`resumed` sets up, `RedrawRequested`
//! advances the state machine) so every present rides a pumped run loop
//! — the shape a real UIKit app needs and the shape CI can trust.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use luvatrix_runtime::windowed::WindowedRenderer;
use winit::application::ApplicationHandler;
use winit::event::WindowEvent;
use winit::event_loop::{ActiveEventLoop, EventLoop};
use winit::window::{Window, WindowId};

use crate::bundle::{PayloadPolicy, SceneAppBundle, ShellError};
use crate::replay::{assistant_golden_sequence, ReplayPhase};
use crate::shell::SceneShell;
use crate::SurfaceGeometry;

/// The smoke state machine (advances one step per redraw).
enum SmokeState {
    /// Drive the replay sequence (index into the golden steps).
    Replaying(usize),
    /// Present the current frame until the target count is met. The
    /// target guarantees the armed two-shot stability pair even when the
    /// replay already crossed the requested present count.
    Filling { presented: u32, target: u32 },
    /// All contracts checked; the pass exits (or the app keeps drawing
    /// in interactive mode).
    Done,
}

struct IosArgs {
    /// A bundle dir: absolute, or relative to the app bundle's `scenes/`
    /// resources folder (the wrapper packages bundles there).
    bundle: Option<String>,
    presents: u32,
    replay: bool,
    smoke: bool,
    shell_only: bool,
    allow_substitution: bool,
}

fn parse_ios_args() -> IosArgs {
    let mut args = IosArgs {
        bundle: None,
        presents: 2,
        replay: false,
        smoke: false,
        shell_only: false,
        allow_substitution: false,
    };
    let mut raw = std::env::args().skip(1);
    while let Some(flag) = raw.next() {
        match flag.as_str() {
            "--bundle" => {
                args.bundle = raw.next();
            }
            "--presents" => {
                if let Some(value) = raw.next() {
                    if let Ok(parsed) = value.parse::<u32>() {
                        if parsed > 0 {
                            args.presents = parsed;
                        }
                    }
                }
            }
            "--replay" => args.replay = true,
            "--smoke" => args.smoke = true,
            "--shell-only" => args.shell_only = true,
            "--allow-asset-substitution" => args.allow_substitution = true,
            _ => {}
        }
    }
    args
}

/// Resolve the bundle dir: explicit paths may be absolute (CI lanes) or
/// a name relative to the app bundle's `scenes/` resources. With no
/// `--bundle`, the first directory under `scenes/` wins — a tap-launched
/// app has no argv.
fn resolve_bundle_dir(name: Option<&str>) -> Result<PathBuf, ShellError> {
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
        .ok_or_else(|| ShellError::Invalid("cannot locate the app bundle directory".into()))?;
    let scenes_dir = exe_dir.join("scenes");
    if let Some(name) = name {
        let candidate = PathBuf::from(name);
        if candidate.is_absolute() {
            return Ok(candidate);
        }
        return Ok(scenes_dir.join(name));
    }
    let mut entries: Vec<PathBuf> = std::fs::read_dir(&scenes_dir)
        .map_err(|_| ShellError::MissingFile(scenes_dir.clone()))?
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.path())
        .filter(|path| path.is_dir())
        .collect();
    entries.sort();
    entries
        .into_iter()
        .next()
        .ok_or_else(|| ShellError::MissingFile(scenes_dir))
}

fn env_font_dirs() -> Vec<PathBuf> {
    let raw = std::env::var("LUVATRIX_FONT_DIRS").unwrap_or_default();
    std::env::split_paths(&raw)
        .filter(|dir| !dir.as_os_str().is_empty())
        .collect()
}

struct ShellApp {
    args: IosArgs,
    state: SmokeState,
    shell: Option<SceneShell>,
    renderer: Option<WindowedRenderer>,
    window: Option<Arc<Window>>,
    geometry: Option<SurfaceGeometry>,
    presented: u32,
    replay_executed: usize,
    replay_revisions: i64,
    checksum_armed: bool,
}

impl ShellApp {
    fn new(args: IosArgs) -> ShellApp {
        let checksum_armed = WindowedRenderer::drawable_checksum_env_armed();
        ShellApp {
            args,
            state: SmokeState::Done,
            shell: None,
            renderer: None,
            window: None,
            geometry: None,
            presented: 0,
            replay_executed: 0,
            replay_revisions: 1,
            checksum_armed,
        }
    }

    fn present_current(&mut self) -> Result<(), String> {
        let shell = self.shell.as_ref().expect("shell set up in resumed");
        let renderer = self.renderer.as_mut().expect("renderer set up in resumed");
        let frame = shell.initial_frame();
        renderer
            .present(&shell.present_document(&frame))
            .map_err(|err| err.to_string())
    }

    fn sync_geometry(&mut self) {
        if let Some(window) = &self.window {
            let size = window.inner_size();
            let shell = self.shell.as_ref().expect("shell set up in resumed");
            let frame = shell.initial_frame();
            self.geometry = Some(SurfaceGeometry::new(
                size.width,
                size.height,
                frame.logical_width.max(1) as f64,
                frame.logical_height.max(1) as f64,
            ));
        }
    }

    /// The option-G renderer-free smoke path (Alec's approval, Dec 10):
    /// prove the UIKit entry, the window, the app-bundle resolution, the
    /// FFL font sources, and the RUST-06 engine goldens replaying
    /// on-device — everything except the GPU present, which the upstream
    /// wgpu iOS-Simulator blocker (gfx-rs/wgpu#7057) makes impossible to
    /// request today. Never creates a wgpu device; the full-render path
    /// below this branch is untouched and the lane's full-render step
    /// stays expected-red, so nothing here can read as a render pass.
    fn run_shell_only(&mut self, event_loop: &ActiveEventLoop) -> ! {
        let attrs = Window::default_attributes().with_title("luvatrix scene shell");
        let window = match event_loop.create_window(attrs) {
            Ok(window) => Arc::new(window),
            Err(err) => {
                eprintln!("[ios-scene-shell] shell-only window creation failed: {err}");
                std::process::exit(1);
            }
        };
        let bundle_dir = match resolve_bundle_dir(self.args.bundle.as_deref()) {
            Ok(dir) => dir,
            Err(err) => {
                eprintln!("[ios-scene-shell] shell-only bundle resolution failed: {err}");
                std::process::exit(1);
            }
        };
        let policy = if self.args.allow_substitution {
            PayloadPolicy::Substitute
        } else {
            PayloadPolicy::Strict
        };
        let bundle = match SceneAppBundle::load(&bundle_dir, policy, &env_font_dirs()) {
            Ok(bundle) => bundle,
            Err(err) => {
                eprintln!(
                    "[ios-scene-shell] shell-only bundle load failed: {err} (dir: {})",
                    bundle_dir.display()
                );
                std::process::exit(1);
            }
        };
        let substitutions = bundle.substitutions.len();
        let mut shell = match SceneShell::from_bundle(bundle) {
            Ok(shell) => shell,
            Err(err) => {
                eprintln!("[ios-scene-shell] shell-only shell build failed: {err}");
                std::process::exit(1);
            }
        };
        let size = window.inner_size();
        let frame = shell.initial_frame();
        let geometry = SurfaceGeometry::new(
            size.width,
            size.height,
            frame.logical_width.max(1) as f64,
            frame.logical_height.max(1) as f64,
        );
        let scale = f64::from(geometry.physical.0) / geometry.logical.0;
        let (replay_state, executed, revisions) = if self.args.replay {
            match crate::replay::drive_replay(
                &mut shell,
                &geometry,
                &crate::replay::assistant_golden_sequence(),
                scale,
            ) {
                Ok(evidence) => ("ok", evidence.executed, evidence.revisions),
                Err(divergence) => {
                    eprintln!(
                        "[ios-scene-shell] shell-only replay diverged at step {}: executed \
                         {:?} expected {:?}",
                        divergence.index, divergence.executed, divergence.expected
                    );
                    std::process::exit(1);
                }
            }
        } else {
            ("off", 0, 1)
        };
        println!(
            "[ios-scene-shell] shell replay, render pending wgpu #7057: mode=shell-only \
             replay={replay_state} executed={executed} revisions={revisions} \
             substitutions={substitutions} surface={}x{}",
            geometry.physical.0, geometry.physical.1
        );
        println!("[ios-scene-shell] smoke=ok shell-only pass complete");
        std::process::exit(0);
    }

    /// Enter the fill phase: arm the #416 checksum fresh (the run's
    /// earlier presents may span legitimately different frames — the
    /// replay flips variants — so the changed=no stability pair must come
    /// from identical fill presents) and set a target that guarantees
    /// the two-shot pair even past the requested count.
    fn enter_filling(&mut self) {
        if let Some(renderer) = self.renderer.as_mut() {
            renderer.arm_drawable_checksum();
        }
        let target = if self.checksum_armed {
            self.args.presents.max(self.presented + 2)
        } else {
            self.args.presents
        };
        self.state = SmokeState::Filling {
            presented: self.presented,
            target,
        };
    }

    fn replay_event(&self, index: usize) -> Option<luvatrix_runtime::InteractionEvent> {
        let geometry = self.geometry.as_ref()?;
        let step = assistant_golden_sequence().get(index)?.clone();
        // The golden coordinates are logical; feed them at the surface's
        // real scale so the mapping is exercised (a real iPhone surface is
        // ~3x — and the CI parity reference renders at the same window
        // size to make digests comparable).
        let scale = geometry.physical.0 as f64 / geometry.logical.0;
        Some(match &step.phase {
            ReplayPhase::Down => geometry.pointer_down(step.x * scale, step.y * scale),
            ReplayPhase::Up => geometry.pointer_up(step.x * scale, step.y * scale),
            ReplayPhase::Move => geometry.pointer_move(step.x * scale, step.y * scale),
            ReplayPhase::Key(key) => {
                luvatrix_runtime::InteractionEvent::KeyDown { key: key.clone() }
            }
        })
    }

    fn finish_smoke(&self, exit_ok: bool, message: &str) -> ! {
        if !exit_ok {
            eprintln!("[ios-scene-shell] SMOKE FAILED: {message}");
        }
        let shots = self
            .renderer
            .as_ref()
            .map(|renderer| renderer.drawable_checksum_evidence())
            .unwrap_or_default();
        if self.checksum_armed && shots.len() < 2 {
            eprintln!(
                "[ios-scene-shell] SMOKE FAILED: drawable checksum armed but {} shot(s) \
                 recorded (the two-shot readback must fire)",
                shots.len()
            );
            std::process::exit(1);
        }
        if let (Some(first), Some(second)) = (shots.first(), shots.get(1)) {
            if second.changed == Some(true) {
                eprintln!("[ios-scene-shell] SMOKE FAILED: identical inputs checksummed unstable");
                std::process::exit(1);
            }
            if first.distinct_bytes == 0 {
                eprintln!("[ios-scene-shell] SMOKE FAILED: blank drawable (distinct_bytes=0)");
                std::process::exit(1);
            }
        }
        let renderer = self.renderer.as_ref().expect("renderer set up in resumed");
        println!(
            "[ios-scene-shell] presents={} adapter={} checksum_shots={} replay={} \
             executed={} revisions={} substitutions={}",
            self.presented,
            renderer.adapter_name(),
            shots.len(),
            if self.args.replay { "ok" } else { "off" },
            self.replay_executed,
            self.replay_revisions,
            self.shell
                .as_ref()
                .map(|shell| shell.substitutions().len())
                .unwrap_or(0),
        );
        if let Some(first) = shots.first() {
            println!(
                "[ios-scene-shell] checksum={:016x} distinct_bytes={}",
                first.digest, first.distinct_bytes
            );
        }
        if !exit_ok {
            std::process::exit(1);
        }
        println!("[ios-scene-shell] smoke=ok {message}");
        std::process::exit(0);
    }
}

impl ApplicationHandler for ShellApp {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.window.is_some() {
            return; // redundant resumed (the winit iOS lifecycle repeats these)
        }
        if self.args.shell_only {
            self.run_shell_only(event_loop);
        }
        let attrs = Window::default_attributes().with_title("luvatrix scene shell");
        let window = match event_loop.create_window(attrs) {
            Ok(window) => Arc::new(window),
            Err(err) => {
                eprintln!("[ios-scene-shell] window creation failed: {err}");
                std::process::exit(1);
            }
        };
        let mut renderer = match WindowedRenderer::new(window.clone()) {
            Ok(renderer) => renderer,
            Err(err) => {
                eprintln!("[ios-scene-shell] renderer init failed: {err}");
                std::process::exit(1);
            }
        };

        let bundle_dir = match resolve_bundle_dir(self.args.bundle.as_deref()) {
            Ok(dir) => dir,
            Err(err) => {
                eprintln!("[ios-scene-shell] bundle resolution failed: {err}");
                std::process::exit(1);
            }
        };
        let policy = if self.args.allow_substitution {
            PayloadPolicy::Substitute
        } else {
            PayloadPolicy::Strict
        };
        let bundle = match SceneAppBundle::load(&bundle_dir, policy, &env_font_dirs()) {
            Ok(bundle) => bundle,
            Err(err) => {
                eprintln!(
                    "[ios-scene-shell] bundle load failed: {err} (dir: {})",
                    bundle_dir.display()
                );
                std::process::exit(1);
            }
        };
        let mut shell = match SceneShell::from_bundle(bundle) {
            Ok(shell) => shell,
            Err(err) => {
                eprintln!("[ios-scene-shell] shell build failed: {err}");
                std::process::exit(1);
            }
        };
        renderer.set_asset_table(shell.take_asset_table());
        renderer.set_font_library(shell.font_library());

        self.shell = Some(shell);
        self.renderer = Some(renderer);
        self.window = Some(window);
        self.sync_geometry();

        if let Err(err) = self.present_current() {
            eprintln!("[ios-scene-shell] initial present failed: {err}");
            std::process::exit(1);
        }
        self.presented = 1;

        if !self.args.smoke {
            return; // interactive app: touches drive the shell from here
        }
        if self.args.replay {
            self.state = SmokeState::Replaying(0);
        } else {
            self.enter_filling();
        }
        if let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    fn window_event(
        &mut self,
        _event_loop: &ActiveEventLoop,
        _window_id: WindowId,
        event: WindowEvent,
    ) {
        match event {
            WindowEvent::Touch(touch) => {
                // The interactive app path: every touch dispatches through
                // the shell core; executed actions re-present.
                let Some(geometry) = self.geometry else {
                    return;
                };
                let event = match touch.phase {
                    winit::event::TouchPhase::Started => {
                        geometry.pointer_down(touch.location.x, touch.location.y)
                    }
                    winit::event::TouchPhase::Moved => {
                        geometry.pointer_move(touch.location.x, touch.location.y)
                    }
                    winit::event::TouchPhase::Ended | winit::event::TouchPhase::Cancelled => {
                        geometry.pointer_up(touch.location.x, touch.location.y)
                    }
                };
                let Some(shell) = self.shell.as_mut() else {
                    return;
                };
                if let Some(action) = shell.dispatch(event) {
                    if let Some(renderer) = self.renderer.as_mut() {
                        if let Err(err) = renderer.present(&shell.present_document(&action.frame)) {
                            eprintln!("[ios-scene-shell] touch present failed: {err}");
                        }
                    }
                }
            }
            WindowEvent::Resized(size) => {
                if let Some(renderer) = self.renderer.as_mut() {
                    if renderer
                        .resize(size.width.max(1), size.height.max(1))
                        .is_ok()
                    {
                        self.sync_geometry();
                    }
                }
            }
            WindowEvent::RedrawRequested => {
                if !self.args.smoke {
                    return;
                }
                // Decide the transition with a short-lived immutable
                // borrow, then act — no state borrow crosses method calls.
                enum Next {
                    ReplayStep(usize),
                    EnterFill,
                    Fill,
                    Finish,
                }
                let next = match &self.state {
                    SmokeState::Replaying(index) if *index < assistant_golden_sequence().len() => {
                        Next::ReplayStep(*index)
                    }
                    SmokeState::Replaying(_) => Next::EnterFill,
                    SmokeState::Filling { presented, target } if *presented < *target => Next::Fill,
                    SmokeState::Filling { .. } | SmokeState::Done => Next::Finish,
                };
                match next {
                    Next::ReplayStep(index) => {
                        let step = assistant_golden_sequence()[index].clone();
                        let Some(event) = self.replay_event(index) else {
                            self.finish_smoke(false, "replay step has no surface geometry");
                        };
                        let Some(shell) = self.shell.as_mut() else {
                            return;
                        };
                        match shell.dispatch(event) {
                            Some(action) => {
                                if action.executed != step.expected {
                                    self.finish_smoke(
                                        false,
                                        &format!(
                                            "replay step {index} diverged from the engine golden \
                                             (executed {:?}, expected {:?})",
                                            action.executed, step.expected
                                        ),
                                    );
                                }
                                let Some(renderer) = self.renderer.as_mut() else {
                                    return;
                                };
                                let document = shell.present_document(&action.frame);
                                if let Err(err) = renderer.present(&document) {
                                    self.finish_smoke(
                                        false,
                                        &format!("replay present failed: {err}"),
                                    );
                                }
                                self.presented += 1;
                                self.replay_executed += action.executed.len();
                                self.replay_revisions = action.frame.revision;
                            }
                            None => {
                                if !step.expected.is_empty() {
                                    self.finish_smoke(
                                        false,
                                        &format!(
                                            "replay step {index} executed nothing; the engine \
                                             golden demands {} action(s)",
                                            step.expected.len()
                                        ),
                                    );
                                }
                            }
                        }
                        self.state = SmokeState::Replaying(index + 1);
                        if let Some(window) = &self.window {
                            window.request_redraw();
                        }
                    }
                    Next::EnterFill => {
                        self.enter_filling();
                        if let Some(window) = &self.window {
                            window.request_redraw();
                        }
                    }
                    Next::Fill => {
                        if let Err(err) = self.present_current() {
                            self.finish_smoke(false, &format!("present failed: {err}"));
                        }
                        self.presented += 1;
                        if let SmokeState::Filling { presented, .. } = &mut self.state {
                            *presented = self.presented;
                        }
                        if let Some(window) = &self.window {
                            window.request_redraw();
                        }
                    }
                    Next::Finish => {
                        self.state = SmokeState::Done;
                        self.finish_smoke(true, "all presents and contracts verified");
                    }
                }
            }
            _ => {}
        }
    }
}

/// The wrapper's `main.swift` glue calls this exported C entry.
#[no_mangle]
pub extern "C" fn luvatrix_scene_shell_main() {
    let args = parse_ios_args();
    let mut app = ShellApp::new(args);
    let event_loop = match EventLoop::new() {
        Ok(event_loop) => event_loop,
        Err(err) => {
            eprintln!("[ios-scene-shell] winit init failed: {err}");
            std::process::exit(1);
        }
    };
    // On iOS `run_app` drives `UIApplicationMain` and never returns.
    if let Err(err) = event_loop.run_app(&mut app) {
        eprintln!("[ios-scene-shell] event loop failed: {err}");
        std::process::exit(1);
    }
}
