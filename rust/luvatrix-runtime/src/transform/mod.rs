//! Per-node rotation transforms matching the CPU rasterizer's rotation
//! semantics exactly.
//!
//! The reference is `scene_rasterizer.py`'s text-mask rotation: it renders the
//! ink mask, crops it, then applies Pillow's `Image.rotate(angle,
//! resample=BICUBIC, expand=True)` and pastes the expanded mask at the
//! original top-left paste position. This module reproduces that geometry as
//! pure math so the GPU path (and RUST-04's text pipeline) lands rotated
//! content at the same destination pixels the CPU rasterizer paints.
//!
//! The measured contract (verified against Pillow's `rotate` implementation):
//!
//! - The expanded mask size is `(ceil(max_x) - floor(min_x),
//!   ceil(max_y) - floor(min_y))` over the source rect's corners rotated
//!   about the rect center.
//! - Pixel centers map to pixel centers: source pixel `(px, py)`'s center
//!   `(px + 0.5, py + 0.5)` maps to `center + M(local - center) + expand`,
//!   where `center = (width / 2, height / 2)`, `expand` is the growth of the
//!   expanded box, and `M` rotates counter-clockwise for positive angles in
//!   the y-down pixel frame: `M(dx, dy) = (dx*cos + dy*sin, -dx*sin + dy*cos)`.
//! - Pasting anchors the expanded mask's top-left at the paste position, so
//!   the content center drifts by the expansion — `dest_quad_corners`
//!   bakes that anchor in.
//!
//! Frame `content_offset` is not part of this module: it applies as a uniform
//! transform at the renderer level (never a geometry rebuild), per the
//! AGENTS.md retained-scroll convention.

/// A per-node rotation in degrees, matching the CPU rasterizer's
/// `rotation_deg` semantics (positive = counter-clockwise on screen).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rotation {
    pub degrees: f64,
}

impl Rotation {
    pub fn new(degrees: f64) -> Rotation {
        Rotation { degrees }
    }

    /// True when the rotation leaves geometry untouched (0 degrees).
    pub fn is_identity(&self) -> bool {
        let _ = self.degrees;
        todo!("RUST-05: identity check")
    }

    /// `(cos, sin)` of the rotation's radians.
    pub fn cos_sin(&self) -> (f64, f64) {
        let _ = self.degrees;
        todo!("RUST-05: rotation trigonometry")
    }

    /// The expanded mask size Pillow's `rotate(expand=True)` produces for a
    /// `width x height` source: the rotated bounding box rounded outward
    /// per axis (`ceil(max) - floor(min)`).
    pub fn expanded_size(&self, width: f64, height: f64) -> (f64, f64) {
        let _ = (self.degrees, width, height);
        todo!("RUST-05: expanded mask size")
    }

    /// The continuous destination point of source pixel `(px, py)`'s center,
    /// in the rotated expanded mask's local frame (paste-relative
    /// coordinates). Quantizing with `round(point - 0.5)` per axis yields
    /// the destination pixel index.
    pub fn dest_pixel_center(&self, px: i64, py: i64, width: f64, height: f64) -> (f64, f64) {
        let _ = (px, py, width, height);
        let _ = self.degrees;
        todo!("RUST-05: pixel-center destination mapping")
    }

    /// The four destination corners (content space) of a `width x height`
    /// source rect whose expanded mask pastes at `(x, y)` — the exact
    /// placement the CPU rasterizer paints. Corner order is source order:
    /// top-left, top-right, bottom-right, bottom-left.
    pub fn dest_quad_corners(&self, x: f64, y: f64, width: f64, height: f64) -> [(f64, f64); 4] {
        let _ = (x, y, width, height);
        let _ = self.degrees;
        todo!("RUST-05: destination quad corners")
    }
}
