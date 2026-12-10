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
//! Coordinate contract (transcribed from the Python engine, fix round
//! `0bd2888`):
//! - `HitNode` boxes are canvas coordinates, exactly like Figma
//!   `absoluteBoundingBox`.
//! - `PrototypeFrame.base_nodes` and variant-group nodes are frame-local
//!   scene content (the same space `SceneFrame` nodes live in).
//! - Hit-test event points arrive in frame-relative scene space; the
//!   engine normalizes the node, not the event. With an overlay open, the
//!   overlay's hit boxes stay in canvas space and the interpreter
//!   translates the frame-relative point back by the current frame's
//!   origin.
//! - Overlay content composes at its position relative to the current
//!   frame (`overlay.canvas - frame.canvas`), and each overlay's own
//!   clear node is dropped — compositing paints on top of the base screen.

pub mod entry;
pub mod prototype;

pub use entry::{
    ConditionalRule, InteractionEntry, Navigation, PrototypeAction, Transition, TriggerKind,
    VariableValue,
};
pub use prototype::{FrameVariant, HitNode, PrototypeFrame, ScenePrototype, VariantSelection};
