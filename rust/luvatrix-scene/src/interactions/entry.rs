//! Interaction entries, triggers, actions, and variable bindings — the
//! table-driven vocabulary the runtime interpreter replays.

use crate::error::{validation_error, SceneError};
use serde::{Deserialize, Deserializer, Serialize, Serializer};

/// Trigger vocabulary, mirroring the engine's `_TRIGGER_TYPES`.
///
/// Wire names are lower snake case (`on_click`, `key_down`, ...). Unknown
/// trigger kinds never reach this enum: the prototype parser drops them with
/// a warning (the engine keeps them raw but can never fire them, so the
/// observable behavior is identical and the runtime table surface stays
/// minimal).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TriggerKind {
    OnClick,
    OnHover,
    OnPress,
    OnDrag,
    MouseEnter,
    MouseLeave,
    KeyDown,
    AfterTimeout,
}

impl TriggerKind {
    /// The canonical wire string.
    pub fn as_str(&self) -> &'static str {
        match self {
            TriggerKind::OnClick => "on_click",
            TriggerKind::OnHover => "on_hover",
            TriggerKind::OnPress => "on_press",
            TriggerKind::OnDrag => "on_drag",
            TriggerKind::MouseEnter => "mouse_enter",
            TriggerKind::MouseLeave => "mouse_leave",
            TriggerKind::KeyDown => "key_down",
            TriggerKind::AfterTimeout => "after_timeout",
        }
    }
}

/// Node-action navigation, mirroring the engine's navigation strings.
///
/// Unknown navigation strings are kept (as [`Navigation::Other`]) so the
/// runtime can warn once per kind and no-op, exactly like the engine's
/// `UNSUPPORTED_NAVIGATION` path. `close` parses as the canonical
/// `close_overlay`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Navigation {
    Navigate,
    Back,
    Swap,
    Overlay,
    CloseOverlay,
    ScrollTo,
    ChangeTo,
    Other(String),
}

impl Navigation {
    fn from_wire(value: &str) -> Navigation {
        match value {
            "navigate" => Navigation::Navigate,
            "back" => Navigation::Back,
            "swap" => Navigation::Swap,
            "overlay" => Navigation::Overlay,
            "close_overlay" | "close" => Navigation::CloseOverlay,
            "scroll_to" => Navigation::ScrollTo,
            "change_to" => Navigation::ChangeTo,
            other => Navigation::Other(other.to_string()),
        }
    }

    fn to_wire(&self) -> String {
        match self {
            Navigation::Navigate => "navigate".to_string(),
            Navigation::Back => "back".to_string(),
            Navigation::Swap => "swap".to_string(),
            Navigation::Overlay => "overlay".to_string(),
            Navigation::CloseOverlay => "close_overlay".to_string(),
            Navigation::ScrollTo => "scroll_to".to_string(),
            Navigation::ChangeTo => "change_to".to_string(),
            Navigation::Other(raw) => raw.clone(),
        }
    }
}

impl Serialize for Navigation {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.to_wire())
    }
}

impl<'de> Deserialize<'de> for Navigation {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let value = String::deserialize(deserializer)?;
        Ok(Navigation::from_wire(&value))
    }
}

/// The transition riding on a node action: `{easing, duration_ms}`.
///
/// The engine keeps Figma's raw transition pair (type + duration); scene v0
/// names them `easing` and `duration_ms`. Scheduling the animated transition
/// is the host renderer's job — the interpreter surfaces this entry verbatim
/// on every applied node action.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Transition {
    pub easing: String,
    pub duration_ms: f64,
}

impl Transition {
    pub(crate) fn validate(&self) -> Result<(), SceneError> {
        if self.easing.is_empty() {
            return Err(validation_error(
                "transition easing must be a non-empty string",
            ));
        }
        if !self.duration_ms.is_finite() {
            return Err(validation_error("transition duration_ms must be finite"));
        }
        if self.duration_ms < 0.0 {
            return Err(validation_error("transition duration_ms must be >= 0"));
        }
        Ok(())
    }
}

