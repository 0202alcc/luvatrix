//! Scene v0 prototype tables: interaction entries plus the variant/frame
//! state machine, as data.
//!
//! The Python prototype engine (`luvatrix_core/core/figma_interactions.py`)
//! walks the parsed Figma document tree at runtime to hit-test, dispatch
//! triggers, and mutate variant/frame state. Scene format v0 carries those
//! semantics as serializable tables instead (plan §3):
//!
//! - [`InteractionEntry`] — one entry per (node, trigger, actions) row:
//!   `{trigger, node_id, actions}`, with key codes for key triggers and a
//!   `{easing, duration_ms}` transition riding on node actions.
//! - [`ScenePrototype`] — the state-machine document: the frame graph
//!   (start frame + named frames with baked scene content), per-instance
//!   variant selections, and the conditional variable bindings the engine
//!   evaluates today.
//!
//! Untrusted scene JSON stays table-driven only: parsing accepts the known
//! vocabulary, drops unknown trigger kinds and action types with a warning
//! (mirroring the Python parser's tolerant read of unsupported interactions),
//! and rejects malformed structure outright. Nothing parsed from a prototype
//! ever executes; the runtime interpreter (RUST-06, `luvatrix-runtime`) only
//! mutates tables.
//!
//! Coordinate contract (transcribed from the Python engine):
//! - `HitNode` boxes are canvas coordinates, exactly like Figma
//!   `absoluteBoundingBox`.
//! - `PrototypeFrame.base_nodes` and variant-group nodes are frame-local
//!   scene content (the same space `SceneFrame` nodes live in).
//! - Hit-test events for the current frame are frame-local; overlay frames
//!   hit-test in raw canvas coordinates. The engine normalizes the node, not
//!   the event; this module carries the same data so the interpreter keeps
//!   the same observable behavior.

pub mod entry;
pub mod prototype;

pub use entry::{
    ConditionalRule, InteractionEntry, Navigation, PrototypeAction, Transition, TriggerKind,
    VariableValue,
};
pub use prototype::{FrameVariant, HitNode, PrototypeFrame, ScenePrototype, VariantSelection};
