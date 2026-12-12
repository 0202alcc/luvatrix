//! The prototype document: the frame graph, hit-test metadata, variant
//! node groups, and the state-machine tables the runtime interpreter
//! replays.

use crate::document::SCENE_FORMAT_VERSION;
use crate::error::{validation_error, SceneError};
use crate::node::{finite, SceneNode};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

use super::entry::{ConditionalRule, InteractionEntry, Navigation, PrototypeAction, TriggerKind};

/// The baked hit-test metadata for one interactive node, in canvas
/// coordinates (the Figma `absoluteBoundingBox` space).
///
/// Entries attach to `node_id`; `instance_id` pre-resolves the containing
/// component instance for variant flips (the engine walks the tree at
/// runtime — scene v0 bakes the answer). A node that *is* the instance
/// carries its own id as `instance_id`.
///
/// `hit_nodes` must be baked in paint order (parents before children,
/// ascending z): the interpreter picks the last containing node, which
/// matches the engine's deepest-node rule for paint-ordered trees.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HitNode {
    pub node_id: String,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    #[serde(default = "visible_by_default")]
    pub visible: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub instance_id: Option<String>,
    #[serde(default)]
    pub z_index: i64,
}

fn visible_by_default() -> bool {
    true
}

/// One variant node group: the frame content painted for a given
/// (instance, variant) selection. Variant-managed content lives only in
/// these groups; a frame paints the group matching each instance's current
/// selection and nothing else for that instance.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FrameVariant {
    pub instance_id: String,
    pub variant_id: String,
    pub nodes: Vec<SceneNode>,
}

/// One screen frame of the prototype: canvas box, name, baked scene content,
/// hit-test metadata, and the variant groups the frame can swap in.
///
/// `base_nodes` and variant-group nodes are frame-local scene content, the
/// same space `SceneFrame` nodes live in.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PrototypeFrame {
    pub id: String,
    pub name: String,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub hit_nodes: Vec<HitNode>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub base_nodes: Vec<SceneNode>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub variants: Vec<FrameVariant>,
}

/// The initial per-instance variant selection — the state-machine's baked
/// equivalent of a Figma instance's `componentId`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct VariantSelection {
    pub instance_id: String,
    pub variant_id: String,
}

/// The prototype state-machine document: the frame graph, interaction
/// entries, conditional bindings, and initial variant selections.
///
/// Wire shape: `{"version": 0, "start_frame_id": ..., "frames": [...],
/// "entries": [...], "conditionals": [...], "variant_selections": [...]}`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ScenePrototype {
    pub version: u8,
    pub start_frame_id: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub frames: Vec<PrototypeFrame>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub entries: Vec<InteractionEntry>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub conditionals: Vec<ConditionalRule>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub variant_selections: Vec<VariantSelection>,
    /// Parse-time warnings (dropped unknown trigger kinds / action types,
    /// legacy spellings, unresolved conditionals). Not serialized; parsing
    /// regenerates them deterministically.
    #[serde(skip)]
    pub warnings: Vec<String>,
}

// ── tolerant raw layer ─────────────────────────────────────────────────────
//
// Mirrors the Python parser's tolerance split: malformed structure is a hard
// error, unknown trigger kinds and action types are warnings plus drops.
// The raw layer captures strings and untyped action payloads first; the
// typed conversion then only sees the known vocabulary.

#[derive(Deserialize)]
struct RawPrototype {
    version: u8,
    start_frame_id: String,
    #[serde(default)]
    frames: Vec<PrototypeFrame>,
    #[serde(default)]
    entries: Vec<RawEntry>,
    #[serde(default)]
    conditionals: Vec<RawConditional>,
    #[serde(default)]
    variant_selections: Vec<VariantSelection>,
}

#[derive(Deserialize)]
struct RawEntry {
    node_id: String,
    trigger: String,
    #[serde(default)]
    key_codes: Vec<String>,
    #[serde(default)]
    actions: Vec<serde_json::Value>,
}

#[derive(Deserialize)]
struct RawConditional {
    id: String,
    #[serde(default)]
    expression_variable_id: Option<String>,
    #[serde(default)]
    then_actions: Vec<serde_json::Value>,
    #[serde(default)]
    else_actions: Vec<serde_json::Value>,
}

