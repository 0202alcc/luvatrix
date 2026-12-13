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
//!   rasterizer's `_gaussian_blur_mask` (including its zero-padding at the
//!   patch edges, reproduced here by skipping out-of-bounds taps).
//! - The blurred silhouette is rendered to an offscreen texture (silhouette
//!   pass, then separable horizontal + vertical blur passes) and cached by
//!   `(width, height, radius, blur_radius, spread)` — position, offset, and
//!   color are draw-time attributes and never part of the cache key. The
//!   cache is a bounded LRU over entries and bytes (the #416 retained
//!   texture pattern).
//! - A spread that consumes the box (`width + 2 * spread <= 0`) paints
//!   nothing, per CSS semantics; the CPU rasterizer degenerates to a full
//!   patch there and that quirk is intentionally not reproduced.
//!
//! Bounds (stage F): the gaussian kernel and the silhouette texture have hard
//! dimension caps, so hostile scene JSON cannot drive unbounded compute or
//! GPU memory; over-budget frames fail with actionable errors, never a
//! silent unbounded upload.

use crate::error::RenderError;
use std::collections::{HashMap, VecDeque};

/// Maximum supported `blur_radius` in pixels (257 gaussian taps per axis).
pub const MAX_SHADOW_BLUR_RADIUS: f64 = 128.0;

/// Maximum shadow texture dimension per axis.
pub const MAX_SHADOW_TEXTURE_DIM: u64 = 4096;

/// Maximum entries in the shadow silhouette cache.
pub const SHADOW_CACHE_MAX_ENTRIES: usize = 64;

/// Default shadow silhouette cache budget in bytes.
pub const SHADOW_CACHE_DEFAULT_BUDGET_BYTES: u64 = 64 * 1024 * 1024;

/// Byte stride of one shadow quad instance in the vertex buffer.
pub(crate) const SHADOW_INSTANCE_STRIDE: u32 = 20;

/// The gaussian sigma below which the CPU rasterizer skips the blur
/// entirely (`_gaussian_blur_mask` returns its input unchanged).
const BLUR_EPSILON: f64 = 0.05;

/// The cache key for one blurred shadow silhouette. Position, offset, and
/// color are excluded on purpose: silhouettes are parametric and shared.
/// The key is the exact bit pattern of the params (f64 fields cannot be
/// `Eq`, so the bits stand in).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
struct ShadowKey([u64; 5]);

impl ShadowKey {
    fn of(params: &ShadowParams) -> ShadowKey {
        ShadowKey([
            params.width.to_bits(),
            params.height.to_bits(),
            params.radius.to_bits(),
            params.blur_radius.to_bits(),
            params.spread.to_bits(),
        ])
    }
}

/// The cacheable silhouette parameters (the public form of the key).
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
        self.blur_radius / 3.0
    }

    /// The offscreen texture size for this silhouette: the spread-grown box
    /// plus the blur margin (`ceil(blur + 2 + |spread|)`, the CPU
    /// rasterizer's margin).
    pub fn texture_size(&self) -> Result<(u32, u32), RenderError> {
        if !self.blur_radius.is_finite() || self.blur_radius > MAX_SHADOW_BLUR_RADIUS {
            return Err(RenderError::ShadowBlurUnsupported {
                blur_radius: self.blur_radius,
                max: MAX_SHADOW_BLUR_RADIUS,
            });
        }
        let margin = blur_margin(self.blur_radius, self.spread);
        let width = (self.width + 2.0 * self.spread).ceil() + 2.0 * margin;
        let height = (self.height + 2.0 * self.spread).ceil() + 2.0 * margin;
        if !width.is_finite()
            || !height.is_finite()
            || width as u64 > MAX_SHADOW_TEXTURE_DIM
            || height as u64 > MAX_SHADOW_TEXTURE_DIM
        {
            return Err(RenderError::ShadowTextureTooLarge {
                width: width as u64,
                height: height as u64,
                max: MAX_SHADOW_TEXTURE_DIM,
            });
        }
        Ok((width as u32, height as u32))
    }
}

/// `ceil(blur + 2 + |spread|)` — the rasterizer's margin around the grown
/// silhouette.
fn blur_margin(blur_radius: f64, spread: f64) -> f64 {
    (blur_radius + 2.0 + spread.abs()).ceil()
}

