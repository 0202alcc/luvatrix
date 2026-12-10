//! The prototype document: the frame graph, hit-test metadata, variant
//! node groups, and the state-machine tables the runtime interpreter
//! replays.

use crate::error::{validation_error, SceneError};
use crate::node::SceneNode;
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;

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
        todo!("RUST-06 green commit: tolerant parse plus validation")
    }

    /// Validate in place: version gate, frame graph integrity, unique ids,
    /// cross-references, and per-frame hit-node canonical ordering.
    pub fn validate(&mut self) -> Result<(), SceneError> {
        todo!("RUST-06 green commit: prototype validation")
    }

    /// Serialize to the canonical pretty JSON (field order fixed by the
    /// struct declarations; parsing is idempotent under it).
    pub fn to_json_pretty(&self) -> String {
        todo!("RUST-06 green commit: canonical serialization")
    }
}

#[cfg(test)]
mod tests {
    use super::super::entry::{Navigation, PrototypeAction, Transition, VariableValue};
    use super::super::prototype::{ScenePrototype, VariantSelection};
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
            ],
        })
    }

    fn prototype_json() -> String {
        json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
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
        assert_eq!(prototype.frames.len(), 1);
        assert_eq!(prototype.frames[0].hit_nodes.len(), 2);
        assert_eq!(prototype.frames[0].variants.len(), 1);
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
        assert_eq!(conditional.expression_variable_id.as_deref(),
                   Some("VariableID:abc123/10064:1"));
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
            "frames": [home_frame_json()],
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
        assert_validation_message(
            &parse_err(&zero_width.to_string()),
            "width must be > 0",
        );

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
    fn non_finite_frame_geometry_is_rejected() {
        let mut text = json!({
            "version": 0,
            "start_frame_id": "9000:1",
            "frames": [home_frame_json()],
        })
        .to_string();
        // 1e999 parses as infinity; the validator must catch it. The
        // literal cannot live in `json!` (non-finite f64 is not a JSON
        // number), so splice it into the wire text.
        text = text.replace("\"x\":0.0", "\"x\":1e999");
        assert_validation_message(&parse_err(&text), "must be finite");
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
        assert_validation_message(&parse_err(&non_finite), "duration_ms must be finite");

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
            r#"{"version": 0, "start_frame_id": 3}"#,              // wrong type
            r#"{"version": "0", "start_frame_id": "f"}"#,          // version not a number
            r#"{"frames": []}"#,                                    // missing fields
            r#"{"version": 0, "start_frame_id": "f", "entries": [{"node_id": "n", "trigger": 7}]}"#,
            r#"{"version": 0, "start_frame_id": "f", "frames": [{"id": "f", "name": "F", "x": 0.0, "y": 0.0, "width": 10.0, "height": 10.0, "base_nodes": [{"type": "rect", "x": 1.0, "y": 1.0, "width": -2.0, "height": 4.0, "color_rgba": [1,2,3,4]}]}]}"#, // invalid scene node
            r#"{"version": 0, "start_frame_id"#,                    // truncated
            r#"not json at all"#,                                   // garbage
            r#"[]"#,                                                // wrong top-level shape
        ];
        for case in cases {
            let err = ScenePrototype::from_json_str(case)
                .err()
                .unwrap_or_else(|| panic!("expected rejection for {case:?}"));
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
}