impl ScenePrototype {
    /// Parse and validate a prototype document from JSON.
    ///
    /// Unknown trigger kinds and unknown action types are dropped with a
    /// warning recorded on `warnings` (the engine parses them tolerantly but
    /// can never fire them); malformed structure is rejected.
    pub fn from_json_str(text: &str) -> Result<ScenePrototype, SceneError> {
        let raw: RawPrototype = serde_json::from_str(text)?;
        let mut warnings: Vec<String> = Vec::new();

        let mut entries: Vec<InteractionEntry> = Vec::new();
        for raw_entry in raw.entries {
            match trigger_kind_from_wire(&raw_entry.trigger) {
                Some(trigger) => {
                    let actions = convert_actions(&raw_entry.actions, &mut warnings)?;
                    entries.push(InteractionEntry {
                        node_id: raw_entry.node_id,
                        trigger,
                        key_codes: raw_entry.key_codes,
                        actions,
                    });
                }
                None => warnings.push(format!(
                    "unsupported interaction trigger type `{}` (dropped; runtime no-op)",
                    raw_entry.trigger
                )),
            }
        }

        let mut conditionals: Vec<ConditionalRule> = Vec::new();
        for raw_rule in raw.conditionals {
            let then_actions = convert_actions(&raw_rule.then_actions, &mut warnings)?;
            let else_actions = convert_actions(&raw_rule.else_actions, &mut warnings)?;
            conditionals.push(ConditionalRule {
                id: raw_rule.id,
                expression_variable_id: raw_rule.expression_variable_id,
                then_actions,
                else_actions,
            });
        }

        // Mirror the engine's parse-time unresolved-conditional warning:
        // the action stays, dispatch resolves it to empty branches.
        let known: BTreeSet<String> = conditionals.iter().map(|rule| rule.id.clone()).collect();
        for entry in &entries {
            warn_unresolved_conditionals(&entry.actions, &known, &mut warnings);
        }
        for rule in &conditionals {
            warn_unresolved_conditionals(&rule.then_actions, &known, &mut warnings);
            warn_unresolved_conditionals(&rule.else_actions, &known, &mut warnings);
        }

        let mut prototype = ScenePrototype {
            version: raw.version,
            start_frame_id: raw.start_frame_id,
            frames: raw.frames,
            entries,
            conditionals,
            variant_selections: raw.variant_selections,
            warnings,
        };
        prototype.validate()?;
        Ok(prototype)
    }

    /// Validate in place: version gate, frame graph integrity, unique ids,
    /// cross-references, and per-frame hit-node canonical ordering.
    pub fn validate(&mut self) -> Result<(), SceneError> {
        if self.version != SCENE_FORMAT_VERSION {
            return Err(validation_error(format!(
                "unsupported scene prototype format version: {} (expected {})",
                self.version, SCENE_FORMAT_VERSION
            )));
        }
        if self.start_frame_id.is_empty() {
            return Err(validation_error(
                "start_frame_id must be a non-empty string",
            ));
        }

        let mut frame_ids: BTreeSet<String> = BTreeSet::new();
        let mut node_ids: BTreeSet<String> = BTreeSet::new();
        let mut node_instance: BTreeMap<String, String> = BTreeMap::new();
        for frame in &mut self.frames {
            if frame.id.is_empty() {
                return Err(validation_error("frame id must be a non-empty string"));
            }
            if !frame_ids.insert(frame.id.clone()) {
                return Err(validation_error(format!(
                    "duplicate frame id `{}`",
                    frame.id
                )));
            }
            finite(frame.x, "frame x")?;
            finite(frame.y, "frame y")?;
            let width = finite(frame.width, "frame width")?;
            let height = finite(frame.height, "frame height")?;
            if width <= 0.0 {
                return Err(validation_error(format!(
                    "frame `{}` width must be > 0",
                    frame.id
                )));
            }
            if height <= 0.0 {
                return Err(validation_error(format!(
                    "frame `{}` height must be > 0",
                    frame.id
                )));
            }
            if width.round() < 1.0 || height.round() < 1.0 {
                return Err(validation_error(format!(
                    "frame `{}` size rounds below the 1px SceneFrame minimum",
                    frame.id
                )));
            }

            for node in &mut frame.hit_nodes {
                if node.node_id.is_empty() {
                    return Err(validation_error("hit node id must be a non-empty string"));
                }
                finite(node.x, "hit node x")?;
                finite(node.y, "hit node y")?;
                let node_width = finite(node.width, "hit node width")?;
                let node_height = finite(node.height, "hit node height")?;
                if node_width < 0.0 || node_height < 0.0 {
                    return Err(validation_error(format!(
                        "hit node `{}` width and height must be >= 0",
                        node.node_id
                    )));
                }
                if let Some(instance) = &node.instance_id {
                    if instance.is_empty() {
                        return Err(validation_error(format!(
                            "hit node `{}` instance_id must be a non-empty string when present",
                            node.node_id
                        )));
                    }
                    node_instance.insert(node.node_id.clone(), instance.clone());
                }
                if !node_ids.insert(node.node_id.clone()) {
                    return Err(validation_error(format!(
                        "duplicate hit node id `{}`",
                        node.node_id
                    )));
                }
            }
            // Canonical paint order: stable z sort (the interpreter picks
            // the last containing node, matching the engine's deepest rule
            // for paint-ordered bakes).
            frame.hit_nodes.sort_by_key(|node| node.z_index);

            for node in &mut frame.base_nodes {
                node.validate()?;
            }
            let mut variant_pairs: BTreeSet<(String, String)> = BTreeSet::new();
            for variant in &mut frame.variants {
                if variant.instance_id.is_empty() {
                    return Err(validation_error(
                        "variant instance_id must be a non-empty string",
                    ));
                }
                if variant.variant_id.is_empty() {
                    return Err(validation_error(
                        "variant variant_id must be a non-empty string",
                    ));
                }
                if !variant_pairs.insert((variant.instance_id.clone(), variant.variant_id.clone()))
                {
                    return Err(validation_error(format!(
                        "duplicate variant group `{}` for instance `{}`",
                        variant.variant_id, variant.instance_id
                    )));
                }
                for node in &mut variant.nodes {
                    node.validate()?;
                }
            }
        }
        if !frame_ids.contains(&self.start_frame_id) {
            return Err(validation_error(format!(
                "start_frame_id `{}` does not match any frame",
                self.start_frame_id
            )));
        }

        for entry in &self.entries {
            if entry.node_id.is_empty() {
                return Err(validation_error(
                    "interaction entry node_id must be a non-empty string",
                ));
            }
            if !node_ids.contains(&entry.node_id) {
                return Err(validation_error(format!(
                    "interaction entry references unknown node_id `{}`",
                    entry.node_id
                )));
            }
            for action in &entry.actions {
                action.validate()?;
                validate_destinations(action, &frame_ids)?;
            }
        }

        let mut conditional_ids: BTreeSet<String> = BTreeSet::new();
        for rule in &self.conditionals {
            if rule.id.is_empty() {
                return Err(validation_error(
                    "conditional id must be a non-empty string",
                ));
            }
            if !conditional_ids.insert(rule.id.clone()) {
                return Err(validation_error(format!(
                    "duplicate conditional id `{}`",
                    rule.id
                )));
            }
            for action in rule.then_actions.iter().chain(rule.else_actions.iter()) {
                action.validate()?;
                validate_destinations(action, &frame_ids)?;
            }
        }

        // Initial variant selections: one per instance, and every frame
        // referencing the instance must carry the selected group (the
        // runtime paints groups only).
        let mut selected_instances: BTreeSet<String> = BTreeSet::new();
        for selection in &self.variant_selections {
            if selection.instance_id.is_empty() {
                return Err(validation_error(
                    "variant selection instance_id must be a non-empty string",
                ));
            }
            if selection.variant_id.is_empty() {
                return Err(validation_error(
                    "variant selection variant_id must be a non-empty string",
                ));
            }
            if !selected_instances.insert(selection.instance_id.clone()) {
                return Err(validation_error(format!(
                    "duplicate variant selection for instance `{}`",
                    selection.instance_id
                )));
            }
            require_variant_group(self, &selection.instance_id, &selection.variant_id)?;
        }

        // Change-to destinations: every frame containing the source node's
        // instance must carry the target group, or the flip would blank the
        // instance there. Entries whose node carries no instance stay
        // runtime warnings (the engine's CHANGE_TO_WITHOUT_INSTANCE path).
        for entry in &self.entries {
            let Some(instance) = node_instance.get(&entry.node_id) else {
                continue;
            };
            for action in &entry.actions {
                if let PrototypeAction::Node {
                    navigation: Navigation::ChangeTo,
                    destination_id: Some(destination),
                    ..
                } = action
                {
                    require_variant_group(self, instance, destination)?;
                }
            }
        }

        Ok(())
    }

