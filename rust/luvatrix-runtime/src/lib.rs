//! `luvatrix-runtime` — the Luvatrix runtime renderer core.
//!
//! Renders scene format v0 documents (`luvatrix-scene`) with wgpu:
//! one instanced quad batch per present, rounded-rect and circle shapes as
//! signed-distance coverage in the fragment stage (the same shape model the
//! Metal target draws today), content offset applied as a uniform transform
//! so retained scroll revisions never rebuild geometry.
//!
//! RUST-03 covered clear, rect, rounded_rect, and circle fills on the
//! headless lane (lavapipe in CI, Metal on macOS). This row (RUST-05) adds:
//! - `images`: scene image nodes sampling from the `id -> hash -> bytes`
//!   asset table with opacity, textures uploaded once and retained in a
//!   bounded LRU cache;
//! - `shadows`: shadow nodes as render-to-texture gaussians with CSS/Figma
//!   blur/spread/offset semantics and a retained bounded silhouette cache;
//! - `transform`: per-node rotation matching the CPU rasterizer's rotated
//!   mask placement exactly (shared Pillow-measured fixtures);
//! - `interactions`: the data-driven interaction interpreter (RUST-06) —
//!   trigger dispatch and state mutation over the scene's interaction
//!   tables, producing a new frame revision per action.
//!
//! Text glyphs land in RUST-04 on top of the same textured-quad pipeline.
//! No unsafe code outside wgpu's own safe API, no networking, bounded
//! instance counts and texture memory per present.

pub mod batch;
pub mod checksum;
pub mod error;
pub mod headless;
pub mod images;
pub mod interactions;
pub mod shadows;
pub mod text;
pub mod transform;
pub mod windowed;

/// Whether this runtime draws Figma strokes on shape nodes (weight,
/// color, alignment). The parity gates probe this surface to decide
/// between comparing drawn strokes and the fail-closed zeroing
/// substitution on older builds — an older bridge (method absent)
/// reports no support.
pub const STROKE_SHAPES_SUPPORTED: bool = true;

pub use batch::{DrawSegment, SceneBatch, MAX_INSTANCES};
pub use checksum::fnv1a64;
pub use error::RenderError;
#[cfg(target_arch = "wasm32")]
pub use headless::take_wasm_uncaptured_error;
pub use headless::{CacheStats, HeadlessRenderer};
pub use images::{AssetTable, ImageAsset, TexturedQuad};
pub use interactions::{
    AppliedAction, DispatchOutcome, InteractionEvent, InteractionInterpreter, InteractionsError,
};
pub use shadows::ShadowParams;
pub use transform::Rotation;
pub use windowed::WindowedRenderer;
