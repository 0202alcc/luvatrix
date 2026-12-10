//! Frame composition: projects the interpreter's state back into one
//! scene v0 `SceneFrame` per action, the data-driven twin of the Python
//! engine's `render()`.

use super::interpreter::InteractionInterpreter;
use luvatrix_scene::{SceneFrame, SceneNode};

impl InteractionInterpreter {
    /// Compose the current frame: base nodes plus the variant groups for
    /// each instance's effective selection (initial, overridden by
    /// persistent, overridden by hover), overlay frames shifted onto their
    /// canvas positions one z-band above the composed content, and the
    /// retained content offset — mirroring the engine's `render()` node for
    /// node. The frame header carries the interpreter's revision.
    pub fn current_frame(&self) -> SceneFrame {
        todo!("RUST-06 green commit: state to frame composition")
    }
}

/// Shift one scene node by an overlay's canvas origin and re-band its
/// z-index, the engine's `_shift_node`. Clear nodes carry neither position
/// nor z and pass through untouched.
fn shift_node(node: &mut SceneNode, shift_x: f64, shift_y: f64, z_index: i64) {
    todo!("RUST-06 green commit: overlay node shift")
}
