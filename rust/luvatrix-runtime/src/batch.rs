use crate::error::RenderError;
use luvatrix_scene::{SceneFrame, SceneNode};

/// Bounded quad capacity per present (stage F): a frame over this limit is
/// rejected with `TooManyQuads`, never an unbounded upload.
pub const MAX_INSTANCES: usize = 65_536;

/// Byte stride of one quad instance in the vertex buffer.
pub const INSTANCE_STRIDE: u32 = 32;

/// Shape kinds encoded into the instance stream; the fragment stage switches
/// on these (rect is the rounded-rect SDF with radius 0).
pub const KIND_RECT: u32 = 0;
pub const KIND_ROUNDED: u32 = 1;
pub const KIND_CIRCLE: u32 = 2;

/// One instanced quad batch built from a scene frame: the clear color plus
/// the packed instance bytes, and a geometry digest that changes only when
/// geometry changes — content-offset revisions leave it untouched.
#[derive(Debug)]
pub struct QuadBatch {
    clear_color: [f32; 4],
    instance_bytes: Vec<u8>,
    geometry_digest: u64,
}

impl QuadBatch {
    /// Build the batch for a frame, preserving the frame's node order (the
    /// scene parser's stable z-index sort already ran; within equal z the
    /// emission order draws back to front).
    ///
    /// Scope rules for this row: `Clear` must be the first node; `Rect`,
    /// `RoundedRect`, and `Circle` fills are supported (stroke_width > 0 is
    /// out of scope and errors rather than silently dropping the stroke);
    /// `Text`, `Image`, `Shadow`, and `ShaderRect` belong to RUST-04/05.
    pub fn build(frame: &SceneFrame) -> Result<QuadBatch, RenderError> {
        todo!("RUST-03 green commit: map scene nodes into the packed instance stream")
    }

    pub fn clear_color(&self) -> [f32; 4] {
        self.clear_color
    }

    pub fn instance_bytes(&self) -> &[u8] {
        &self.instance_bytes
    }

    /// FNV-1a over the packed instances: equal digests mean identical
    /// geometry, which is what the retained-scroll contract asserts.
    pub fn geometry_digest(&self) -> u64 {
        self.geometry_digest
    }

    pub fn instance_count(&self) -> usize {
        self.instance_bytes.len() / INSTANCE_STRIDE as usize
    }
}

fn push_instance(
    bytes: &mut Vec<u8>,
    x: f32,
    y: f32,
    width: f32,
    height: f32,
    kind: u32,
    radius: f32,
    color: [u8; 4],
) {
    bytes.extend_from_slice(&x.to_le_bytes());
    bytes.extend_from_slice(&y.to_le_bytes());
    bytes.extend_from_slice(&width.to_le_bytes());
    bytes.extend_from_slice(&height.to_le_bytes());
    bytes.extend_from_slice(&kind.to_le_bytes());
    bytes.extend_from_slice(&radius.to_le_bytes());
    bytes.extend_from_slice(&color);
    bytes.extend_from_slice(&[0u8; 4]);
}

fn is_clear_first(nodes: &[SceneNode]) -> Result<bool, RenderError> {
    todo!("RUST-03 green commit: clear-node placement rule")
}