    /// Serialize to the canonical pretty JSON (field order fixed by the
    /// struct declarations; parsing is idempotent under it).
    pub fn to_json_pretty(&self) -> String {
        serde_json::to_string_pretty(self).expect("scene prototype serialization is infallible")
    }
}

/// Does any hit node or variant group in this frame reference the instance?
fn frame_references_instance(frame: &PrototypeFrame, instance_id: &str) -> bool {
    frame
        .hit_nodes
        .iter()
        .any(|node| node.instance_id.as_deref() == Some(instance_id))
        || frame
            .variants
            .iter()
            .any(|variant| variant.instance_id == instance_id)
}

/// Is the (instance, variant) group baked into this frame?
fn frame_has_variant_group(frame: &PrototypeFrame, instance_id: &str, variant_id: &str) -> bool {
    frame
        .variants
        .iter()
        .any(|variant| variant.instance_id == instance_id && variant.variant_id == variant_id)
}

fn require_variant_group(
    prototype: &ScenePrototype,
    instance_id: &str,
    variant_id: &str,
) -> Result<(), SceneError> {
    for frame in &prototype.frames {
        if frame_references_instance(frame, instance_id)
            && !frame_has_variant_group(frame, instance_id, variant_id)
        {
            return Err(validation_error(format!(
                "frame `{}` lacks variant group `{}` for instance `{}`",
                frame.id, variant_id, instance_id
            )));
        }
    }
    Ok(())
}

/// Navigation destinations the interpreter uses as frame ids must name an
/// existing frame, or the first dispatch after the jump would panic the
/// frame lookup — a crash reachable from untrusted prototype JSON.
/// `scroll_to` stays a runtime no-op on a miss (engine parity, covered by
/// a golden), and `back`/`close_overlay` ignore their destination, so
/// neither is checked here.
fn validate_destinations(
    action: &PrototypeAction,
    frame_ids: &BTreeSet<String>,
) -> Result<(), SceneError> {
    if let PrototypeAction::Node {
        navigation: Navigation::Navigate | Navigation::Overlay | Navigation::Swap,
        destination_id: Some(destination),
        ..
    } = action
    {
        if !frame_ids.contains(destination) {
            return Err(validation_error(format!(
                "node action destination `{destination}` does not match any frame"
            )));
        }
    }
    Ok(())
}

fn trigger_kind_from_wire(value: &str) -> Option<TriggerKind> {
    match value {
        "on_click" => Some(TriggerKind::OnClick),
        "on_hover" => Some(TriggerKind::OnHover),
        "on_press" => Some(TriggerKind::OnPress),
        "on_drag" => Some(TriggerKind::OnDrag),
        "mouse_enter" => Some(TriggerKind::MouseEnter),
        "mouse_leave" => Some(TriggerKind::MouseLeave),
        "key_down" => Some(TriggerKind::KeyDown),
        "after_timeout" => Some(TriggerKind::AfterTimeout),
        _ => None,
    }
}

