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
    pub fn new(
        physical_width: u32,
        physical_height: u32,
        logical_width: f64,
        logical_height: f64,
    ) -> SurfaceGeometry {
        SurfaceGeometry {
            physical: (physical_width.max(1), physical_height.max(1)),
            logical: (logical_width, logical_height),
        }
    }

    /// Map a physical-space point into the frame's logical space
    /// (independent per-axis scaling; Retina taps land where the user
    /// tapped in scene coordinates).
    pub fn to_logical(&self, x: f64, y: f64) -> (f64, f64) {
        let (pw, ph) = self.physical;
        (
            x * self.logical.0 / f64::from(pw),
            y * self.logical.1 / f64::from(ph),
        )
    }

    /// A pointer-down event for a physical-space point.
    pub fn pointer_down(&self, x: f64, y: f64) -> InteractionEvent {
        let (x, y) = self.to_logical(x, y);
        InteractionEvent::PointerDown { x, y }
    }

    /// A pointer-up event for a physical-space point.
    pub fn pointer_up(&self, x: f64, y: f64) -> InteractionEvent {
        let (x, y) = self.to_logical(x, y);
        InteractionEvent::PointerUp { x, y }
    }

    /// A pointer-move event for a physical-space point.
    pub fn pointer_move(&self, x: f64, y: f64) -> InteractionEvent {
        let (x, y) = self.to_logical(x, y);
        InteractionEvent::PointerMove { x, y }
    }
}
