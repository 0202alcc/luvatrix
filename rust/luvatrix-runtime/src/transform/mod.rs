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
//! The measured contract (verified against Pillow's `rotate` implementation,
//! `Image.rotate` in Pillow 6.9.x):
//!
//! - Angles fold modulo 360; cos/sin are rounded to 15 decimal places
//!   (Pillow does exactly this, and it is load-bearing at 90/180/270 where
//!   raw `f64` trig carries ~1e-17 noise).
//! - The expanded mask size is `(ceil(max_x) - floor(min_x),
//!   ceil(max_y) - floor(min_y))` over the source rect's corners rotated
//!   about the rect center.
//! - Pixel centers map to pixel centers: source pixel `(px, py)`'s center
//!   `(px + 0.5, py + 0.5)` maps to `center + M(local - center) + expand`,
//!   where `center = (width / 2, height / 2)`, `expand` is half the growth
//!   of the expanded box, and `M` rotates counter-clockwise for positive
//!   angles in the y-down pixel frame: `M(dx, dy) = (dx*cos + dy*sin,
//!   -dx*sin + dy*cos)`. Quantizing a destination point with
//!   `round(point - 0.5)` per axis yields the destination pixel index.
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

    /// True when the rotation leaves geometry untouched (a multiple of 360
    /// degrees).
    pub fn is_identity(&self) -> bool {
        self.normalized_degrees() == 0.0
    }

    /// `(cos, sin)` of the normalized angle, rounded to 15 decimal places
    /// exactly like Pillow's rotate matrix — the rounding zeroes the
    /// ~1e-17 trig noise at the transpose fast-path angles.
    pub fn cos_sin(&self) -> (f64, f64) {
        let radians = self.normalized_degrees().to_radians();
        (round_15(radians.cos()), round_15(radians.sin()))
    }

    /// The expanded mask size Pillow's `rotate(expand=True)` produces for a
    /// `width x height` source: the rotated bounding box rounded outward
    /// per axis (`ceil(max) - floor(min)`).
    pub fn expanded_size(&self, width: f64, height: f64) -> (f64, f64) {
        let (cos, sin) = self.cos_sin();
        let center_x = width / 2.0;
        let center_y = height / 2.0;
        let mut min_x = f64::INFINITY;
        let mut max_x = f64::NEG_INFINITY;
        let mut min_y = f64::INFINITY;
        let mut max_y = f64::NEG_INFINITY;
        for (x, y) in [(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)] {
            let (mx, my) = rotate_about(x - center_x, y - center_y, cos, sin);
            min_x = min_x.min(mx);
            max_x = max_x.max(mx);
            min_y = min_y.min(my);
            max_y = max_y.max(my);
        }
        (max_x.ceil() - min_x.floor(), max_y.ceil() - min_y.floor())
    }

    /// The continuous destination point of source pixel `(px, py)`'s center,
    /// in the rotated expanded mask's local frame (paste-relative
    /// coordinates). Quantizing with `round(point - 0.5)` per axis yields
    /// the destination pixel index.
    pub fn dest_pixel_center(&self, px: i64, py: i64, width: f64, height: f64) -> (f64, f64) {
        let (cos, sin) = self.cos_sin();
        let (expand_w, expand_h) = self.expanded_size(width, height);
        let center_x = width / 2.0;
        let center_y = height / 2.0;
        let (mx, my) = rotate_about(
            px as f64 + 0.5 - center_x,
            py as f64 + 0.5 - center_y,
            cos,
            sin,
        );
        (
            center_x + mx + (expand_w - width) / 2.0,
            center_y + my + (expand_h - height) / 2.0,
        )
    }

    /// The four destination corners (content space) of a `width x height`
    /// source rect whose expanded mask pastes at `(x, y)` — the exact
    /// placement the CPU rasterizer paints. Corner order is source order:
    /// top-left, top-right, bottom-right, bottom-left.
    pub fn dest_quad_corners(&self, x: f64, y: f64, width: f64, height: f64) -> [(f64, f64); 4] {
        let (cos, sin) = self.cos_sin();
        let (expand_w, expand_h) = self.expanded_size(width, height);
        // Rotate about the source rect's own center, then translate by the
        // expansion: the pasted mask's top-left anchors at (x, y), so the
        // content center lands at (x + expand_w/2, y + expand_h/2).
        let center_x = x + width / 2.0;
        let center_y = y + height / 2.0;
        let shift_x = (expand_w - width) / 2.0;
        let shift_y = (expand_h - height) / 2.0;
        let mut corners = [(0.0, 0.0); 4];
        for (index, (sx, sy)) in [
            (x, y),
            (x + width, y),
            (x + width, y + height),
            (x, y + height),
        ]
        .into_iter()
        .enumerate()
        {
            let (mx, my) = rotate_about(sx - center_x, sy - center_y, cos, sin);
            corners[index] = (center_x + shift_x + mx, center_y + shift_y + my);
        }
        corners
    }

    /// Angle folded to `[0, 360)` — Python's modulo semantics, matching
    /// Pillow's `angle % 360.0`.
    fn normalized_degrees(&self) -> f64 {
        self.degrees.rem_euclid(360.0)
    }
}

/// `M(dx, dy) = (dx*cos + dy*sin, -dx*sin + dy*cos)` — counter-clockwise in
/// the y-down pixel frame.
fn rotate_about(dx: f64, dy: f64, cos: f64, sin: f64) -> (f64, f64) {
    (dx * cos + dy * sin, -dx * sin + dy * cos)
}

/// Round to 15 decimal places, matching Pillow's `round(value, 15)` matrix
/// entries.
fn round_15(value: f64) -> f64 {
    (value * 1e15).round() / 1e15
}
