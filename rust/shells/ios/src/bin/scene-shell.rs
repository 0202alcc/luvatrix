//! `scene-shell` — the RUST-10 smoke binary for the iOS shell lanes.
//!
//! Presents a scene-app bundle to a real winit window and proves the M2
//! gate contracts: presents happen (exit nonzero when a present fails),
//! the #416 two-shot drawable checksum fires when
//! `LUVATRIX_MACOS_DRAWABLE_CHECKSUM` is armed, and the scripted
//! interaction replay reproduces the RUST-06 engine goldens through the
//! shell's coordinate mapping. On the macos lane this exercises
//! wgpu/Metal; on Linux CI it runs under Xvfb with lavapipe; on the iOS
//! simulator lane the same logic runs inside the Xcode wrapper app
//! (`ios_app`). Evidence is numeric/text only.

use std::process::ExitCode;

use luvatrix_ios_shell::{PayloadPolicy, SceneAppBundle};

struct Args {
    bundle: Option<String>,
    scene: Option<String>,
    presents: u32,
    width: u32,
    height: u32,
    /// The physical scale the scripted replay feeds (physical = logical *
    /// scale): proves the pointer mapping on non-1:1 surfaces.
    replay_scale: f64,
    replay: bool,
    allow_substitution: bool,
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        bundle: None,
        scene: None,
        presents: 2,
        width: 390,
        height: 844,
        replay_scale: 1.0,
        replay: false,
        allow_substitution: false,
    };
    let mut raw = std::env::args().skip(1);
    while let Some(flag) = raw.next() {
        match flag.as_str() {
            "--bundle" => {
                args.bundle = Some(raw.next().ok_or("--bundle needs a path")?);
            }
            "--scene" => {
                args.scene = Some(raw.next().ok_or("--scene needs a path")?);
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
            "--replay-scale" => {
                args.replay_scale = raw
                    .next()
                    .ok_or("--replay-scale needs a number")?
                    .parse()
                    .map_err(|_| "--replay-scale must be a positive number".to_string())?;
                if !(args.replay_scale > 0.0) {
                    return Err("--replay-scale must be > 0".to_string());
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
    if args.bundle.is_some() && args.scene.is_some() {
        return Err("--bundle and --scene are mutually exclusive".to_string());
    }
    Ok(args)
}

fn main() -> ExitCode {
    todo!("RUST-10 stage A red: shell smoke binary core not implemented")
}