/// Where a shadow node's silhouette quad lands in content space, plus its
/// cache params. `None` when a negative spread consumes the box (CSS
/// vanish semantics — nothing is drawn and nothing is cached).
#[derive(Debug, Clone, Copy)]
pub(crate) struct ShadowPlacement {
    pub dest_x: f64,
    pub dest_y: f64,
    pub tex_width: u32,
    pub tex_height: u32,
    pub params: ShadowParams,
}

pub(crate) fn place_shadow(
    x: f64,
    y: f64,
    offset_x: f64,
    offset_y: f64,
    params: ShadowParams,
) -> Result<Option<ShadowPlacement>, RenderError> {
    // The kernel cap applies even to vanished shadows: fail closed on the
    // compute bound before anything else.
    if !params.blur_radius.is_finite() || params.blur_radius > MAX_SHADOW_BLUR_RADIUS {
        return Err(RenderError::ShadowBlurUnsupported {
            blur_radius: params.blur_radius,
            max: MAX_SHADOW_BLUR_RADIUS,
        });
    }
    if params.width + 2.0 * params.spread <= 0.0 || params.height + 2.0 * params.spread <= 0.0 {
        return Ok(None);
    }
    let (tex_width, tex_height) = params.texture_size()?;
    let margin = blur_margin(params.blur_radius, params.spread);
    Ok(Some(ShadowPlacement {
        dest_x: x + offset_x - margin,
        dest_y: y + offset_y - margin,
        tex_width,
        tex_height,
        params,
    }))
}

/// One cached blurred silhouette with its ready draw bind group.
struct ShadowEntry {
    _texture: wgpu::Texture,
    bind_group: wgpu::BindGroup,
    bytes: u64,
}

struct ShadowCache {
    entries: HashMap<ShadowKey, ShadowEntry>,
    order: VecDeque<ShadowKey>,
    bytes: u64,
    budget: u64,
    builds: u64,
}

impl ShadowCache {
    fn new(budget: u64) -> ShadowCache {
        ShadowCache {
            entries: HashMap::new(),
            order: VecDeque::new(),
            bytes: 0,
            budget,
            builds: 0,
        }
    }

    fn stats(&self) -> crate::headless::CacheStats {
        crate::headless::CacheStats {
            entries: self.entries.len(),
            bytes: self.bytes,
            builds: self.builds,
        }
    }

    fn touch(&mut self, key: &ShadowKey) {
        if let Some(index) = self.order.iter().position(|k| k == key) {
            self.order.remove(index);
        }
        self.order.push_back(*key);
    }

    /// Evict least-recently-used silhouettes the frame does not need until
    /// the invariants hold; the budget pre-check in `ensure_textures`
    /// proves the needed set fits.
    fn evict_unneeded(&mut self, needed: &[ShadowKey]) {
        while self.bytes > self.budget || self.entries.len() > SHADOW_CACHE_MAX_ENTRIES {
            let mut victim = None;
            for index in 0..self.order.len() {
                if !needed.contains(&self.order[index]) {
                    victim = Some(index);
                    break;
                }
            }
            let Some(index) = victim else { return };
            let key = self.order.remove(index).expect("index within order");
            if let Some(entry) = self.entries.remove(&key) {
                self.bytes -= entry.bytes;
            }
        }
    }
}

/// The shadow machinery: silhouette, blur, and draw pipelines over the
/// bounded silhouette cache. The blur is the rasterizer's exact discrete
/// kernel (normalized over the full kernel, zero-padding at the patch
/// edges) run as two separable render-to-texture passes.
pub(crate) struct ShadowRenderer {
    device: wgpu::Device,
    queue: wgpu::Queue,
    silhouette_pipeline: wgpu::RenderPipeline,
    blur_pipeline: wgpu::RenderPipeline,
    pub(crate) draw_pipeline: wgpu::RenderPipeline,
    blur_layout: wgpu::BindGroupLayout,
    draw_layout: wgpu::BindGroupLayout,
    nearest: wgpu::Sampler,
    silhouette_instance_buffer: wgpu::Buffer,
    blur_params_buffer: wgpu::Buffer,
    pub(crate) instance_buffer: wgpu::Buffer,
    cache: ShadowCache,
}

