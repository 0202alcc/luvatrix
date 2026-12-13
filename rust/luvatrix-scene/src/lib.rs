//! `luvatrix-scene` — the Luvatrix scene format v0 schema.
//!
//! One canonical, serializable scene document shared by the Python authoring
//! side (the figma chain and codegen emitters) and the Rust runtime (parser,
//! renderer, interaction interpreter). JSON v0 now; a binary encoding is a
//! later versioned format (resolved D7). The crate is pure data plus
//! validation: no GPU dependencies, no networking, no unsafe code. The node
//! vocabulary and every validator mirror `luvatrix_core/core/scene_graph.py`
//! so both sides stay in lockstep.

pub mod binary;
pub mod color;
pub mod document;
pub mod error;
pub mod frame;
pub mod interactions;
pub mod node;

pub use color::Rgba;
pub use document::{SceneDocument, SCENE_FORMAT_VERSION};
pub use error::SceneError;
pub use frame::{PresentationMode, SceneFrame};
pub use interactions::{
    ConditionalRule, FrameVariant, HitNode, InteractionEntry, Navigation, PrototypeAction,
    PrototypeFrame, ScenePrototype, Transition, TriggerKind, VariableValue, VariantSelection,
};
pub use node::{AlignHorizontal, AlignVertical, SceneNode, ShaderKind, StrokeAlign};
