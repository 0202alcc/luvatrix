//! The interpreter state machine and dispatch loop, transcribed from
//! `luvatrix_core/core/figma_interactions.py`.

use luvatrix_scene::{
    Navigation, PrototypeAction, ScenePrototype, Transition, TriggerKind, VariableValue,
};
use std::collections::{BTreeMap, BTreeSet, HashMap};

use super::event::InteractionEvent;

/// Failure modes for building an interpreter from a prototype document.
#[derive(Debug)]
pub enum InteractionsError {
    /// The prototype failed schema validation; the message is the scene
    /// validation error text.
    InvalidPrototype(String),
}

impl std::fmt::Display for InteractionsError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            InteractionsError::InvalidPrototype(message) => {
                write!(f, "invalid scene prototype: {message}")
            }
        }
    }
}

impl std::error::Error for InteractionsError {}

/// One applied action, in dispatch order — the runtime-observable twin of
/// the Python engine's executed action list. URL actions warn and never
/// appear here, and no-op paths (empty back stack, missing destinations)
/// are omitted, exactly like the engine's `None` returns.
#[derive(Debug, Clone, PartialEq)]
pub enum AppliedAction {
    Node {
        navigation: Navigation,
        destination_id: Option<String>,
        transition: Option<Transition>,
    },
    SetVariable {
        variable_id: String,
    },
    Conditional {
        conditional_id: String,
    },
}

/// The result of one dispatched event.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct DispatchOutcome {
    pub executed: Vec<AppliedAction>,
}

/// Where a hit node lives inside the prototype.
#[derive(Debug, Clone, Copy)]
struct NodeRef {
    frame: usize,
    hit: usize,
}

/// The data-driven interpreter over a validated [`ScenePrototype`].
///
/// Observable state mirrors the Python engine: current frame id, back
/// stack, overlays, per-instance variant selections (persistent merged with
/// transient hover), variables, content offset, warn-once warnings, and a
/// monotonically increasing frame revision — one bump per applied action.
pub struct InteractionInterpreter {
    prototype: ScenePrototype,
    frame_index: HashMap<String, usize>,
    node_index: HashMap<String, NodeRef>,
    entry_index: HashMap<String, Vec<usize>>,
    conditional_index: HashMap<String, usize>,
    current_frame_id: String,
    back_stack: Vec<String>,
    overlays: Vec<String>,
    persistent_variants: BTreeMap<String, String>,
    hover_variants: BTreeMap<String, String>,
    initial_variants: BTreeMap<String, String>,
    variables: BTreeMap<String, VariableValue>,
    content_offset: (f64, f64),
    hovered_node_id: Option<String>,
    pressed_node_id: Option<String>,
    drag_fired_for: Option<String>,
    warned: BTreeSet<String>,
    warnings: Vec<String>,
    revision: i64,
}

impl InteractionInterpreter {
    /// Build an interpreter from a prototype document, validating it first
    /// (O(n) index construction; every later lookup is O(1)).
    pub fn new(mut prototype: ScenePrototype) -> Result<Self, InteractionsError> {
        todo!("RUST-06 green commit: validate plus index construction")
    }

    /// The current frame id of the frame graph walk.
    pub fn current_frame_id(&self) -> &str {
        &self.current_frame_id
    }

    /// The navigation back stack (most recent last).
    pub fn back_stack(&self) -> &[String] {
        &self.back_stack
    }

    /// Open overlays, bottom first; only the topmost is hit-testable.
    pub fn overlays(&self) -> &[String] {
        &self.overlays
    }

    /// Per-instance variant selections: persistent overrides merged with
    /// transient hover overrides. Initial (baked) selections do not appear
    /// here — mirroring the engine's `instance_variants` property.
    pub fn instance_variants(&self) -> BTreeMap<String, String> {
        todo!("RUST-06 green commit: persistent merged with hover variants")
    }

    /// The runtime variable map.
    pub fn variables(&self) -> &BTreeMap<String, VariableValue> {
        &self.variables
    }

    /// Look up one variable's value.
    pub fn variable(&self, variable_id: &str) -> Option<&VariableValue> {
        self.variables.get(variable_id)
    }

    /// Write a variable from the host side (the engine's runtime override
    /// injection point — the Python engine's variable dict is directly
    /// mutable).
    pub fn set_variable(&mut self, variable_id: &str, value: VariableValue) {
        todo!("RUST-06 green commit: host-side variable write")
    }

    /// The frame-local content offset (retained-scroll revisions).
    pub fn content_offset(&self) -> (f64, f64) {
        self.content_offset
    }

    /// Warnings, once per kind, in first-observed order.
    pub fn warnings(&self) -> &[String] {
        &self.warnings
    }

    /// The composed frame revision: starts at 1, bumps once per applied
    /// action, so every action produces a new frame revision.
    pub fn revision(&self) -> i64 {
        self.revision
    }

    /// Dispatch one input event; returns the applied actions in order.
    pub fn dispatch(&mut self, event: InteractionEvent) -> DispatchOutcome {
        todo!("RUST-06 green commit: trigger dispatch")
    }
}