/// Blur pass parameters: sigma, taps, dir, texel, plus padding to 32
/// bytes. WebGL2 (the D6 fallback lane) rejects uniform bindings whose
/// size is not a multiple of 16 bytes — the downlevel
/// `BUFFER_BINDINGS_NOT_16_BYTE_ALIGNED` flag is absent on the GL
/// backend — so the struct pads to the multiple of 16 the wasm lane
/// requires. Native lanes read the same fields at the same offsets.
const BLUR_PARAMS_BYTES: u64 = 32;

/// Blur pass parameter sets padded to 256-byte alignment for the
/// dynamic-offset bind group (horizontal at 0, vertical at 256).
const BLUR_PARAM_SET_BYTES: u64 = 256;

impl ShadowRenderer {
    pub(crate) fn new(
        device: wgpu::Device,
        queue: wgpu::Queue,
        frame_layout: &wgpu::BindGroupLayout,
        target_format: wgpu::TextureFormat,
    ) -> ShadowRenderer {
        let silhouette_format = wgpu::TextureFormat::R8Unorm;
        let nearest = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("luvatrix shadow nearest sampler"),
            mag_filter: wgpu::FilterMode::Nearest,
            min_filter: wgpu::FilterMode::Nearest,
            mipmap_filter: wgpu::MipmapFilterMode::Nearest,
            ..Default::default()
        });
        let blur_layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("luvatrix shadow blur layout"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: true,
                        min_binding_size: wgpu::BufferSize::new(BLUR_PARAMS_BYTES),
                    },
                    count: None,
                },
            ],
        });
        let draw_layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("luvatrix shadow texture layout"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });
        let silhouette_pipeline = create_silhouette_pipeline(&device, silhouette_format);
        let blur_pipeline = create_blur_pipeline(&device, &blur_layout, silhouette_format);
        let draw_pipeline =
            create_shadow_draw_pipeline(&device, frame_layout, &draw_layout, target_format);
        let silhouette_instance_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix shadow silhouette instance"),
            size: 32,
            usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let blur_params_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix shadow blur params"),
            size: BLUR_PARAM_SET_BYTES * 2,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let instance_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix shadow quad instances"),
            size: (crate::MAX_INSTANCES * SHADOW_INSTANCE_STRIDE as usize) as u64,
            usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        ShadowRenderer {
            device,
            queue,
            silhouette_pipeline,
            blur_pipeline,
            draw_pipeline,
            blur_layout,
            draw_layout,
            nearest,
            silhouette_instance_buffer,
            blur_params_buffer,
            instance_buffer,
            cache: ShadowCache::new(SHADOW_CACHE_DEFAULT_BUDGET_BYTES),
        }
    }

    pub(crate) fn write_instances(&self, bytes: &[u8]) {
        if !bytes.is_empty() {
            self.queue.write_buffer(&self.instance_buffer, 0, bytes);
        }
    }

    pub(crate) fn set_budget(&mut self, budget: u64) {
        self.cache.budget = budget;
    }

    pub(crate) fn stats(&self) -> crate::headless::CacheStats {
        self.cache.stats()
    }

    /// Make sure every silhouette the frame references is resident,
    /// rendering to texture on miss and evicting least-recently-used
    /// unneeded entries when over the budget.
    pub(crate) fn ensure_textures(&mut self, params: &[ShadowParams]) -> Result<(), RenderError> {
        let mut needed_keys: Vec<ShadowKey> = Vec::new();
        let mut needed_params: Vec<ShadowParams> = Vec::new();
        let mut needed_bytes = 0u64;
        for param in params {
            let key = ShadowKey::of(param);
            if needed_keys.contains(&key) {
                continue;
            }
            let (width, height) = param.texture_size()?;
            needed_keys.push(key);
            needed_params.push(*param);
            needed_bytes += u64::from(width) * u64::from(height);
        }
        if needed_bytes > self.cache.budget {
            return Err(RenderError::TextureBudgetExceeded {
                needed: needed_bytes,
                budget: self.cache.budget,
            });
        }
        if needed_keys.len() > SHADOW_CACHE_MAX_ENTRIES {
            return Err(RenderError::TextureBudgetExceeded {
                needed: needed_keys.len() as u64,
                budget: SHADOW_CACHE_MAX_ENTRIES as u64,
            });
        }

        for (key, param) in needed_keys.iter().zip(needed_params.iter()) {
            if self.cache.entries.contains_key(key) {
                self.cache.touch(key);
                continue;
            }
            self.build_silhouette(param)?;
            self.cache.evict_unneeded(&needed_keys);
        }
        Ok(())
    }

    /// Render one blurred silhouette to texture: the spread-grown rounded
    /// box (silhouette pass), then the separable gaussian (horizontal into a
    /// scratch texture, vertical back into the cached one).
    fn build_silhouette(&mut self, params: &ShadowParams) -> Result<(), RenderError> {
        let (tex_width, tex_height) = params.texture_size()?;
        let margin = blur_margin(params.blur_radius, params.spread);
        let shape_width = params.width + 2.0 * params.spread;
        let shape_height = params.height + 2.0 * params.spread;
        let radius =
            (params.radius + params.spread).clamp(0.0, shape_width.min(shape_height) / 2.0);

        let usage = wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING;
        let make_texture = |label: &str| {
            self.device.create_texture(&wgpu::TextureDescriptor {
                label: Some(label),
                size: wgpu::Extent3d {
                    width: tex_width,
                    height: tex_height,
                    depth_or_array_layers: 1,
                },
                mip_level_count: 1,
                sample_count: 1,
                dimension: wgpu::TextureDimension::D2,
                format: wgpu::TextureFormat::R8Unorm,
                usage,
                view_formats: &[],
                texture_binding_view_dimension: None,
            })
        };
        let final_texture = make_texture("luvatrix shadow silhouette");
        let scratch_texture = make_texture("luvatrix shadow blur scratch");
        let final_view = final_texture.create_view(&wgpu::TextureViewDescriptor::default());
        let scratch_view = scratch_texture.create_view(&wgpu::TextureViewDescriptor::default());

        // Silhouette instance: the spread-grown rect inside the padded
        // texture. The grown rect starts at (x - spread), so its local
        // origin is (margin - spread) — the margin pads the blur reach
        // around the grown box, matching the rasterizer's patch layout.
        let mut instance = Vec::with_capacity(32);
        for value in [
            (margin - params.spread) as f32,
            (margin - params.spread) as f32,
            shape_width as f32,
            shape_height as f32,
            radius as f32,
            tex_width as f32,
            tex_height as f32,
            0.0f32,
        ] {
            instance.extend_from_slice(&value.to_le_bytes());
        }
        self.queue
            .write_buffer(&self.silhouette_instance_buffer, 0, &instance);

        // Blur params: horizontal set at 0, vertical set at 256. The
        // trailing padding keeps the binding 16-byte aligned (the wasm
        // WebGL2 lane's contract).
        let sigma = params.sigma();
        let taps = if sigma > BLUR_EPSILON {
            (3.0 * sigma).ceil().max(1.0)
        } else {
            0.0
        };
        let mut blur_params = vec![0u8; (BLUR_PARAM_SET_BYTES * 2) as usize];
        pack_blur_params(
            &mut blur_params[..BLUR_PARAMS_BYTES as usize],
            sigma,
            taps,
            (1.0, 0.0),
            (1.0 / f64::from(tex_width), 0.0),
        );
        pack_blur_params(
            &mut blur_params[BLUR_PARAM_SET_BYTES as usize..][..BLUR_PARAMS_BYTES as usize],
            sigma,
            taps,
            (0.0, 1.0),
            (0.0, 1.0 / f64::from(tex_height)),
        );
        self.queue
            .write_buffer(&self.blur_params_buffer, 0, &blur_params);

        let blur_bind = |view: &wgpu::TextureView| {
            self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("luvatrix shadow blur bind group"),
                layout: &self.blur_layout,
                entries: &[
                    wgpu::BindGroupEntry {
                        binding: 0,
                        resource: wgpu::BindingResource::TextureView(view),
                    },
                    wgpu::BindGroupEntry {
                        binding: 1,
                        resource: wgpu::BindingResource::Sampler(&self.nearest),
                    },
                    wgpu::BindGroupEntry {
                        binding: 2,
                        // Bounded slice so the per-pass dynamic offset (0 for
                        // horizontal, 256 for vertical) stays in range.
                        resource: wgpu::BindingResource::Buffer(wgpu::BufferBinding {
                            buffer: &self.blur_params_buffer,
                            offset: 0,
                            size: wgpu::BufferSize::new(BLUR_PARAMS_BYTES),
                        }),
                    },
                ],
            })
        };
        let from_final = blur_bind(&final_view);
        let from_scratch = blur_bind(&scratch_view);

        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("luvatrix shadow render-to-texture"),
            });
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("luvatrix shadow silhouette pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &final_view,
                    depth_slice: None,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            pass.set_pipeline(&self.silhouette_pipeline);
            pass.set_vertex_buffer(0, self.silhouette_instance_buffer.slice(..));
            pass.draw(0..4, 0..1);
        }
        if taps > 0.0 {
            {
                let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("luvatrix shadow horizontal blur pass"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: &scratch_view,
                        depth_slice: None,
                        resolve_target: None,
                        ops: wgpu::Operations {
                            load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                            store: wgpu::StoreOp::Store,
                        },
                    })],
                    depth_stencil_attachment: None,
                    timestamp_writes: None,
                    occlusion_query_set: None,
                    multiview_mask: None,
                });
                pass.set_pipeline(&self.blur_pipeline);
                pass.set_bind_group(0, &from_final, &[0]);
                pass.draw(0..4, 0..1);
            }
            {
                let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("luvatrix shadow vertical blur pass"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: &final_view,
                        depth_slice: None,
                        resolve_target: None,
                        ops: wgpu::Operations {
                            load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                            store: wgpu::StoreOp::Store,
                        },
                    })],
                    depth_stencil_attachment: None,
                    timestamp_writes: None,
                    occlusion_query_set: None,
                    multiview_mask: None,
                });
                pass.set_pipeline(&self.blur_pipeline);
                pass.set_bind_group(0, &from_scratch, &[BLUR_PARAM_SET_BYTES as u32]);
                pass.draw(0..4, 0..1);
            }
        }
        self.queue.submit([encoder.finish()]);

        let bytes = u64::from(tex_width) * u64::from(tex_height);
        let bind_group = self.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("luvatrix shadow draw bind group"),
            layout: &self.draw_layout,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::TextureView(&final_view),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::Sampler(&self.nearest),
                },
            ],
        });
        let key = ShadowKey::of(params);
        self.cache.bytes += bytes;
        self.cache.builds += 1;
        self.cache.entries.insert(
            key,
            ShadowEntry {
                _texture: final_texture,
                bind_group,
                bytes,
            },
        );
        self.cache.touch(&key);
        Ok(())
    }

    /// The draw bind group for a cached silhouette. Guaranteed resident by
    /// `ensure_textures` before the render pass records draws.
    pub(crate) fn texture_bind_group(
        &self,
        params: &ShadowParams,
    ) -> Result<&wgpu::BindGroup, RenderError> {
        let key = ShadowKey::of(params);
        self.cache
            .entries
            .get(&key)
            .map(|entry| &entry.bind_group)
            .ok_or_else(|| {
                RenderError::Wgpu(format!(
                    "internal: shadow silhouette {key:?} missing after ensure"
                ))
            })
    }
}

