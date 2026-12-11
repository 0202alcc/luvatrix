//! Surface geometry: mapping raw pointer/touch coordinates (physical
//! pixels on the window) into the scene's logical coordinate space, the
//! input-side twin of the render uniform's logical/display split.

use luvatrix_runtime::InteractionEvent;

/// The window-vs-frame geometry every input path funnels through.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SurfaceGeometry {
    /// The surface's physical pixel size.
    pub physical: (u32, u32),
    /// The scene frame's logical size.
    pub logical: (f64, f64),
}

impl SurfaceGeometry {
    /// Build a geometry; zero physical dimensions clamp to 1 (a surface
    /// with no pixels cannot receive a meaningful pointer, and division
    /// by zero is a load-bearing bug here).
    pub fn new(_physical_width: u32, _physical_height: u32, _logical_width: f64, _logical_height: f64) -> SurfaceGeometry {
        todo!("RUST-10 stage A red: geometry mapping not implemented")
    }

    /// Map a physical-space point into the frame's logical space
    /// (independent per-axis scaling; Retina taps land where the user
    /// tapped in scene coordinates).
    pub fn to_logical(&self, _x: f64, _y: f64) -> (f64, f64) {
        todo!("RUST-10 stage A red: geometry mapping not implemented")
    }

    /// A pointer-down event for a physical-space point.
    pub fn pointer_down(&self, _x: f64, _y: f64) -> InteractionEvent {
        todo!("RUST-10 stage A red: geometry mapping not implemented")
    }

    /// A pointer-up event for a physical-space point.
    pub fn pointer_up(&self, _x: f64, _y: f64) -> InteractionEvent {
        todo!("RUST-10 stage A red: geometry mapping not implemented")
    }

    /// A pointer-move event for a physical-space point.
    pub fn pointer_move(&self, _x: f64, _y: f64) -> InteractionEvent {
        todo!("RUST-10 stage A red: geometry mapping not implemented")
    }
}
