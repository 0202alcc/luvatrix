//! Scene shadow nodes: render-to-texture gaussian shadows with a retained
//! bounded cache.
//!
//! `ShadowNode` follows CSS/Figma box-shadow semantics, mirroring the CPU
//! rasterizer's `_draw_shadow`:
//!
//! - The silhouette is the shadow's box grown by `spread` on every side,
//!   with corner radius `radius + spread` (clamped to half the grown size).
//! - `blur_radius` is the 3-sigma extent of the gaussian: `sigma =
//!   blur_radius / 3`, and the discrete kernel spans `ceil(3 * sigma)`
//!   taps per side, normalized over the full kernel — identical to the
//!   rasterizer's `_gaussian_blur_mask`.
//! - The blurred silhouette is rendered to an offscreen texture (silhouette
//!   pass, then separable horizontal + vertical blur passes) and cached by
//!   `(width, height, radius, blur_radius, spread)` — position, offset, and
//!   color are draw-time attributes and never part of the cache key. The
//!   cache is a bounded LRU over entries and bytes (the #416 retained
//!   texture pattern).
//!
//! Bounds (stage F): the gaussian kernel and the silhouette texture have hard
//! dimension caps, so hostile scene JSON cannot drive unbounded compute or
//! GPU memory; over-budget frames fail with actionable errors, never a
//! silent unbounded upload.

use crate::error::RenderError;

/// Maximum supported `blur_radius` in pixels (257 gaussian taps per axis).
pub const MAX_SHADOW_BLUR_RADIUS: f64 = 128.0;

/// Maximum shadow texture dimension per axis.
pub const MAX_SHADOW_TEXTURE_DIM: u64 = 4096;

/// Maximum entries in the shadow silhouette cache.
pub const SHADOW_CACHE_MAX_ENTRIES: usize = 64;

/// Default shadow silhouette cache budget in bytes.
pub const SHADOW_CACHE_DEFAULT_BUDGET_BYTES: u64 = 64 * 1024 * 1024;

/// The cache key for one blurred shadow silhouette. Position, offset, and
/// color are excluded on purpose: silhouettes are parametric and shared.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ShadowParams {
    pub width: f64,
    pub height: f64,
    pub radius: f64,
    pub blur_radius: f64,
    pub spread: f64,
}

impl ShadowParams {
    pub fn new(
        width: f64,
        height: f64,
        radius: f64,
        blur_radius: f64,
        spread: f64,
    ) -> ShadowParams {
        ShadowParams {
            width,
            height,
            radius,
            blur_radius,
            spread,
        }
    }

    /// The gaussian sigma implied by `blur_radius` (CSS semantics:
    /// blur_radius is the 3-sigma extent).
    pub fn sigma(&self) -> f64 {
        let _ = self.blur_radius;
        todo!("RUST-05: shadow gaussian sigma")
    }

    /// The offscreen texture size for this silhouette: the spread-grown box
    /// plus the blur margin (`ceil(blur + 2 + |spread|)`, the CPU
    /// rasterizer's margin).
    pub fn texture_size(&self) -> Result<(u32, u32), RenderError> {
        let _ = (
            self.width,
            self.height,
            self.radius,
            self.blur_radius,
            self.spread,
        );
        todo!("RUST-05: shadow texture size")
    }
}
