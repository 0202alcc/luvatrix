//! Scene image assets: the runtime side of the scene-format asset table.
//!
//! Scene v0 references images by opaque `image_id`; the RGBA payload bytes
//! never travel inside the scene JSON. The runtime resolves ids against the
//! asset table (`id -> hash -> bytes`, the RUST-02 emitter contract): each
//! asset carries a FNV-1a 64-bit content hash, its pixel dimensions, and the
//! raw RGBA8 payload. The bridge (RUST-07) and the test lane fill the table;
//! scene documents only name ids.
//!
//! Security posture (stage F): image ids are opaque map keys — they never
//! reach the filesystem, and traversal-shaped ids (path separators, `..`
//! components, leading dots, control characters) are rejected outright so
//! hostile scene JSON cannot smuggle path-like payloads into the table.
//! Payload dimensions and byte counts are bounded, and the GPU texture
//! cache is a bounded LRU keyed by `(hash, width, height)` so re-presents
//! retain textures without unbounded memory growth.

use crate::error::RenderError;
use std::collections::{HashMap, VecDeque};

/// Maximum accepted image id length (bytes).
pub const MAX_IMAGE_ID_LEN: usize = 128;

/// Maximum accepted asset dimension per axis.
pub const MAX_ASSET_DIM: u32 = 8192;

/// Maximum accepted bytes for a single asset payload.
pub const MAX_ASSET_BYTES: u64 = 64 * 1024 * 1024;

/// Maximum total payload bytes the table accepts across all assets.
pub const ASSET_TABLE_MAX_BYTES: u64 = 64 * 1024 * 1024;

/// Maximum entries in the GPU image texture cache (the #416 retained-texture
/// pattern caps dynamic layer textures at 64).
pub const IMAGE_CACHE_MAX_ENTRIES: usize = 64;

/// Default GPU texture cache budget in bytes.
pub const IMAGE_CACHE_DEFAULT_BUDGET_BYTES: u64 = 32 * 1024 * 1024;

/// Byte stride of one image quad instance in the vertex buffer.
pub(crate) const IMAGE_INSTANCE_STRIDE: u32 = 48;

/// The texture cache key: content hash plus pixel size. Two ids with
/// identical payloads share one texture.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub(crate) struct TextureKey {
    pub(crate) hash: u64,
    pub(crate) width: u32,
    pub(crate) height: u32,
}

impl TextureKey {
    pub(crate) fn of(asset: &ImageAsset) -> TextureKey {
        TextureKey {
            hash: asset.hash,
            width: asset.width,
            height: asset.height,
        }
    }
}

/// One image asset: id-resolved payload with its content hash.
#[derive(Debug, Clone)]
pub struct ImageAsset {
    hash: u64,
    width: u32,
    height: u32,
    rgba: Vec<u8>,
}

impl ImageAsset {
    pub fn hash(&self) -> u64 {
        self.hash
    }

    pub fn width(&self) -> u32 {
        self.width
    }

    pub fn height(&self) -> u32 {
        self.height
    }

    pub fn rgba(&self) -> &[u8] {
        &self.rgba
    }

    fn texture_bytes(&self) -> u64 {
        u64::from(self.width) * u64::from(self.height) * 4
    }
}

/// The `id -> hash -> bytes` asset table. Ids are validated on insert and on
/// every lookup, so traversal-shaped ids from scene JSON fail closed.
#[derive(Debug, Default)]
pub struct AssetTable {
    assets: HashMap<String, ImageAsset>,
    payload_bytes: u64,
}

impl AssetTable {
    pub fn new() -> AssetTable {
        AssetTable {
            assets: HashMap::new(),
            payload_bytes: 0,
        }
    }

    /// Insert an asset under `image_id`, computing and storing its FNV-1a
    /// content hash. Returns the hash.
    pub fn insert(
        &mut self,
        image_id: &str,
        width: u32,
        height: u32,
        rgba: Vec<u8>,
    ) -> Result<u64, RenderError> {
        let hash = crate::fnv1a64(&rgba);
        self.insert_with_hash(image_id, hash, width, height, rgba)?;
        Ok(hash)
    }

