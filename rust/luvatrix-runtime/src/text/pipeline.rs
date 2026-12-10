//! The wgpu glyph pass: one draw call per text node per atlas page.
//!
//! Glyph quads are instanced (rect + UV + color per instance) sampling the
//! R8 atlas page for the node's font/size/weight; the frame uniform
//! (logical size + content offset) is shared with the shape pipeline so
//! retained-scroll revisions translate text as a transform too.

use super::atlas::{AtlasRegistry, GlyphAtlasKey};
use super::font::TextError;
use crate::fnv1a64;
use luvatrix_scene::Rgba;
use std::collections::HashMap;

/// Instance stride: rect (f32x4) + uv (f32x4) + color (unorm8x4).
pub const GLYPH_INSTANCE_STRIDE: u32 = 36;

/// Glyph instances are bounded per present, like the quad path.
pub const MAX_GLYPH_INSTANCES: usize = 262_144;

#[derive(Debug, Clone, Copy, Default)]
pub struct PresentTextStats {
    /// Draw calls issued for text (one per node per atlas page).
    pub text_draw_calls: usize,
    /// Glyph quads submitted.
    pub text_glyphs: usize,
    /// Distinct font/size/weight atlases touched.
    pub text_atlas_keys: usize,
}

/// One node's draw: a contiguous instance range in one atlas page.
#[derive(Debug, Clone)]
pub struct TextDrawGroup {
    pub node_index: usize,
    pub key: GlyphAtlasKey,
    pub page: usize,
    pub first_instance: u32,
    pub instance_count: u32,
}

/// One node's laid glyphs plus its node color, the prepare input.
pub struct NodeGlyphs<'a> {
    pub glyphs: &'a [super::layout::LaidGlyph],
    pub color: Rgba,
}

pub struct TextPipeline {
    pub(crate) pipeline: wgpu::RenderPipeline,
    bind_group_layout: wgpu::BindGroupLayout,
    sampler: wgpu::Sampler,
    instance_buffer: wgpu::Buffer,
    textures: HashMap<(GlyphAtlasKey, usize), (wgpu::Texture, wgpu::TextureView, wgpu::BindGroup)>,
}

impl TextPipeline {
    /// Create the glyph pipeline for a target format.
    pub fn new(device: &wgpu::Device, target_format: wgpu::TextureFormat) -> TextPipeline {
        todo!("green")
    }

    /// Place the nodes' glyphs into the atlas, upload dirty pages, and
    /// build per-node draw groups. One draw call per node per page.
    pub fn prepare(
        &mut self,
        device: &wgpu::Device,
        queue: &wgpu::Queue,
        registry: &mut AtlasRegistry,
        nodes: &[NodeGlyphs<'_>],
    ) -> Result<Vec<TextDrawGroup>, TextError> {
        todo!("green")
    }

    /// Issue the text draws inside the scene render pass; returns the
    /// number of draw calls issued.
    pub fn draw<'pass>(
        &'pass self,
        pass: &mut wgpu::RenderPass<'pass>,
        groups: &'pass [TextDrawGroup],
    ) -> usize {
        let _ = fnv1a64(&[]);
        todo!("green")
    }
}
