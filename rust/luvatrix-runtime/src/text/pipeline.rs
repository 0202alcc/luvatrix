//! The wgpu glyph pass: one draw call per text node per atlas page.
//!
//! Glyph quads are instanced (logical-px rect + UV + color per instance)
//! sampling the R8 atlas page for the node's font/size/weight; the
//! rasters are produced at device resolution (the display/logical scale)
//! but placed in logical units, and the frame uniform carries the scene's
//! logical dims + logical content offset — the same transform the shape
//! pass uses, so retained-scroll revisions translate text too.
//!
//! GPU memory stays bounded with the CPU registry: page textures exist
//! only for resident atlas keys, and keys evicted from the registry drop
//! their textures at the next prepare.

use super::atlas::{AtlasRegistry, GlyphAtlasKey, ATLAS_SIZE, MAX_TEXT_ATLASES};
use super::font::TextError;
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

struct PageTexture {
    texture: wgpu::Texture,
    bind_group: wgpu::BindGroup,
}

pub struct TextPipeline {
    pub(crate) pipeline: wgpu::RenderPipeline,
    bind_group_layout: wgpu::BindGroupLayout,
    sampler: wgpu::Sampler,
    instance_buffer: wgpu::Buffer,
    textures: HashMap<(GlyphAtlasKey, usize), PageTexture>,
    uniform_buffer: wgpu::Buffer,
}