fn pack_blur_params(out: &mut [u8], sigma: f64, taps: f64, dir: (f64, f64), texel: (f64, f64)) {
    let mut offset = 0;
    for value in [
        sigma as f32,
        taps as f32,
        dir.0 as f32,
        dir.1 as f32,
        texel.0 as f32,
        texel.1 as f32,
    ] {
        out[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
        offset += 4;
    }
}

/// Pack one shadow quad instance: the destination rect (content space) and
/// the tint color.
pub(crate) fn pack_shadow_instance(
    bytes: &mut Vec<u8>,
    dest: (f64, f64, f64, f64),
    color: [u8; 4],
) {
    for value in [dest.0, dest.1, dest.2, dest.3] {
        bytes.extend_from_slice(&(value as f32).to_le_bytes());
    }
    bytes.extend_from_slice(&color);
}

fn create_silhouette_pipeline(
    device: &wgpu::Device,
    format: wgpu::TextureFormat,
) -> wgpu::RenderPipeline {
    let shader = device.create_shader_module(wgpu::include_wgsl!("shadow.wgsl"));
    let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("luvatrix shadow silhouette layout"),
        bind_group_layouts: &[],
        immediate_size: 0,
    });
    let vertex_buffers = wgpu::VertexBufferLayout {
        array_stride: 32,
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
        ],
    };
    device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("luvatrix shadow silhouette pipeline"),
        layout: Some(&pipeline_layout),
        vertex: wgpu::VertexState {
            module: &shader,
            entry_point: Some("silhouette_vs_main"),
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
            entry_point: Some("silhouette_fs_main"),
            compilation_options: Default::default(),
            targets: &[Some(wgpu::ColorTargetState {
                format,
                blend: None,
                write_mask: wgpu::ColorWrites::ALL,
            })],
        }),
        multiview_mask: None,
        cache: None,
    })
}

