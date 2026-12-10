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
    pub(super) prototype: ScenePrototype,
    pub(super) frame_index: HashMap<String, usize>,
    node_index: HashMap<String, NodeRef>,
    entry_index: HashMap<String, Vec<usize>>,
    conditional_index: HashMap<String, usize>,
    current_frame_id: String,
    back_stack: Vec<String>,
    overlays: Vec<String>,
    pub(super) persistent_variants: BTreeMap<String, String>,
    pub(super) hover_variants: BTreeMap<String, String>,
    pub(super) initial_variants: BTreeMap<String, String>,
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
        prototype
            .validate()
            .map_err(|err| InteractionsError::InvalidPrototype(err.to_string()))?;

        let mut frame_index: HashMap<String, usize> = HashMap::new();
        let mut node_index: HashMap<String, NodeRef> = HashMap::new();
        for (frame_pos, frame) in prototype.frames.iter().enumerate() {
            frame_index.insert(frame.id.clone(), frame_pos);
            for (hit_pos, node) in frame.hit_nodes.iter().enumerate() {
                node_index.insert(
                    node.node_id.clone(),
                    NodeRef {
                        frame: frame_pos,
                        hit: hit_pos,
                    },
                );
            }
        }
        let mut entry_index: HashMap<String, Vec<usize>> = HashMap::new();
        for (entry_pos, entry) in prototype.entries.iter().enumerate() {
            entry_index
                .entry(entry.node_id.clone())
                .or_default()
                .push(entry_pos);
        }
        let mut conditional_index: HashMap<String, usize> = HashMap::new();
        for (rule_pos, rule) in prototype.conditionals.iter().enumerate() {
            conditional_index.insert(rule.id.clone(), rule_pos);
        }
        let mut initial_variants: BTreeMap<String, String> = BTreeMap::new();
        for selection in &prototype.variant_selections {
            initial_variants.insert(selection.instance_id.clone(), selection.variant_id.clone());
        }
        let current_frame_id = prototype.start_frame_id.clone();

        Ok(Self {
            prototype,
            frame_index,
            node_index,
            entry_index,
            conditional_index,
            current_frame_id,
            back_stack: Vec::new(),
            overlays: Vec::new(),
            persistent_variants: BTreeMap::new(),
            hover_variants: BTreeMap::new(),
            initial_variants,
            variables: BTreeMap::new(),
            content_offset: (0.0, 0.0),
            hovered_node_id: None,
            pressed_node_id: None,
            drag_fired_for: None,
            warned: BTreeSet::new(),
            warnings: Vec::new(),
            revision: 1,
        })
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
        let mut merged = self.persistent_variants.clone();
        for (instance, variant) in &self.hover_variants {
            merged.insert(instance.clone(), variant.clone());
        }
        merged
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
        self.variables.insert(variable_id.to_string(), value);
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
        match event {
            InteractionEvent::PointerMove { x, y } => self.dispatch_move(x, y),
            InteractionEvent::PointerDown { x, y } => self.dispatch_down(x, y),
            InteractionEvent::PointerUp { x, y } => self.dispatch_up(x, y),
            InteractionEvent::KeyDown { key } => self.dispatch_key(key.as_deref()),
            InteractionEvent::Timeout => self.dispatch_timeout(),
        }
    }

    fn dispatch_move(&mut self, x: f64, y: f64) -> DispatchOutcome {
        let hit = self.hit_test(x, y);
        let previous = self.hovered_node_id.clone();
        let mut executed = Vec::new();
        if let Some(previous_id) = &previous {
            if Some(previous_id) != hit.as_ref() {
                executed.extend(self.fire(previous_id, TriggerKind::MouseLeave, false));
                self.hover_variants.remove(previous_id);
            }
        }
        if let Some(hit_id) = &hit {
            if Some(hit_id) != previous.as_ref() {
                executed.extend(self.fire(hit_id, TriggerKind::MouseEnter, true));
                executed.extend(self.fire(hit_id, TriggerKind::OnHover, true));
            }
        }
        self.hovered_node_id = hit.clone();
        if let (Some(pressed), Some(hit_id)) = (&self.pressed_node_id, &hit) {
            if pressed == hit_id && self.drag_fired_for.as_deref() != Some(hit_id.as_str()) {
                executed.extend(self.fire(hit_id, TriggerKind::OnDrag, false));
                self.drag_fired_for = Some(hit_id.clone());
            }
        }
        DispatchOutcome { executed }
    }

    fn dispatch_down(&mut self, x: f64, y: f64) -> DispatchOutcome {
        let hit = self.hit_test(x, y);
        self.pressed_node_id = hit.clone();
        self.drag_fired_for = None;
        match hit {
            None => DispatchOutcome::default(),
            Some(node_id) => DispatchOutcome {
                executed: self.fire(&node_id, TriggerKind::OnPress, false),
            },
        }
    }

    fn dispatch_up(&mut self, x: f64, y: f64) -> DispatchOutcome {
        let hit = self.hit_test(x, y);
        let pressed = self.pressed_node_id.take();
        self.drag_fired_for = None;
        let (Some(hit_id), Some(pressed_id)) = (hit, pressed) else {
            return DispatchOutcome::default();
        };
        if hit_id != pressed_id {
            return DispatchOutcome::default();
        }
        DispatchOutcome {
            executed: self.fire(&hit_id, TriggerKind::OnClick, false),
        }
    }

    fn dispatch_key(&mut self, key: Option<&str>) -> DispatchOutcome {
        let frame = self.current_frame_index();
        // Collect the matched (node, actions) pairs first: executing
        // mutates state, so the immutable walk must end before it.
        let mut matches: Vec<(String, Vec<PrototypeAction>)> = Vec::new();
        for node in &self.prototype.frames[frame].hit_nodes {
            if !node.visible {
                continue;
            }
            let Some(entry_positions) = self.entry_index.get(&node.node_id) else {
                continue;
            };
            for &entry_pos in entry_positions {
                let entry = &self.prototype.entries[entry_pos];
                if entry.trigger != TriggerKind::KeyDown {
                    continue;
                }
                // The engine's filter: empty key codes fire on any key
                // (including none); otherwise the key must match one.
                if !entry.key_codes.is_empty() {
                    let matched = key
                        .map(|k| entry.key_codes.iter().any(|code| code == k))
                        .unwrap_or(false);
                    if !matched {
                        continue;
                    }
                }
                matches.push((node.node_id.clone(), entry.actions.clone()));
            }
        }
        let mut executed = Vec::new();
        for (node_id, actions) in matches {
            for action in actions {
                if let Some(applied) = self.execute(action, &node_id, false) {
                    self.revision += 1;
                    executed.push(applied);
                }
            }
        }
        DispatchOutcome { executed }
    }

    fn dispatch_timeout(&mut self) -> DispatchOutcome {
        let frame = self.current_frame_index();
        // Collect only the node ids whose entries carry a timer trigger —
        // one O(n) scan with O(1) entry lookups, no id clones for the
        // rest. Transcribed quirk: the engine's timeout walk checks
        // interactions but not visibility, so hidden nodes' timer entries
        // fire.
        let firing: Vec<String> = self.prototype.frames[frame]
            .hit_nodes
            .iter()
            .filter(|node| {
                self.entry_index
                    .get(&node.node_id)
                    .is_some_and(|entry_positions| {
                        entry_positions.iter().any(|&entry_pos| {
                            self.prototype.entries[entry_pos].trigger == TriggerKind::AfterTimeout
                        })
                    })
            })
            .map(|node| node.node_id.clone())
            .collect();
        let mut executed = Vec::new();
        for node_id in firing {
            executed.extend(self.fire(&node_id, TriggerKind::AfterTimeout, false));
        }
        DispatchOutcome { executed }
    }

    /// Fire one trigger on one node: every matching entry's actions, in
    /// entry order. `transient` routes variant flips into the hover map.
    fn fire(&mut self, node_id: &str, trigger: TriggerKind, transient: bool) -> Vec<AppliedAction> {
        let Some(entry_positions) = self.entry_index.get(node_id).cloned() else {
            return Vec::new();
        };
        let mut executed = Vec::new();
        for entry_pos in entry_positions {
            let actions = if self.prototype.entries[entry_pos].trigger == trigger {
                self.prototype.entries[entry_pos].actions.clone()
            } else {
                Vec::new()
            };
            for action in actions {
                if let Some(applied) = self.execute(action, node_id, transient) {
                    self.revision += 1;
                    executed.push(applied);
                }
            }
        }
        executed
    }

    fn execute(
        &mut self,
        action: PrototypeAction,
        source_node_id: &str,
        transient: bool,
    ) -> Option<AppliedAction> {
        match action {
            PrototypeAction::Node {
                navigation,
                destination_id,
                transition,
            } => self.execute_node(
                navigation,
                destination_id,
                transition,
                source_node_id,
                transient,
            ),
            PrototypeAction::SetVariable { variable_id, value } => {
                self.variables.insert(variable_id.clone(), value);
                Some(AppliedAction::SetVariable { variable_id })
            }
            PrototypeAction::Conditional { conditional_id } => {
                // The engine resolves branch actions at parse; the scene
                // interpreter resolves the table at dispatch. A missing
                // rule is the engine's unresolved-conditional no-op: no
                // expression (truthy) over empty branches.
                let branch: Vec<PrototypeAction> = self
                    .conditional_index
                    .get(&conditional_id)
                    .map(|&rule_pos| {
                        let rule = &self.prototype.conditionals[rule_pos];
                        let truthy = match &rule.expression_variable_id {
                            None => true,
                            Some(expression) => self
                                .variables
                                .get(expression)
                                .map(VariableValue::is_truthy)
                                .unwrap_or(false),
                        };
                        if truthy {
                            rule.then_actions.clone()
                        } else {
                            rule.else_actions.clone()
                        }
                    })
                    .unwrap_or_default();
                // Inner results are discarded, exactly like the engine:
                // the conditional reports itself as the executed action.
                for branch_action in branch {
                    self.execute(branch_action, source_node_id, transient);
                }
                Some(AppliedAction::Conditional { conditional_id })
            }
            PrototypeAction::Url { .. } => {
                self.warn_once("URL");
                None
            }
        }
    }

    fn execute_node(
        &mut self,
        navigation: Navigation,
        destination_id: Option<String>,
        transition: Option<Transition>,
        source_node_id: &str,
        transient: bool,
    ) -> Option<AppliedAction> {
        match navigation {
            Navigation::Navigate => {
                let Some(destination) = destination_id else {
                    self.warn_once("NAVIGATE_WITHOUT_DESTINATION");
                    return None;
                };
                self.back_stack.push(self.current_frame_id.clone());
                self.current_frame_id = destination.clone();
                self.overlays.clear();
                self.content_offset = (0.0, 0.0);
                Some(AppliedAction::Node {
                    navigation: Navigation::Navigate,
                    destination_id: Some(destination),
                    transition,
                })
            }
            Navigation::Overlay => {
                let Some(destination) = destination_id else {
                    self.warn_once("OVERLAY_WITHOUT_DESTINATION");
                    return None;
                };
                self.overlays.push(destination.clone());
                Some(AppliedAction::Node {
                    navigation: Navigation::Overlay,
                    destination_id: Some(destination),
                    transition,
                })
            }
            Navigation::Back => {
                let previous = self.back_stack.pop()?;
                self.current_frame_id = previous;
                self.overlays.clear();
                Some(AppliedAction::Node {
                    navigation: Navigation::Back,
                    destination_id,
                    transition,
                })
            }
            Navigation::CloseOverlay => {
                self.overlays.pop()?;
                Some(AppliedAction::Node {
                    navigation: Navigation::CloseOverlay,
                    destination_id,
                    transition,
                })
            }
            Navigation::Swap => {
                let Some(destination) = destination_id else {
                    self.warn_once("SWAP_WITHOUT_DESTINATION");
                    return None;
                };
                self.current_frame_id = destination.clone();
                self.overlays.clear();
                Some(AppliedAction::Node {
                    navigation: Navigation::Swap,
                    destination_id: Some(destination),
                    transition,
                })
            }
            Navigation::ScrollTo => {
                if let Some(destination) = &destination_id {
                    if let Some((target_x, target_y)) = self.target_position(destination) {
                        let (frame_x, frame_y) = {
                            let frame = &self.prototype.frames[self.current_frame_index()];
                            (frame.x, frame.y)
                        };
                        self.content_offset = (target_x - frame_x, target_y - frame_y);
                    }
                }
                Some(AppliedAction::Node {
                    navigation: Navigation::ScrollTo,
                    destination_id,
                    transition,
                })
            }
            Navigation::ChangeTo => {
                let Some(instance) = self.instance_of(source_node_id) else {
                    self.warn_once("CHANGE_TO_WITHOUT_INSTANCE");
                    return None;
                };
                let Some(destination) = destination_id else {
                    self.warn_once("CHANGE_TO_WITHOUT_INSTANCE");
                    return None;
                };
                let target = if transient {
                    &mut self.hover_variants
                } else {
                    &mut self.persistent_variants
                };
                target.insert(instance, destination.clone());
                Some(AppliedAction::Node {
                    navigation: Navigation::ChangeTo,
                    destination_id: Some(destination),
                    transition,
                })
            }
            Navigation::Other(raw) => {
                self.warn_once(format!("UNSUPPORTED_NAVIGATION:{raw}"));
                None
            }
        }
    }

    /// The containing instance of a node, resolved within the current frame
    /// only — the engine walks the current frame's tree, so nodes from
    /// other frames resolve to none.
    fn instance_of(&self, node_id: &str) -> Option<String> {
        let node_ref = self.node_index.get(node_id)?;
        if node_ref.frame != self.current_frame_index() {
            return None;
        }
        let node = &self.prototype.frames[node_ref.frame].hit_nodes[node_ref.hit];
        node.instance_id.clone()
    }

    /// A scroll target's canvas position: any hit node or frame by id,
    /// mirroring the engine's document-wide `find_by_id`.
    fn target_position(&self, id: &str) -> Option<(f64, f64)> {
        if let Some(node_ref) = self.node_index.get(id) {
            let node = &self.prototype.frames[node_ref.frame].hit_nodes[node_ref.hit];
            return Some((node.x, node.y));
        }
        self.frame_index.get(id).map(|&frame_pos| {
            let frame = &self.prototype.frames[frame_pos];
            (frame.x, frame.y)
        })
    }

    /// Deepest-visible-interactive-node hit-testing, one O(n) pass over the
    /// baked z-ordered hit list. Event points arrive in frame-relative
    /// scene space. With an overlay open, overlay hit boxes stay in canvas
    /// space, so the point is translated back by the current frame's origin
    /// (the engine's post-fix-round contract); only the topmost overlay is
    /// hit-testable and the base screen stays shielded until it closes.
    fn hit_test(&self, x: f64, y: f64) -> Option<String> {
        let frame = &self.prototype.frames[self.current_frame_index()];
        if let Some(topmost) = self.overlays.last() {
            let overlay = &self.prototype.frames[self.frame_index[topmost]];
            return self.hit_frame(overlay, x + frame.x, y + frame.y, false);
        }
        self.hit_frame(frame, x, y, true)
    }

    fn hit_frame(
        &self,
        frame: &luvatrix_scene::PrototypeFrame,
        x: f64,
        y: f64,
        normalize: bool,
    ) -> Option<String> {
        let (origin_x, origin_y) = if normalize {
            (frame.x, frame.y)
        } else {
            (0.0, 0.0)
        };
        let mut best: Option<&luvatrix_scene::HitNode> = None;
        for node in &frame.hit_nodes {
            // The engine's `consider`: invisible nodes and nodes without
            // interaction entries are not hit-testable.
            if !node.visible || !self.entry_index.contains_key(&node.node_id) {
                continue;
            }
            let local_x = node.x - origin_x;
            let local_y = node.y - origin_y;
            if local_x <= x
                && x <= local_x + node.width
                && local_y <= y
                && y <= local_y + node.height
            {
                // Baked z/emission order: the last containing node wins.
                best = Some(node);
            }
        }
        best.map(|node| node.node_id.clone())
    }

    pub(super) fn current_frame_index(&self) -> usize {
        self.frame_index[&self.current_frame_id]
    }

    fn warn_once(&mut self, kind: impl Into<String>) {
        let kind = kind.into();
        if self.warned.insert(kind.clone()) {
            self.warnings.push(kind);
        }
    }
}