/// Convert raw action JSON into typed actions, dropping unknown action
/// types with a warning (the engine's parser drops them too; its runtime
/// never executes anything unknown).
fn convert_actions(
    values: &[serde_json::Value],
    warnings: &mut Vec<String>,
) -> Result<Vec<PrototypeAction>, SceneError> {
    let mut actions: Vec<PrototypeAction> = Vec::new();
    for value in values {
        let action_type = value.get("type").and_then(|tag| tag.as_str()).unwrap_or("");
        if action_type == "open_url" {
            warnings.push("legacy `open_url` action parsed as `url`".to_string());
        }
        match action_type {
            "node" | "set_variable" | "conditional" | "url" | "open_url" => {
                let action: PrototypeAction =
                    serde_json::from_value(value.clone()).map_err(SceneError::from)?;
                actions.push(action);
            }
            other => warnings.push(format!(
                "unsupported interaction action type `{other}` (dropped)"
            )),
        }
    }
    Ok(actions)
}

fn warn_unresolved_conditionals(
    actions: &[PrototypeAction],
    known: &BTreeSet<String>,
    warnings: &mut Vec<String>,
) {
    for action in actions {
        if let PrototypeAction::Conditional { conditional_id } = action {
            if !known.contains(conditional_id) {
                warnings.push(format!(
                    "unresolved conditional `{conditional_id}` (dispatch no-ops)"
                ));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::entry::{
        InteractionEntry, Navigation, PrototypeAction, Transition, TriggerKind, VariableValue,
    };
    use super::super::prototype::{HitNode, PrototypeFrame, ScenePrototype, VariantSelection};
    use crate::error::SceneError;
    use serde_json::json;

    fn parse_ok(text: &str) -> ScenePrototype {
        ScenePrototype::from_json_str(text)
            .unwrap_or_else(|err| panic!("expected valid prototype: {err}"))
    }

    fn parse_err(text: &str) -> SceneError {
        ScenePrototype::from_json_str(text)
            .expect_err("expected the malformed prototype to be rejected")
    }

    fn assert_validation_message(err: &SceneError, expected: &str) {
        let SceneError::Validation(message) = err else {
            panic!("expected a validation error, got a parse error: {err}");
        };
        assert!(
            message.contains(expected),
            "expected message containing {expected:?}, got {message:?}"
        );
    }

    fn home_frame_json() -> serde_json::Value {
        json!({
            "id": "9000:1",
            "name": "Home",
            "x": 0.0,
            "y": 0.0,
            "width": 480.0,
            "height": 360.0,
            "hit_nodes": [
                {
                    "node_id": "9000:3",
                    "x": 20.0,
                    "y": 100.0,
                    "width": 100.0,
                    "height": 40.0,
                    "z_index": 3,
                },
                {
                    "node_id": "9000:2",
                    "x": 20.0,
                    "y": 20.0,
                    "width": 662.0,
                    "height": 56.0,
                    "instance_id": "9000:2",
                    "z_index": 2,
                },
            ],
            "base_nodes": [
                {"type": "rect", "x": 0.0, "y": 0.0, "width": 480.0, "height": 360.0,
                 "color_rgba": [250, 250, 249, 255], "z_index": 0},
            ],
            "variants": [
                {"instance_id": "9000:2", "variant_id": "2:35787",
                 "nodes": [{"type": "rounded_rect", "x": 20.0, "y": 20.0, "width": 662.0,
                            "height": 56.0, "radius": 8.0, "color_rgba": [255, 255, 255, 255],
                            "z_index": 1}]},
                {"instance_id": "9000:2", "variant_id": "2:35793",
                 "nodes": [{"type": "rounded_rect", "x": 20.0, "y": 20.0, "width": 662.0,
                            "height": 56.0, "radius": 8.0, "color_rgba": [241, 241, 234, 255],
                            "z_index": 1}]},
            ],
        })
    }

    fn detail_frame_json() -> serde_json::Value {
        json!({
            "id": "9000:9",
            "name": "Detail",
            "x": 0.0,
            "y": 0.0,
            "width": 480.0,
            "height": 360.0,
        })
    }

    fn prototype_json() -> String {
        json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json(), detail_frame_json()],
            "entries": [
                {
                    "node_id": "9000:3",
                    "trigger": "on_click",
                    "actions": [
                        {"type": "node", "navigation": "navigate", "destination_id": "9000:9",
                         "transition": {"easing": "smart_animate", "duration_ms": 300.0}},
                        {"type": "set_variable", "variable_id": "VariableID:abc123/10064:1",
                         "value": true},
                        {"type": "conditional", "conditional_id": "c1"},
                    ],
                },
                {
                    "node_id": "9000:2",
                    "trigger": "on_hover",
                    "actions": [{"type": "node", "navigation": "change_to",
                                 "destination_id": "2:35793"}],
                },
            ],
            "conditionals": [
                {
                    "id": "c1",
                    "expression_variable_id": "VariableID:abc123/10064:1",
                    "then_actions": [{"type": "set_variable",
                                      "variable_id": "VariableID:abc123/10064:2",
                                      "value": "then"}],
                    "else_actions": [{"type": "set_variable",
                                      "variable_id": "VariableID:abc123/10064:2",
                                      "value": "else"}],
                },
            ],
            "variant_selections": [{"instance_id": "9000:2", "variant_id": "2:35787"}],
        })
        .to_string()
    }

    // ── tolerance: unknown vocabulary warns and drops ─────────────────────

    #[test]
    fn unknown_trigger_kind_is_dropped_with_warning() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "teleport",
                 "actions": [{"type": "node", "navigation": "navigate",
                              "destination_id": "9000:1"}]},
                {"node_id": "9000:3", "trigger": "on_click", "actions": []},
            ],
        })
        .to_string();
        let prototype = parse_ok(&text);
        assert!(
            prototype
                .warnings
                .iter()
                .any(|warning| warning.contains("teleport")),
            "expected a parse warning naming the unknown trigger, got {:?}",
            prototype.warnings
        );
        // The teleport entry never reaches the runtime tables; the known
        // trigger survives.
        assert_eq!(prototype.entries.len(), 1);
        assert_eq!(prototype.entries[0].trigger.as_str(), "on_click");
    }

    #[test]
    fn unknown_action_type_is_dropped_with_warning() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "explode", "target": "9000:1"},
                    {"type": "conditional", "conditional_id": "c1"},
                ]},
            ],
        })
        .to_string();
        let prototype = parse_ok(&text);
        assert!(
            prototype
                .warnings
                .iter()
                .any(|warning| warning.contains("explode")),
            "expected a parse warning naming the unknown action type, got {:?}",
            prototype.warnings
        );
        assert_eq!(prototype.entries[0].actions.len(), 1);
        assert_eq!(
            prototype.entries[0].actions[0],
            PrototypeAction::Conditional {
                conditional_id: "c1".to_string()
            }
        );
    }

    #[test]
    fn legacy_open_url_alias_parses_as_url_with_warning() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_hover", "actions": [
                    {"type": "open_url", "url": "https://example.test"},
                ]},
            ],
        })
        .to_string();
        let prototype = parse_ok(&text);
        assert!(
            prototype
                .warnings
                .iter()
                .any(|warning| warning.contains("open_url")),
            "expected a legacy spelling warning, got {:?}",
            prototype.warnings
        );
        assert_eq!(
            prototype.entries[0].actions[0],
            PrototypeAction::Url {
                url: "https://example.test".to_string()
            }
        );
    }

    #[test]
    fn unresolved_conditional_reference_warns_but_keeps_the_action() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "conditional", "conditional_id": "missing"},
                ]},
            ],
        })
        .to_string();
        let prototype = parse_ok(&text);
        assert!(
            prototype
                .warnings
                .iter()
                .any(|warning| warning.contains("missing")),
            "expected an unresolved conditional warning, got {:?}",
            prototype.warnings
        );
        // The engine keeps the action; dispatch resolves it to empty
        // branches and no-ops.
        assert_eq!(prototype.entries[0].actions.len(), 1);
    }

    // ── structure and round-trip ──────────────────────────────────────────

    #[test]
    fn prototype_parses_with_expected_structure() {
        let prototype = parse_ok(&prototype_json());
        assert_eq!(prototype.version, 0);
        assert_eq!(prototype.start_frame_id, "9000:1");
        assert_eq!(prototype.frames.len(), 2);
        assert_eq!(prototype.frames[0].hit_nodes.len(), 2);
        assert_eq!(prototype.frames[0].variants.len(), 2);
        assert_eq!(prototype.entries.len(), 2);
        assert_eq!(prototype.conditionals.len(), 1);
        assert_eq!(
            prototype.variant_selections,
            vec![VariantSelection {
                instance_id: "9000:2".to_string(),
                variant_id: "2:35787".to_string()
            }]
        );
        assert!(prototype.warnings.is_empty());
    }

    #[test]
    fn hit_nodes_are_canonicalized_into_z_order() {
        // Emitted out of order (z 3 before z 2): validate sorts stably.
        let prototype = parse_ok(&prototype_json());
        let z: Vec<i64> = prototype.frames[0]
            .hit_nodes
            .iter()
            .map(|node| node.z_index)
            .collect();
        assert_eq!(z, vec![2, 3], "hit nodes must be sorted by z_index");
        assert_eq!(prototype.frames[0].hit_nodes[0].node_id, "9000:2");
    }

    #[test]
    fn serialize_parse_serialize_is_idempotent() {
        let first = parse_ok(&prototype_json());
        let emitted = first.to_json_pretty();
        let second = parse_ok(&emitted);
        assert_eq!(
            second.to_json_pretty(),
            emitted,
            "serialization must be stable across re-parses"
        );
    }

    #[test]
    fn round_trip_preserves_transitions_and_variable_values() {
        let prototype = parse_ok(&prototype_json());
        let PrototypeAction::Node {
            navigation,
            destination_id,
            transition,
        } = &prototype.entries[0].actions[0]
        else {
            panic!("expected a node action first");
        };
        assert_eq!(navigation, &Navigation::Navigate);
        assert_eq!(destination_id.as_deref(), Some("9000:9"));
        assert_eq!(
            transition.as_ref(),
            Some(&Transition {
                easing: "smart_animate".to_string(),
                duration_ms: 300.0,
            })
        );
        let PrototypeAction::SetVariable { variable_id, value } = &prototype.entries[0].actions[1]
        else {
            panic!("expected a set_variable action second");
        };
        assert_eq!(variable_id, "VariableID:abc123/10064:1");
        assert_eq!(value, &VariableValue::Bool(true));
        let conditional = &prototype.conditionals[0];
        assert_eq!(
            conditional.expression_variable_id.as_deref(),
            Some("VariableID:abc123/10064:1")
        );
        assert_eq!(
            conditional.then_actions[0],
            PrototypeAction::SetVariable {
                variable_id: "VariableID:abc123/10064:2".to_string(),
                value: VariableValue::String("then".to_string()),
            }
        );
    }

    #[test]
    fn scalar_variable_values_round_trip_and_carry_python_truthiness() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "set_variable", "variable_id": "a", "value": null},
                    {"type": "set_variable", "variable_id": "b", "value": false},
                    {"type": "set_variable", "variable_id": "c", "value": 0.0},
                    {"type": "set_variable", "variable_id": "d", "value": 1.5},
                    {"type": "set_variable", "variable_id": "e", "value": ""},
                    {"type": "set_variable", "variable_id": "f", "value": "then"},
                ]},
            ],
        })
        .to_string();
        let prototype = parse_ok(&text);
        let values: Vec<&VariableValue> = prototype.entries[0]
            .actions
            .iter()
            .map(|action| match action {
                PrototypeAction::SetVariable { value, .. } => value,
                other => panic!("expected set_variable, got {other:?}"),
            })
            .collect();
        assert_eq!(
            values,
            vec![
                &VariableValue::Null,
                &VariableValue::Bool(false),
                &VariableValue::Number(0.0),
                &VariableValue::Number(1.5),
                &VariableValue::String(String::new()),
                &VariableValue::String("then".to_string()),
            ]
        );
        // Python bool(): null/false/0/"" falsy; non-zero numbers and
        // non-empty strings truthy.
        assert!(!values[0].is_truthy());
        assert!(!values[1].is_truthy());
        assert!(!values[2].is_truthy());
        assert!(values[3].is_truthy());
        assert!(!values[4].is_truthy());
        assert!(values[5].is_truthy());
        // Python bool(nan) is True; programmatic NaN values stay truthy.
        assert!(VariableValue::Number(f64::NAN).is_truthy());
        assert!(!VariableValue::Number(-0.0).is_truthy());
    }

    #[test]
    fn navigation_round_trips_and_tolerates_unknown_kinds() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json(), detail_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "node", "navigation": "navigate", "destination_id": "9000:9"},
                    {"type": "node", "navigation": "close"},
                    {"type": "node", "navigation": "moon_walk"},
                ]},
            ],
        })
        .to_string();
        let prototype = parse_ok(&text);
        let actions = &prototype.entries[0].actions;
        assert_eq!(
            actions[0],
            PrototypeAction::Node {
                navigation: Navigation::Navigate,
                destination_id: Some("9000:9".to_string()),
                transition: None,
            }
        );
        // The engine's `close` spelling canonicalizes to close_overlay.
        assert_eq!(
            actions[1],
            PrototypeAction::Node {
                navigation: Navigation::CloseOverlay,
                destination_id: None,
                transition: None,
            }
        );
        // Unknown navigations stay raw so the runtime can warn once per
        // kind and no-op.
        assert_eq!(
            actions[2],
            PrototypeAction::Node {
                navigation: Navigation::Other("moon_walk".to_string()),
                destination_id: None,
                transition: None,
            }
        );
        // Canonicalized on re-serialization: `close` re-emits as
        // close_overlay, the raw unknown survives verbatim.
        let emitted = prototype.to_json_pretty();
        assert!(emitted.contains("\"navigation\": \"close_overlay\""));
        assert!(emitted.contains("\"navigation\": \"moon_walk\""));
    }

    // ── malformed-input rejection (untrusted JSON battery) ───────────────

    #[test]
    fn wrong_version_is_rejected() {
        let text = json!({
            "version": 1,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
        })
        .to_string();
        assert_validation_message(
            &parse_err(&text),
            "unsupported scene prototype format version: 1",
        );
    }

    #[test]
    fn start_frame_must_exist() {
        let text = json!({
            "version": 0,
            "start_frame_id": "missing",
            "frames": [home_frame_json()],
        })
        .to_string();
        assert_validation_message(&parse_err(&text), "does not match any frame");
    }

    #[test]
    fn duplicate_frame_ids_are_rejected() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json(), home_frame_json()],
        })
        .to_string();
        assert_validation_message(&parse_err(&text), "duplicate frame id `9000:1`");
    }

    #[test]
    fn duplicate_hit_node_ids_are_rejected() {
        let mut home = home_frame_json();
        home["hit_nodes"].as_array_mut().unwrap().push(json!({
            "node_id": "9000:3", "x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0,
        }));
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home],
        })
        .to_string();
        assert_validation_message(&parse_err(&text), "duplicate hit node id `9000:3`");
    }

    #[test]
    fn entry_referencing_unknown_node_is_rejected() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "ghost:1", "trigger": "on_click", "actions": []},
            ],
        })
        .to_string();
        assert_validation_message(
            &parse_err(&text),
            "interaction entry references unknown node_id `ghost:1`",
        );
    }

    #[test]
    fn duplicate_variant_selections_are_rejected() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "variant_selections": [
                {"instance_id": "9000:2", "variant_id": "2:35787"},
                {"instance_id": "9000:2", "variant_id": "2:35799"},
            ],
        })
        .to_string();
        assert_validation_message(
            &parse_err(&text),
            "duplicate variant selection for instance `9000:2`",
        );
    }

    #[test]
    fn selection_without_baked_group_is_rejected() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "variant_selections": [
                {"instance_id": "9000:2", "variant_id": "2:35799"},
            ],
        })
        .to_string();
        assert_validation_message(
            &parse_err(&text),
            "frame `9000:1` lacks variant group `2:35799` for instance `9000:2`",
        );
    }

    #[test]
    fn change_to_destination_without_baked_group_is_rejected() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:2", "trigger": "on_hover", "actions": [
                    {"type": "node", "navigation": "change_to", "destination_id": "9:9"},
                ]},
            ],
        })
        .to_string();
        assert_validation_message(
            &parse_err(&text),
            "frame `9000:1` lacks variant group `9:9` for instance `9000:2`",
        );
    }

    #[test]
    fn degenerate_frame_boxes_are_rejected() {
        let mut zero_width = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
        });
        zero_width["frames"][0]["width"] = json!(0.0);
        assert_validation_message(&parse_err(&zero_width.to_string()), "width must be > 0");

        let mut subpixel = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
        });
        subpixel["frames"][0]["height"] = json!(0.4);
        assert_validation_message(
            &parse_err(&subpixel.to_string()),
            "rounds below the 1px SceneFrame minimum",
        );
    }

    #[test]
    fn navigation_destinations_must_name_existing_frames() {
        // Bugbot pass finding (high): navigate/overlay/swap destinations
        // that name no frame would flow into interpreter state and panic
        // the frame lookup on the next dispatch — reachable from untrusted
        // prototype JSON. Validation must reject them outright. scroll_to
        // stays a runtime no-op (engine parity, golden covers it).
        for (navigation, destination) in [
            ("navigate", "missing:1"),
            ("overlay", "missing:2"),
            ("swap", "missing:3"),
        ] {
            let text = json!({
                "version": 0,
                "start_frame_id": "9000:1",
                "frames": [home_frame_json()],
                "entries": [
                    {"node_id": "9000:3", "trigger": "on_click", "actions": [
                        {"type": "node", "navigation": navigation,
                         "destination_id": destination},
                    ]},
                ],
            })
            .to_string();
            assert_validation_message(
                &parse_err(&text),
                &format!("destination `{destination}` does not match any frame"),
            );
        }

        // Destinations inside conditional branch actions are checked too.
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "conditional", "conditional_id": "c1"},
                ]},
            ],
            "conditionals": [
                {"id": "c1", "expression_variable_id": null,
                 "then_actions": [
                    {"type": "node", "navigation": "navigate",
                     "destination_id": "missing:4"}],
                 "else_actions": []},
            ],
        })
        .to_string();
        assert_validation_message(
            &parse_err(&text),
            "destination `missing:4` does not match any frame",
        );
    }

    #[test]
    fn non_finite_frame_geometry_is_rejected() {
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
        })
        .to_string()
        // Overflowing JSON numbers are rejected by the parser itself
        // ("number out of range"), before validation ever runs.
        .replace("\"x\":0.0", "\"x\":1e999");
        let err = ScenePrototype::from_json_str(&text)
            .expect_err("overflowing geometry must be rejected");
        assert!(
            matches!(err, SceneError::Parse(_)),
            "expected a parse rejection, got {err}"
        );

        // Programmatic non-finite geometry still fails validation.
        let mut prototype = ScenePrototype {
            version: 0,
            start_frame_id: "f".to_string(),
            frames: vec![PrototypeFrame {
                id: "f".to_string(),
                name: "F".to_string(),
                x: f64::INFINITY,
                y: 0.0,
                width: 10.0,
                height: 10.0,
                hit_nodes: Vec::new(),
                base_nodes: Vec::new(),
                variants: Vec::new(),
            }],
            entries: Vec::new(),
            conditionals: Vec::new(),
            variant_selections: Vec::new(),
            warnings: Vec::new(),
        };
        let err = prototype
            .validate()
            .expect_err("non-finite geometry must fail validation");
        assert_validation_message(&err, "must be finite");
    }

    #[test]
    fn transition_bounds_are_rejected_when_violated() {
        let frame = home_frame_json();
        let negative = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [frame.clone()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "node", "navigation": "navigate", "destination_id": "9000:1",
                     "transition": {"easing": "smart_animate", "duration_ms": -1.0}},
                ]},
            ],
        })
        .to_string();
        assert_validation_message(&parse_err(&negative), "duration_ms must be >= 0");

        let non_finite = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [frame.clone()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "node", "navigation": "navigate", "destination_id": "9000:1",
                     "transition": {"easing": "smart_animate", "duration_ms": 100.0}},
                ]},
            ],
        })
        .to_string()
        .replace("\"duration_ms\":100.0", "\"duration_ms\":1e999");
        // Overflowing durations are rejected by the parser itself.
        let err = ScenePrototype::from_json_str(&non_finite)
            .expect_err("overflowing duration must be rejected");
        assert!(
            matches!(err, SceneError::Parse(_)),
            "expected a parse rejection, got {err}"
        );

        // Programmatic non-finite durations still fail validation.
        let mut prototype = ScenePrototype {
            version: 0,
            start_frame_id: "f".to_string(),
            frames: vec![PrototypeFrame {
                id: "f".to_string(),
                name: "F".to_string(),
                x: 0.0,
                y: 0.0,
                width: 10.0,
                height: 10.0,
                hit_nodes: vec![HitNode {
                    node_id: "n".to_string(),
                    x: 1.0,
                    y: 1.0,
                    width: 2.0,
                    height: 2.0,
                    visible: true,
                    instance_id: None,
                    z_index: 0,
                }],
                base_nodes: Vec::new(),
                variants: Vec::new(),
            }],
            entries: vec![InteractionEntry {
                node_id: "n".to_string(),
                trigger: TriggerKind::OnClick,
                key_codes: Vec::new(),
                actions: vec![PrototypeAction::Node {
                    navigation: Navigation::Navigate,
                    destination_id: Some("f".to_string()),
                    transition: Some(Transition {
                        easing: "smart_animate".to_string(),
                        duration_ms: f64::INFINITY,
                    }),
                }],
            }],
            conditionals: Vec::new(),
            variant_selections: Vec::new(),
            warnings: Vec::new(),
        };
        let err = prototype
            .validate()
            .expect_err("non-finite duration must fail validation");
        assert_validation_message(&err, "duration_ms must be finite");

        let blank_easing = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [frame],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "node", "navigation": "navigate", "destination_id": "9000:1",
                     "transition": {"easing": "", "duration_ms": 100.0}},
                ]},
            ],
        })
        .to_string();
        assert_validation_message(
            &parse_err(&blank_easing),
            "transition easing must be a non-empty string",
        );
    }

    #[test]
    fn empty_identifier_strings_are_rejected() {
        let frame = home_frame_json();
        let blank_url = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [frame.clone()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "url", "url": ""},
                ]},
            ],
        })
        .to_string();
        assert_validation_message(&parse_err(&blank_url), "non-empty url");

        let blank_variable = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [frame],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "set_variable", "variable_id": "", "value": true},
                ]},
            ],
        })
        .to_string();
        assert_validation_message(&parse_err(&blank_variable), "non-empty variable_id");
    }

    #[test]
    fn malformed_structure_is_rejected_at_parse_time() {
        // Wrong types, missing required fields, and truncated JSON are hard
        // parse errors (never panics).
        let cases = [
            r#"{"version": 0, "start_frame_id": 3}"#,     // wrong type
            r#"{"version": "0", "start_frame_id": "f"}"#, // version not a number
            r#"{"frames": []}"#,                          // missing fields
            r#"{"version": 0, "start_frame_id": "f", "entries": [{"node_id": "n", "trigger": 7}]}"#,
            r#"{"version": 0, "start_frame_id": "f", "frames": [{"id": "f", "name": "F", "x": 0.0, "y": 0.0, "width": 10.0, "height": 10.0, "base_nodes": [{"type": "rect", "x": 1.0, "y": 1.0, "width": -2.0, "height": 4.0, "color_rgba": [1,2,3,4]}]}]}"#, // invalid scene node
            r#"{"version": 0, "start_frame_id"#, // truncated
            r#"not json at all"#,                // garbage
            r#"[]"#,                             // wrong top-level shape
        ];
        for case in cases {
            let err = ScenePrototype::from_json_str(case).expect_err("expected rejection");
            assert!(
                matches!(err, SceneError::Parse(_) | SceneError::Validation(_)),
                "expected a typed rejection, got {err}"
            );
        }
    }

    #[test]
    fn set_variable_requires_a_value() {
        // The engine tolerates a missing variableValue (stores None); scene
        // v0 rejects it — emitters must be explicit.
        let text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
            "entries": [
                {"node_id": "9000:3", "trigger": "on_click", "actions": [
                    {"type": "set_variable", "variable_id": "a"},
                ]},
            ],
        })
        .to_string();
        assert!(matches!(
            ScenePrototype::from_json_str(&text),
            Err(SceneError::Parse(_))
        ));
    }

    #[test]
    fn truncation_and_corruption_sweep_never_panics() {
        // Stage F robustness: untrusted scene JSON must never panic the
        // parser — every truncation of a valid document and a strided
        // single-byte corruption sweep land in Result, not a panic. Lossy
        // UTF-8 keeps byte-level slicing sound.
        let text = prototype_json();
        for end in 0..text.len() {
            let prefix = String::from_utf8_lossy(&text.as_bytes()[..end]);
            let _ = ScenePrototype::from_json_str(&prefix);
        }
        let bytes = text.as_bytes();
        for position in (0..bytes.len()).step_by(37) {
            let mut corrupted = bytes.to_vec();
            corrupted[position] = 0xff;
            let corrupted = String::from_utf8_lossy(&corrupted);
            let _ = ScenePrototype::from_json_str(&corrupted);
        }
    }
}