fn create_blur_pipeline(
    device: &wgpu::Device,
    blur_layout: &wgpu::BindGroupLayout,
    format: wgpu::TextureFormat,
) -> wgpu::RenderPipeline {
    let shader = device.create_shader_module(wgpu::include_wgsl!("shadow.wgsl"));
    let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("luvatrix shadow blur layout"),
        bind_group_layouts: &[Some(blur_layout)],
        immediate_size: 0,
    });
    device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("luvatrix shadow blur pipeline"),
        layout: Some(&pipeline_layout),
        vertex: wgpu::VertexState {
            module: &shader,
            entry_point: Some("blur_vs_main"),
            compilation_options: Default::default(),
            buffers: &[],
        },
        primitive: wgpu::PrimitiveState {
            topology: wgpu::PrimitiveTopology::TriangleStrip,
            ..Default::default()
        },
        depth_stencil: None,
        multisample: Default::default(),
        fragment: Some(wgpu::FragmentState {
            module: &shader,
            entry_point: Some("blur_fs_main"),
            compilation_options: Default::default(),
            targets: &[Some(wgpu::ColorTargetState {
                format,
                blend: None,
                write_mask: wgpu::ColorWrites::ALL,
            })],
        }),
        multiview_mask: None,
        cache: None,
    })
}