/// A variable value. Scene v0 restricts variables to JSON scalars (bool,
/// number, string, null) — the engine stores raw scalar values in its
/// variable map, and scalars-only keeps untrusted prototype JSON from
/// smuggling structured payloads into runtime state.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum VariableValue {
    Null,
    Bool(bool),
    Number(f64),
    String(String),
}

impl VariableValue {
    /// Python `bool()` truthiness over the scalar vocabulary: null and false
    /// are falsy, zero numbers are falsy, empty strings are falsy, NaN is
    /// truthy.
    pub fn is_truthy(&self) -> bool {
        match self {
            VariableValue::Null => false,
            VariableValue::Bool(value) => *value,
            VariableValue::Number(value) => *value != 0.0,
            VariableValue::String(value) => !value.is_empty(),
        }
    }
}

/// One action from an interaction entry. Wire shape is an internal `type`
/// tag (`node`, `set_variable`, `conditional`, `url`); the parser accepts the
/// engine's legacy `open_url` spelling with a warning and drops any other
/// action type with a warning.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum PrototypeAction {
    /// The NODE action: navigation + optional destination + optional
    /// transition.
    Node {
        navigation: Navigation,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        destination_id: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        transition: Option<Transition>,
    },
    /// SET_VARIABLE: writes a scalar into the runtime variable map.
    SetVariable {
        variable_id: String,
        value: VariableValue,
    },
    /// CONDITIONAL: dispatches a rule from the prototype's conditionals
    /// table by id; the interpreter resolves the rule at dispatch time.
    Conditional { conditional_id: String },
    /// The URL action: parsed, warned once at dispatch, never executed.
    #[serde(rename = "url", alias = "open_url")]
    Url { url: String },
}

impl PrototypeAction {
    pub(crate) fn validate(&self) -> Result<(), SceneError> {
        match self {
            PrototypeAction::Node {
                destination_id,
                transition,
                ..
            } => {
                if let Some(destination) = destination_id {
                    if destination.is_empty() {
                        return Err(validation_error(
                            "node action destination_id must be a non-empty string when present",
                        ));
                    }
                }
                if let Some(transition) = transition {
                    transition.validate()?;
                }
                Ok(())
            }
            PrototypeAction::SetVariable { variable_id, .. } => {
                if variable_id.is_empty() {
                    return Err(validation_error(
                        "set_variable action requires a non-empty variable_id string",
                    ));
                }
                Ok(())
            }
            PrototypeAction::Conditional { conditional_id } => {
                if conditional_id.is_empty() {
                    return Err(validation_error(
                        "conditional action requires a non-empty conditional_id string",
                    ));
                }
                Ok(())
            }
            PrototypeAction::Url { url } => {
                if url.is_empty() {
                    return Err(validation_error(
                        "url action requires a non-empty url string",
                    ));
                }
                Ok(())
            }
        }
    }
}

/// One interaction entry: the trigger, the node it attaches to, and the
/// actions to run. Multiple entries may attach to the same node with
/// different triggers, mirroring the engine's per-node interaction lists.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct InteractionEntry {
    pub node_id: String,
    pub trigger: TriggerKind,
    /// Key codes filtering a `key_down` trigger; empty means the entry fires
    /// on any key.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub key_codes: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub actions: Vec<PrototypeAction>,
}

/// A conditional rule — the variable binding the engine evaluates:
/// a boolean expression over one variable id dispatching then/else branches.
///
/// The expression id is optional; a rule without one always takes the then
/// branch (the engine's `truthy = True` path). An entry referencing a
/// conditional id missing from the table is a no-op at dispatch, mirroring
/// the engine's unresolved-conditional behavior. Expression ids share the
/// same id space as `set_variable` writes: the engine normalizes short
/// refs through its variable store, and scene v0 — which carries no
/// runtime store — expects the authoring side to normalize before
/// emitting.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConditionalRule {
    pub id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expression_variable_id: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub then_actions: Vec<PrototypeAction>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub else_actions: Vec<PrototypeAction>,
}
