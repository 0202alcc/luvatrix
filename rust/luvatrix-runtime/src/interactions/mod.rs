//! The data-driven interaction interpreter: replays scene v0 prototype
//! tables (trigger dispatch, state mutation, transition surfacing) with no
//! Python at runtime.
//!
//! The stage A goldens in [`tests`] transcribe the observable behavior of
//! the Python prototype engine (`luvatrix_core/core/figma_interactions.py`
//! plus its test suite) before this port: hit-testing (frame
//! normalization, containing-instance resolution), variant flips on
//! click/hover, frame navigation with a back stack and overlays, key and
//! timer triggers, transition entries, and the warn-once no-op paths for
//! unsupported vocabulary.
//!
//! Cost contract (stage H watches this): every dispatch is O(n) in the
//! current frame's baked hit-node list with O(1) trigger lookups through
//! the prebuilt indices; nothing scans the entry table per node.

#[cfg(test)]
mod tests;

pub mod compose;
pub mod event;
pub mod interpreter;

pub use event::InteractionEvent;
pub use interpreter::{AppliedAction, DispatchOutcome, InteractionInterpreter, InteractionsError};