    /// Insert an asset whose FNV-1a content hash is already known (the
    /// emitter manifest path); rejects a hash mismatch.
    pub fn insert_with_hash(
        &mut self,
        image_id: &str,
        expected_hash: u64,
        width: u32,
        height: u32,
        rgba: Vec<u8>,
    ) -> Result<(), RenderError> {
        validate_image_id(image_id)?;
        validate_dims(image_id, width, height)?;
        let expected = u64::from(width) * u64::from(height) * 4;
        if expected != rgba.len() as u64 {
            return Err(RenderError::AssetBytesMismatch {
                image_id: image_id.to_string(),
                expected: expected as usize,
                actual: rgba.len(),
            });
        }
        if expected > MAX_ASSET_BYTES {
            return Err(RenderError::AssetTooLarge {
                image_id: image_id.to_string(),
                bytes: expected,
                max: MAX_ASSET_BYTES,
            });
        }
        let actual = crate::fnv1a64(&rgba);
        if actual != expected_hash {
            return Err(RenderError::AssetHashMismatch {
                image_id: image_id.to_string(),
                expected: expected_hash,
                actual,
            });
        }
        // A replacement credits back the old payload before the bound
        // check, so refreshing an asset at a full table is a no-op fit
        // and the cap still rejects a genuinely larger total.
        let replaced_bytes = self
            .assets
            .get(image_id)
            .map_or(0, |previous| previous.texture_bytes());
        if self.payload_bytes - replaced_bytes + expected > ASSET_TABLE_MAX_BYTES {
            return Err(RenderError::AssetTableBytesExceeded {
                bytes: self.payload_bytes - replaced_bytes + expected,
                max: ASSET_TABLE_MAX_BYTES,
            });
        }
        if let Some(previous) = self.assets.get(image_id) {
            self.payload_bytes -= previous.texture_bytes();
        }
        self.payload_bytes += expected;
        self.assets.insert(
            image_id.to_string(),
            ImageAsset {
                hash: expected_hash,
                width,
                height,
                rgba,
            },
        );
        Ok(())
    }

    /// Resolve an id against the table. Fails closed on traversal-shaped or
    /// otherwise invalid ids (`InvalidAssetId`) and on absent ids
    /// (`MissingAsset`).
    pub fn asset(&self, image_id: &str) -> Result<&ImageAsset, RenderError> {
        validate_image_id(image_id)?;
        self.assets
            .get(image_id)
            .ok_or_else(|| RenderError::MissingAsset {
                image_id: image_id.to_string(),
            })
    }

    /// True when the id is valid-shaped and present. Invalid-shaped ids are
    /// absent by definition (the table rejects them at insert).
    pub fn contains(&self, image_id: &str) -> bool {
        validate_image_id(image_id).is_ok() && self.assets.contains_key(image_id)
    }

    pub fn len(&self) -> usize {
        self.assets.len()
    }

    pub fn is_empty(&self) -> bool {
        self.assets.is_empty()
    }

    /// Total payload bytes held by the table.
    pub fn payload_bytes(&self) -> u64 {
        self.payload_bytes
    }

    /// Map every asset's texture cache key to a representative id — the
    /// renderer's payload lookup for uploads (identical payloads share one
    /// texture).
    pub(crate) fn texture_key_map(&self) -> HashMap<TextureKey, String> {
        let mut map = HashMap::new();
        for (id, asset) in &self.assets {
            map.entry(TextureKey::of(asset))
                .or_insert_with(|| id.clone());
        }
        map
    }
}

/// A textured quad drawn through the image pipeline. Scene `image` nodes
/// lower to this shape with `rotation_deg = 0` and `opacity = 1`; the text
/// pipeline (RUST-04) reuses it for rotated glyph quads, and the bridge
/// (RUST-07) for arbitrary layer quads.
#[derive(Debug, Clone)]
pub struct TexturedQuad {
    pub asset_id: String,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    pub rotation_deg: f64,
    /// Opacity multiplier in `[0, 1]` applied over the texture's own alpha.
    pub opacity: f64,
}

impl TexturedQuad {
    pub fn new(asset_id: &str, x: f64, y: f64, width: f64, height: f64) -> TexturedQuad {
        TexturedQuad {
            asset_id: asset_id.to_string(),
            x,
            y,
            width,
            height,
            rotation_deg: 0.0,
            opacity: 1.0,
        }
    }
}

fn validate_image_id(image_id: &str) -> Result<(), RenderError> {
    if image_id.is_empty() || image_id.len() > MAX_IMAGE_ID_LEN {
        return Err(RenderError::InvalidAssetId {
            image_id: image_id.to_string(),
        });
    }
    if image_id.starts_with('.') || image_id.contains("..") {
        return Err(RenderError::InvalidAssetId {
            image_id: image_id.to_string(),
        });
    }
    if image_id
        .chars()
        .any(|ch| ch == '/' || ch == '\\' || ch.is_control())
    {
        return Err(RenderError::InvalidAssetId {
            image_id: image_id.to_string(),
        });
    }
    Ok(())
}