fn create_shadow_draw_pipeline(
    device: &wgpu::Device,
    frame_layout: &wgpu::BindGroupLayout,
    draw_layout: &wgpu::BindGroupLayout,
    target_format: wgpu::TextureFormat,
) -> wgpu::RenderPipeline {
    let shader = device.create_shader_module(wgpu::include_wgsl!("shadow.wgsl"));
    let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("luvatrix shadow draw layout"),
        bind_group_layouts: &[Some(frame_layout), Some(draw_layout)],
        immediate_size: 0,
    });
    let vertex_buffers = wgpu::VertexBufferLayout {
        array_stride: u64::from(SHADOW_INSTANCE_STRIDE),
        step_mode: wgpu::VertexStepMode::Instance,
        attributes: &[
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Float32x4,
                offset: 0,
                shader_location: 0,
            },
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Unorm8x4,
                offset: 16,
                shader_location: 1,
            },
        ],
    };
    device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("luvatrix shadow draw pipeline"),
        layout: Some(&pipeline_layout),
        vertex: wgpu::VertexState {
            module: &shader,
            entry_point: Some("shadow_vs_main"),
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
            entry_point: Some("shadow_fs_main"),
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
    })
}

#[cfg(test)]
mod web_uniform_alignment_tests {
    //! The wasm32 WebGL2 lane (D6 fallback lane 2) rejects uniform
    //! bindings whose size is not a multiple of 16 bytes — found live by
    //! the RUST-12 headless-Chrome gate: the shadow blur pipeline's
    //! 24-byte params trapped the whole renderer (wgpu's default
    //! uncaptured-error handler panics on the GL lane). Pinned here so
    //! the layout contract is explicit, not incidental.

    use super::BLUR_PARAMS_BYTES;

    #[test]
    fn blur_params_bytes_is_a_16_byte_multiple() {
        assert_eq!(BLUR_PARAMS_BYTES % 16, 0);
    }

    #[test]
    fn blur_params_pack_fits_the_binding() {
        let mut packed = [0u8; BLUR_PARAMS_BYTES as usize];
        super::pack_blur_params(&mut packed, 4.0, 12.0, (1.0, 0.0), (0.5, 0.0));
        // sigma at 0, taps at 4 (little-endian f32 round-trip).
        let sigma = f32::from_le_bytes(packed[0..4].try_into().unwrap());
        let taps = f32::from_le_bytes(packed[4..8].try_into().unwrap());
        assert_eq!(sigma, 4.0);
        assert_eq!(taps, 12.0);
    }
}
