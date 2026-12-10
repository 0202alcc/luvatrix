//! `luvatrix-runtime` — the Luvatrix runtime renderer core.
//!
//! Renders scene format v0 documents (`luvatrix-scene`) with wgpu:
//! one instanced quad batch per present, rounded-rect and circle shapes as
//! signed-distance coverage in the fragment stage (the same shape model the
//! Metal target draws today), content offset applied as a uniform transform
//! so retained scroll revisions never rebuild geometry.
//!
//! This row (RUST-03) covers clear, rect, rounded_rect, and circle fills on
//! the headless lane (lavapipe in CI, Metal on macOS); text, images, and
//! shadows land in RUST-04/RUST-05. No unsafe code outside wgpu's own safe
//! API, no networking, bounded instance counts per present.

pub mod batch;
pub mod checksum;
pub mod error;
pub mod headless;
pub mod interactions;
pub mod windowed;

pub use batch::{QuadBatch, MAX_INSTANCES};
pub use checksum::fnv1a64;
pub use error::RenderError;
pub use headless::HeadlessRenderer;
pub use interactions::{
    AppliedAction, DispatchOutcome, InteractionEvent, InteractionInterpreter, InteractionsError,
};
pub use windowed::WindowedRenderer;