impl TextPipeline {
    /// Create the glyph pipeline for a target format. The frame uniform
    /// is owned here (same layout as the shape pass) so the text pass
    /// carries the same content-offset transform.
    pub fn new(device: &wgpu::Device, target_format: wgpu::TextureFormat) -> TextPipeline {
        let uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix text frame uniform"),
            size: 16,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let bind_group_layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("luvatrix text layout"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::VERTEX,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: wgpu::BufferSize::new(16),
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });
        let sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("luvatrix atlas sampler"),
            address_mode_u: wgpu::AddressMode::ClampToEdge,
            address_mode_v: wgpu::AddressMode::ClampToEdge,
            address_mode_w: wgpu::AddressMode::ClampToEdge,
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            ..Default::default()
        });
        let instance_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix glyph instances"),
            size: (MAX_GLYPH_INSTANCES * GLYPH_INSTANCE_STRIDE as usize) as u64,
            usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let shader = device.create_shader_module(wgpu::include_wgsl!("text.wgsl"));
        let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("luvatrix text pipeline layout"),
            bind_group_layouts: &[Some(&bind_group_layout)],
            immediate_size: 0,
        });
        let vertex_buffers = wgpu::VertexBufferLayout {
            array_stride: u64::from(GLYPH_INSTANCE_STRIDE),
            step_mode: wgpu::VertexStepMode::Instance,
            attributes: &[
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x4,
                    offset: 0,
                    shader_location: 0,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Float32x4,
                    offset: 16,
                    shader_location: 1,
                },
                wgpu::VertexAttribute {
                    format: wgpu::VertexFormat::Unorm8x4,
                    offset: 32,
                    shader_location: 2,
                },
            ],
        };
        let pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("luvatrix text pipeline"),
            layout: Some(&pipeline_layout),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: Some("vs_main"),
                compilation_options: Default::default(),
                buffers: &[Some(vertex_buffers)],
            },
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleStrip,
                ..Default::default()
            },
            depth_stencil: None,
            multisample: Default::default(),
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: Some("fs_main"),
                compilation_options: Default::default(),
                targets: &[Some(wgpu::ColorTargetState {
                    format: target_format,
                    blend: Some(wgpu::BlendState {
                        color: wgpu::BlendComponent {
                            src_factor: wgpu::BlendFactor::One,
                            dst_factor: wgpu::BlendFactor::OneMinusSrcAlpha,
                            operation: wgpu::BlendOperation::Add,
                        },
                        alpha: wgpu::BlendComponent {
                            src_factor: wgpu::BlendFactor::One,
                            dst_factor: wgpu::BlendFactor::OneMinusSrcAlpha,
                            operation: wgpu::BlendOperation::Add,
                        },
                    }),
                    write_mask: wgpu::ColorWrites::ALL,
                })],
            }),
            multiview_mask: None,
            cache: None,
        });
        TextPipeline {
            pipeline,
            bind_group_layout,
            sampler,
            instance_buffer,
            textures: HashMap::new(),
            uniform_buffer,
        }
    }

    /// Write the text frame uniform. Glyph quads are logical-space
    /// (`layout_scene_node` rasterizes at the display/logical scale and
    /// converts placement back to logical units), so the uniform carries
    /// the scene's logical dims plus the logical content offset — the
    /// same transform the shape pass uses.
    pub fn write_frame_uniform(
        &self,
        queue: &wgpu::Queue,
        logical_width: f32,
        logical_height: f32,
        content_offset: (f64, f64),
    ) {
        let uniform = crate::headless::uniform_bytes(logical_width, logical_height, content_offset);
        queue.write_buffer(&self.uniform_buffer, 0, &uniform);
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
        let total_glyphs: usize = nodes.iter().map(|node| node.glyphs.len()).sum();
        if total_glyphs > MAX_GLYPH_INSTANCES {
            return Err(TextError(format!(
                "frame has {total_glyphs} glyph instances, over the {MAX_GLYPH_INSTANCES} cap"
            )));
        }

        // A single present must keep every atlas key it touches resident:
        // place_glyph's LRU eviction must never drop a key this frame still
        // draws (the Bugbot silent-drop finding), so frames needing more
        // distinct font/size/weight atlases than the cap fail loudly —
        // the same bounded-memory contract the per-key page cap enforces.
        let mut frame_keys: std::collections::HashSet<GlyphAtlasKey> =
            std::collections::HashSet::new();
        for node in nodes {
            for glyph in node.glyphs {
                frame_keys.insert(GlyphAtlasKey {
                    font: glyph.source.clone(),
                    size_px: glyph.size_px,
                    weight: glyph.weight,
                });
            }
        }
        if frame_keys.len() > MAX_TEXT_ATLASES {
            return Err(TextError(format!(
                "frame touches {} distinct font/size/weight atlases, over the \
                 {MAX_TEXT_ATLASES} resident cap; reduce live font variants per frame or \
                 raise MAX_TEXT_ATLASES",
                frame_keys.len()
            )));
        }

        // Pass 1: place glyphs, grouping per (node, atlas key, page).
        struct GroupBuilder {
            node_index: usize,
            key: GlyphAtlasKey,
            page: usize,
            first_instance: u32,
            count: u32,
        }
        let mut instance_bytes: Vec<u8> =
            Vec::with_capacity(total_glyphs * GLYPH_INSTANCE_STRIDE as usize);
        let mut groups: Vec<GroupBuilder> = Vec::new();
        for (node_index, node) in nodes.iter().enumerate() {
            // Group this node's glyphs by (atlas key, page) first, then emit
            // each group's instances as one contiguous range. Appending in
            // glyph order would corrupt the per-group [first, first + count)
            // draw ranges whenever a node interleaves keys — mixed-font
            // nodes do exactly that (the Bugbot contiguity finding).
            let mut node_groups: Vec<(GlyphAtlasKey, usize, Vec<&super::layout::LaidGlyph>)> =
                Vec::new();
            for glyph in node.glyphs {
                let key = GlyphAtlasKey {
                    font: glyph.source.clone(),
                    size_px: glyph.size_px,
                    weight: glyph.weight,
                };
                let placement = registry.place_glyph(&key, glyph.glyph_id, &glyph.image)?;
                let existing = node_groups
                    .iter()
                    .position(|(k, p, _)| *k == key && *p == placement.page);
                match existing {
                    Some(index) => node_groups[index].2.push(glyph),
                    None => node_groups.push((key, placement.page, vec![glyph])),
                }
            }
            for (key, page, glyphs) in node_groups {
                let first_instance = (instance_bytes.len() / GLYPH_INSTANCE_STRIDE as usize) as u32;
                let mut count = 0u32;
                for glyph in glyphs {
                    // Re-place (cached placement) so each instance carries UVs.
                    let placement = registry.place_glyph(&key, glyph.glyph_id, &glyph.image)?;
                    push_glyph_instance(&mut instance_bytes, glyph, &placement, node.color);
                    count += 1;
                }
                groups.push(GroupBuilder {
                    node_index,
                    key,
                    page,
                    first_instance,
                    count,
                });
            }
        }

        // Pass 2: upload dirty pages (create textures as needed) and prune
        // textures whose atlas key was evicted from the registry.
        for (key, page) in registry.dirty_pages().to_vec() {
            if !self.textures.contains_key(&(key.clone(), page)) {
                let texture = device.create_texture(&wgpu::TextureDescriptor {
                    label: Some("luvatrix atlas page"),
                    size: wgpu::Extent3d {
                        width: ATLAS_SIZE,
                        height: ATLAS_SIZE,
                        depth_or_array_layers: 1,
                    },
                    mip_level_count: 1,
                    sample_count: 1,
                    dimension: wgpu::TextureDimension::D2,
                    format: wgpu::TextureFormat::R8Unorm,
                    usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
                    view_formats: &[],
                    texture_binding_view_dimension: None,
                });
                let view = texture.create_view(&wgpu::TextureViewDescriptor::default());
                let bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("luvatrix text bind group"),
                    layout: &self.bind_group_layout,
                    entries: &[
                        wgpu::BindGroupEntry {
                            binding: 0,
                            resource: self.uniform_buffer.as_entire_binding(),
                        },
                        wgpu::BindGroupEntry {
                            binding: 1,
                            resource: wgpu::BindingResource::TextureView(&view),
                        },
                        wgpu::BindGroupEntry {
                            binding: 2,
                            resource: wgpu::BindingResource::Sampler(&self.sampler),
                        },
                    ],
                });
                // The bind group keeps the view alive on its own.
                self.textures.insert(
                    (key.clone(), page),
                    PageTexture {
                        texture,
                        bind_group,
                    },
                );
            }
            let texture = self
                .textures
                .get(&(key.clone(), page))
                .expect("texture ensured above")
                .texture
                .clone();
            let Some(pixels) = registry.page_pixels(&key, page) else {
                continue;
            };
            queue.write_texture(
                wgpu::TexelCopyTextureInfo {
                    texture: &texture,
                    mip_level: 0,
                    origin: wgpu::Origin3d::ZERO,
                    aspect: wgpu::TextureAspect::All,
                },
                pixels,
                wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(ATLAS_SIZE),
                    rows_per_image: Some(ATLAS_SIZE),
                },
                wgpu::Extent3d {
                    width: ATLAS_SIZE,
                    height: ATLAS_SIZE,
                    depth_or_array_layers: 1,
                },
            );
        }
        registry.mark_uploaded();
        self.textures.retain(|(key, _), _| registry.contains(key));

        queue.write_buffer(&self.instance_buffer, 0, &instance_bytes);

        let draw_groups = groups
            .into_iter()
            .map(|group| TextDrawGroup {
                node_index: group.node_index,
                key: group.key,
                page: group.page,
                first_instance: group.first_instance,
                instance_count: group.count,
            })
            .collect();
        Ok(draw_groups)
    }

    /// Issue the text draws inside the scene render pass; returns the
    /// number of draw calls issued.
    pub fn draw(&self, pass: &mut wgpu::RenderPass<'_>, groups: &[TextDrawGroup]) -> usize {
        pass.set_pipeline(&self.pipeline);
        pass.set_vertex_buffer(0, self.instance_buffer.slice(..));
        let mut draw_calls = 0;
        for group in groups {
            let key = (group.key.clone(), group.page);
            let Some(page_texture) = self.textures.get(&key) else {
                continue;
            };
            pass.set_bind_group(0, &page_texture.bind_group, &[]);
            let first = group.first_instance;
            let count = group.instance_count;
            pass.draw(0..4, first..first + count);
            draw_calls += 1;
        }
        draw_calls
    }
}

fn push_glyph_instance(
    bytes: &mut Vec<u8>,
    glyph: &super::layout::LaidGlyph,
    placement: &super::atlas::AtlasPlacement,
    color: Rgba,
) {
    bytes.extend_from_slice(&(glyph.x as f32).to_le_bytes());
    bytes.extend_from_slice(&(glyph.y as f32).to_le_bytes());
    bytes.extend_from_slice(&(glyph.width as f32).to_le_bytes());
    bytes.extend_from_slice(&(glyph.height as f32).to_le_bytes());
    bytes.extend_from_slice(&placement.u.0.to_le_bytes());
    bytes.extend_from_slice(&placement.v.0.to_le_bytes());
    bytes.extend_from_slice(&placement.u.1.to_le_bytes());
    bytes.extend_from_slice(&placement.v.1.to_le_bytes());
    bytes.extend_from_slice(&[color.0, color.1, color.2, color.3]);
}