fn validate_dims(image_id: &str, width: u32, height: u32) -> Result<(), RenderError> {
    if width == 0 || height == 0 || width > MAX_ASSET_DIM || height > MAX_ASSET_DIM {
        return Err(RenderError::AssetDimsInvalid {
            image_id: image_id.to_string(),
            width,
            height,
            max: MAX_ASSET_DIM,
        });
    }
    Ok(())
}

/// One cached GPU texture with its ready bind group. The texture handle
/// keeps the allocation alive; the view is captured by the bind group.
struct CacheEntry {
    _texture: wgpu::Texture,
    bind_group: wgpu::BindGroup,
    bytes: u64,
}

/// Bounded LRU over image textures: entry count and byte budget both cap
/// residency; needed-this-frame keys are never evicted while in use.
struct TextureCache {
    entries: HashMap<TextureKey, CacheEntry>,
    order: VecDeque<TextureKey>,
    bytes: u64,
    budget: u64,
    builds: u64,
}

impl TextureCache {
    fn new(budget: u64) -> TextureCache {
        TextureCache {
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

    fn touch(&mut self, key: &TextureKey) {
        if let Some(index) = self.order.iter().position(|k| k == key) {
            self.order.remove(index);
        }
        self.order.push_back(*key);
    }

    /// Evict least-recently-used entries that the current frame does not
    /// need until the invariants hold. The budget pre-check in
    /// `ensure_textures` proves the needed set fits, so eviction always
    /// terminates before touching a needed entry.
    fn evict_unneeded(&mut self, needed: &[TextureKey]) {
        while self.bytes > self.budget || self.entries.len() > IMAGE_CACHE_MAX_ENTRIES {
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

/// The image draw machinery: one textured-quad pipeline (frame uniform at
/// group 0, texture + sampler at group 1), one instance buffer, and the
/// bounded texture cache. Rotation and opacity arrive per instance; the
/// shader is a dumb corner mapper.
pub(crate) struct ImageRenderer {
    pub(crate) device: wgpu::Device,
    pub(crate) queue: wgpu::Queue,
    pub(crate) pipeline: wgpu::RenderPipeline,
    texture_layout: wgpu::BindGroupLayout,
    instance_buffer: wgpu::Buffer,
    cache: TextureCache,
}

impl ImageRenderer {
    pub(crate) fn new(
        device: wgpu::Device,
        queue: wgpu::Queue,
        frame_layout: &wgpu::BindGroupLayout,
        target_format: wgpu::TextureFormat,
    ) -> ImageRenderer {
        let texture_layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("luvatrix image texture layout"),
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
        let pipeline = create_image_pipeline(&device, frame_layout, &texture_layout, target_format);
        let instance_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix image quad instances"),
            size: (crate::MAX_INSTANCES * IMAGE_INSTANCE_STRIDE as usize) as u64,
            usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        ImageRenderer {
            device,
            queue,
            pipeline,
            texture_layout,
            instance_buffer,
            cache: TextureCache::new(IMAGE_CACHE_DEFAULT_BUDGET_BYTES),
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

    /// Make sure every texture the frame references is resident, uploading
    /// on miss and evicting least-recently-used unneeded entries when over
    /// the budget. `assets_by_key` maps cache keys to a representative
    /// table id (the payload source).
    pub(crate) fn ensure_textures(
        &mut self,
        keys: &[TextureKey],
        assets_by_key: &HashMap<TextureKey, String>,
        assets: &AssetTable,
    ) -> Result<(), RenderError> {
        let mut needed: Vec<TextureKey> = Vec::new();
        let mut needed_bytes = 0u64;
        for key in keys {
            if needed.contains(key) {
                continue;
            }
            needed.push(*key);
            needed_bytes += u64::from(key.width) * u64::from(key.height) * 4;
        }
        if needed_bytes > self.cache.budget {
            return Err(RenderError::TextureBudgetExceeded {
                needed: needed_bytes,
                budget: self.cache.budget,
            });
        }
        if needed.len() > IMAGE_CACHE_MAX_ENTRIES {
            return Err(RenderError::TextureBudgetExceeded {
                needed: needed.len() as u64,
                budget: IMAGE_CACHE_MAX_ENTRIES as u64,
            });
        }

        for key in &needed {
            if self.cache.entries.contains_key(key) {
                self.cache.touch(key);
                continue;
            }
            let id = assets_by_key
                .get(key)
                .ok_or_else(|| RenderError::MissingAsset {
                    image_id: format!("content hash {} ({}x{})", key.hash, key.width, key.height),
                })?;
            let asset = assets.asset(id)?;
            self.upload(key, asset)?;
            self.cache.evict_unneeded(&needed);
        }
        Ok(())
    }

    fn upload(&mut self, key: &TextureKey, asset: &ImageAsset) -> Result<(), RenderError> {
        let texture = self.device.create_texture(&wgpu::TextureDescriptor {
            label: Some("luvatrix image texture"),
            size: wgpu::Extent3d {
                width: key.width,
                height: key.height,
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba8Unorm,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
            texture_binding_view_dimension: None,
        });
        self.queue.write_texture(
            wgpu::TexelCopyTextureInfo {
                texture: &texture,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            asset.rgba(),
            wgpu::TexelCopyBufferLayout {
                offset: 0,
                bytes_per_row: Some(key.width * 4),
                rows_per_image: Some(key.height),
            },
            wgpu::Extent3d {
                width: key.width,
                height: key.height,
                depth_or_array_layers: 1,
            },
        );
        let view = texture.create_view(&wgpu::TextureViewDescriptor::default());
        let sampler = self.device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("luvatrix image sampler"),
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            mipmap_filter: wgpu::MipmapFilterMode::Nearest,
            ..Default::default()
        });
        let bind_group = self.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("luvatrix image bind group"),
            layout: &self.texture_layout,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::TextureView(&view),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::Sampler(&sampler),
                },
            ],
        });
        self.cache.bytes += asset.texture_bytes();
        self.cache.builds += 1;
        self.cache.entries.insert(
            *key,
            CacheEntry {
                _texture: texture,
                bind_group,
                bytes: asset.texture_bytes(),
            },
        );
        self.cache.touch(key);
        Ok(())
    }

    /// The bind group for a cached texture. Guaranteed resident by
    /// `ensure_textures` before the render pass records draws.
    pub(crate) fn texture_bind_group(
        &self,
        key: &TextureKey,
    ) -> Result<&wgpu::BindGroup, RenderError> {
        self.cache
            .entries
            .get(key)
            .map(|entry| &entry.bind_group)
            .ok_or_else(|| {
                RenderError::Wgpu(format!(
                    "internal: image texture {key:?} missing after ensure"
                ))
            })
    }

    pub(crate) fn instance_buffer(&self) -> &wgpu::Buffer {
        &self.instance_buffer
    }
}

fn create_image_pipeline(
    device: &wgpu::Device,
    frame_layout: &wgpu::BindGroupLayout,
    texture_layout: &wgpu::BindGroupLayout,
    target_format: wgpu::TextureFormat,
) -> wgpu::RenderPipeline {
    let shader = device.create_shader_module(wgpu::include_wgsl!("image.wgsl"));
    let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("luvatrix image pipeline layout"),
        bind_group_layouts: &[Some(frame_layout), Some(texture_layout)],
        immediate_size: 0,
    });
    let vertex_buffers = wgpu::VertexBufferLayout {
        array_stride: u64::from(IMAGE_INSTANCE_STRIDE),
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
                format: wgpu::VertexFormat::Float32x4,
                offset: 32,
                shader_location: 2,
            },
        ],
    };
    device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("luvatrix image pipeline"),
        layout: Some(&pipeline_layout),
        vertex: wgpu::VertexState {
            module: &shader,
            entry_point: Some("image_vs_main"),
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
            entry_point: Some("image_fs_main"),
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

/// Pack one image quad instance: the four destination corners (rotation and
/// paste anchor already applied by `transform::Rotation`) plus the clamped
/// opacity.
pub(crate) fn pack_image_instance(bytes: &mut Vec<u8>, corners: [(f64, f64); 4], opacity: f64) {
    for (x, y) in corners {
        bytes.extend_from_slice(&(x as f32).to_le_bytes());
        bytes.extend_from_slice(&(y as f32).to_le_bytes());
    }
    let opacity = opacity.clamp(0.0, 1.0) as f32;
    bytes.extend_from_slice(&opacity.to_le_bytes());
    bytes.extend_from_slice(&[0u8; 12]);
}
