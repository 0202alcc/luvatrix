use crate::batch::{QuadBatch, INSTANCE_STRIDE, MAX_INSTANCES};
use crate::error::RenderError;
use crate::fnv1a64;
use luvatrix_scene::SceneDocument;

/// Headless scene renderer: renders scene v0 documents to an RGBA texture
/// and reads the frame back for checksum goldens. The CI lane is lavapipe
/// (software Vulkan); on macOS the same adapter selection prefers Metal.
///
/// Per stage B: one instanced quad batch per present, content offset applied
/// as a uniform transform (`set_content_offset` never rebuilds geometry),
/// Metal-first device selection, wgpu pinned at the workspace's version.
pub struct HeadlessRenderer {
    pub(crate) adapter_name: String,
    pub(crate) width: u32,
    pub(crate) height: u32,
    pub(crate) device: wgpu::Device,
    pub(crate) queue: wgpu::Queue,
    pub(crate) pipeline: wgpu::RenderPipeline,
    pub(crate) uniform_buffer: wgpu::Buffer,
    pub(crate) instance_buffer: wgpu::Buffer,
    pub(crate) output_texture: wgpu::Texture,
    pub(crate) content_offset: (f64, f64),
    pub(crate) batch: Option<QuadBatch>,
}

impl HeadlessRenderer {
    /// Create a renderer for a fixed pixel size, headless (no surface).
    ///
    /// Fails with an actionable error when no adapter is available — the
    /// headless gate never skips silently.
    pub fn new(width: u32, height: u32) -> Result<HeadlessRenderer, RenderError> {
        todo!("RUST-03 green commit: headless device setup and pipeline creation")
    }

    /// Present a scene document: builds the quad batch and renders one
    /// instanced draw into the output texture with the current content
    /// offset.
    pub fn present(&mut self, document: &SceneDocument) -> Result<(), RenderError> {
        todo!("RUST-03 green commit: encode the instanced render pass")
    }

    /// Transform-only revision (retained scroll): updates the content-offset
    /// uniform without rebuilding any geometry. The next `present` of the
    /// same frame reuses its batch unchanged.
    pub fn set_content_offset(&mut self, x: f64, y: f64) -> Result<(), RenderError> {
        todo!("RUST-03 green commit: uniform-only content offset update")
    }

    /// Read the presented frame back as tight RGBA bytes (row padding from
    /// the buffer copy is unpacked).
    pub fn frame_rgba(&self) -> Result<Vec<u8>, RenderError> {
        todo!("RUST-03 green commit: texture readback with row unpacking")
    }

    /// FNV-1a checksum of the presented frame — the stage A golden gate.
    pub fn checksum(&self) -> Result<u64, RenderError> {
        Ok(fnv1a64(&self.frame_rgba()?))
    }

    /// The adapter this renderer runs on (reported for gate evidence).
    pub fn adapter_name(&self) -> &str {
        &self.adapter_name
    }

    /// The current batch's geometry digest; equal across transform-only
    /// revisions.
    pub fn geometry_digest(&self) -> Result<u64, RenderError> {
        self.batch
            .as_ref()
            .map(|batch| batch.geometry_digest())
            .ok_or(RenderError::NotPresented)
    }
}

pub(crate) fn request_adapter(
    instance: &wgpu::Instance,
    metal_first: bool,
) -> Result<wgpu::Adapter, RenderError> {
    todo!("RUST-03 green commit: Metal-first adapter selection with fallback")
}

pub(crate) fn uniform_bytes(
    logical_width: f32,
    logical_height: f32,
    content_offset: (f64, f64),
) -> [u8; 16] {
    let _ = (
        logical_width,
        logical_height,
        content_offset,
        INSTANCE_STRIDE,
        MAX_INSTANCES,
    );
    todo!("RUST-03 green commit: frame uniform packing")
}
