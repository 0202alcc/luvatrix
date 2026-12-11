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

fn change_to(destination: &str) -> AppliedAction {
    AppliedAction::Node {
        navigation: luvatrix_scene::Navigation::ChangeTo,
        destination_id: Some(destination.to_string()),
        transition: None,
    }
}

/// The observable evidence a completed replay pass reports (numeric/text
/// only — the smoke lanes' evidence lines carry these fields).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ReplayEvidence {
    pub executed: usize,
    pub revisions: i64,
}

/// One replay step diverged from the golden it demanded: the step index,
/// what executed, and what the golden expected.
#[derive(Debug, Clone, PartialEq)]
pub struct ReplayDivergence {
    pub index: usize,
    pub executed: Vec<AppliedAction>,
    pub expected: Vec<AppliedAction>,
}

/// Drive a step list through the shell's dispatch path, asserting every
/// step's executed actions equal the golden's expectation. Physical
/// coordinates come from the geometry's own per-axis logical→physical
/// mapping — the same mapping the real surface's rendered content uses.
/// Returns the pass's evidence, or the first
/// divergence (the smoke lanes fail loudly on it, never on a mismatched
/// count alone).
pub fn drive_replay(
    shell: &mut crate::shell::SceneShell,
    geometry: &crate::SurfaceGeometry,
    steps: &[ReplayStep],
) -> Result<ReplayEvidence, ReplayDivergence> {
    let mut executed = 0usize;
    let mut revisions = 1i64;
    for (index, step) in steps.iter().enumerate() {
        // Per-axis logical→physical through the geometry itself: scripted
        // taps land where the rendered content sits on ANY surface,
        // including screens whose aspect differs from the frame's.
        let (x, y) = geometry.logical_to_physical(step.x, step.y);
        let event = match &step.phase {
            ReplayPhase::Down => geometry.pointer_down(x, y),
            ReplayPhase::Up => geometry.pointer_up(x, y),
            ReplayPhase::Move => geometry.pointer_move(x, y),
            ReplayPhase::Key(key) => {
                luvatrix_runtime::InteractionEvent::KeyDown { key: key.clone() }
            }
        };
        match shell.dispatch(event) {
            Some(action) => {
                if action.executed != step.expected {
                    return Err(ReplayDivergence {
                        index,
                        executed: action.executed,
                        expected: step.expected.clone(),
                    });
                }
                executed += action.executed.len();
                revisions = action.frame.revision;
            }
            None => {
                if !step.expected.is_empty() {
                    return Err(ReplayDivergence {
                        index,
                        executed: Vec::new(),
                        expected: step.expected.clone(),
                    });
                }
            }
        }
    }
    Ok(ReplayEvidence {
        executed,
        revisions,
    })
}

/// The assistant prototype golden sequence (engine-transcribed, the same
/// sequence `emitted_prototype.rs` replays against the raw interpreter):
/// hover flip + leave, click flip, filtered key, navigate, back, overlay
/// open/close, set-variable + conditional, and the two warn-only no-op
/// chips. Nineteen steps, nine executed actions, final revision 10.
pub fn assistant_golden_sequence() -> Vec<ReplayStep> {
    use ReplayPhase::{Down, Key, Move, Up};
    vec![
        // Hover the composer: transient flip to the Hover variant.
        ReplayStep {
            phase: Move,
            x: 344.0,
            y: 768.0,
            expected: vec![change_to("6492:5011")],
        },
        // Leave: the hover override reverts (no entry fires).
        ReplayStep {
            phase: Move,
            x: 10.0,
            y: 10.0,
            expected: Vec::new(),
        },
        // Click the composer: persistent flip to the Active variant.
        ReplayStep {
            phase: Down,
            x: 344.0,
            y: 768.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Up,
            x: 344.0,
            y: 768.0,
            expected: vec![change_to("6492:5012")],
        },
        // The key trigger fires only on the transcribed key code.
        ReplayStep {
            phase: Key(Some("escape".into())),
            x: 0.0,
            y: 0.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Key(Some("space".into())),
            x: 0.0,
            y: 0.0,
            expected: vec![change_to("6492:5012")],
        },
        // Navigate to the detail frame; the transition rides verbatim.
        ReplayStep {
            phase: Down,
            x: 195.0,
            y: 28.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Up,
            x: 195.0,
            y: 28.0,
            expected: vec![AppliedAction::Node {
                navigation: luvatrix_scene::Navigation::Navigate,
                destination_id: Some("6492:42099".to_string()),
                transition: Some(luvatrix_scene::Transition {
                    easing: "SMART_ANIMATE".to_string(),
                    duration_ms: 300.0,
                }),
            }],
        },
        // Back returns to the main frame and pops the stack.
        ReplayStep {
            phase: Down,
            x: 64.0,
            y: 72.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Up,
            x: 64.0,
            y: 72.0,
            expected: vec![AppliedAction::Node {
                navigation: luvatrix_scene::Navigation::Back,
                destination_id: None,
                transition: None,
            }],
        },
        // Overlay open over the main frame.
        ReplayStep {
            phase: Down,
            x: 28.0,
            y: 134.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Up,
            x: 28.0,
            y: 134.0,
            expected: vec![AppliedAction::Node {
                navigation: luvatrix_scene::Navigation::Overlay,
                destination_id: Some("6492:42098".to_string()),
                transition: None,
            }],
        },
        // Overlay close.
        ReplayStep {
            phase: Down,
            x: 98.0,
            y: 356.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Up,
            x: 98.0,
            y: 356.0,
            expected: vec![AppliedAction::Node {
                navigation: luvatrix_scene::Navigation::CloseOverlay,
                destination_id: None,
                transition: None,
            }],
        },
        // Set-variable + conditional: the then branch lands (badge-on).
        ReplayStep {
            phase: Down,
            x: 40.0,
            y: 96.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Up,
            x: 40.0,
            y: 96.0,
            expected: vec![
                AppliedAction::SetVariable {
                    variable_id: "VariableID:demo/badge-on".to_string(),
                },
                AppliedAction::Conditional {
                    conditional_id: "cond-badge".to_string(),
                },
            ],
        },
        // The press chip's change_to carries no containing instance:
        // warn once and no-op.
        ReplayStep {
            phase: Down,
            x: 74.0,
            y: 536.0,
            expected: Vec::new(),
        },
        // The url action warns once and never executes.
        ReplayStep {
            phase: Down,
            x: 74.0,
            y: 584.0,
            expected: Vec::new(),
        },
        ReplayStep {
            phase: Up,
            x: 74.0,
            y: 584.0,
            expected: Vec::new(),
        },
    ]
}
