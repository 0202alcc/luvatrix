//! The scripted interaction replay for the smoke lanes: the RUST-06
//! engine goldens (transcribed in `emitted_prototype.rs` from a live
//! Python `InteractionEngine` run) fed through the shell's physical
//! coordinate mapping, so the simulator lane proves interactions play
//! on-device with the same observable state the Python engine produced.

use luvatrix_runtime::AppliedAction;

/// One replay step's input phase.
#[derive(Debug, Clone, PartialEq)]
pub enum ReplayPhase {
    Down,
    Up,
    Move,
    /// The optional key filter (`None` fires any-key entries).
    Key(Option<String>),
}

/// One scripted replay step: an input event in the scene's *logical*
/// coordinates (the driver multiplies by the surface scale and feeds
/// physical coordinates through `SurfaceGeometry`, so the mapping is
/// exercised end to end) plus the executed actions the engine golden
/// demands.
#[derive(Debug, Clone, PartialEq)]
pub struct ReplayStep {
    pub phase: ReplayPhase,
    pub x: f64,
    pub y: f64,
    pub expected: Vec<AppliedAction>,
}

/// The assistant prototype golden sequence (engine-transcribed, the same
/// sequence `emitted_prototype.rs` replays against the raw interpreter):
/// hover flip + leave, click flip, filtered key, navigate, back, overlay
/// open/close, set-variable + conditional, and the two warn-only no-op
/// chips. Nine executed actions, final revision 10.
pub fn assistant_golden_sequence() -> Vec<ReplayStep> {
    todo!("RUST-10 stage A red: replay sequence not implemented")
}
