use crate::batch::{DrawSegment, SceneBatch, INSTANCE_STRIDE, MAX_INSTANCES};
use crate::checksum::fnv1a64;
use crate::error::RenderError;
use crate::headless::{
    create_bind_group, create_bind_group_layout, create_pipeline, instance_descriptor,
    padded_row_bytes, request_adapter, request_device, uniform_bytes,
};
use crate::images::{AssetTable, ImageRenderer, TextureKey};
use crate::shadows::ShadowRenderer;
use crate::text::{
    layout_scene_node, AtlasRegistry, FontLibrary, NodeGlyphs, TextDrawGroup, TextLayout,
    TextPipeline,
};
use luvatrix_scene::{Rgba, SceneDocument};

/// One drawable-checksum observation (the #416 readback contract, Rust
/// lane): an FNV-1a digest of the presented surface's pixels plus the
/// distinct-byte count that makes a blank drawable provable.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DrawableChecksum {
    pub digest: u64,
    pub width: u32,
    pub height: u32,
    pub distinct_bytes: usize,
    /// None on the first shot; later shots compare against the first.
    pub changed: Option<bool>,
}

/// Windowed scene renderer over a winit window: the same batched pipelines
/// as the headless lane, presented to a surface with resize handling. Metal
/// is preferred when present (the M1 lane); other platforms fall back to
/// wgpu's primary backends. Shape fills, image quads, and shadow quads draw
/// as z-ordered segments in one pass, identical to the headless contract.
///
/// Exercised by `tests/windowed.rs` under Xvfb + lavapipe (the RUST-08
/// gate lane; the test skips without a display) and by the `scene-gate`
/// smoke binary on the M1 Metal lane.
pub struct WindowedRenderer {
    pub(crate) device: wgpu::Device,
    pub(crate) queue: wgpu::Queue,
    pub(crate) surface: wgpu::Surface<'static>,
    pub(crate) surface_format: wgpu::TextureFormat,
    pub(crate) pipeline: wgpu::RenderPipeline,
    pub(crate) uniform_buffer: wgpu::Buffer,
    pub(crate) instance_buffer: wgpu::Buffer,
    pub(crate) bind_group: wgpu::BindGroup,
    pub(crate) images: ImageRenderer,
    pub(crate) shadows: ShadowRenderer,
    pub(crate) assets: AssetTable,
    pub(crate) asset_key_map: std::collections::HashMap<TextureKey, String>,
    pub(crate) width: u32,
    pub(crate) height: u32,
    pub(crate) content_offset: (f64, f64),
    pub(crate) batch: Option<SceneBatch>,
    pub(crate) fonts: Option<FontLibrary>,
    pub(crate) text_pipeline: Option<TextPipeline>,
    pub(crate) atlas: AtlasRegistry,
    pub(crate) text_groups: Vec<TextDrawGroup>,
    pub(crate) adapter_info: String,
    pub(crate) surface_supports_copy: bool,
    pub(crate) surface_is_bgra: bool,
    pub(crate) frame_logical: (f32, f32),
    pub(crate) capture_pending: bool,
    pub(crate) captured: Option<Vec<u8>>,
    pub(crate) checksum_pending: bool,
    pub(crate) checksum_previous: Option<u64>,
    pub(crate) checksum_shots: Vec<DrawableChecksum>,
}

impl WindowedRenderer {
    /// Create a renderer presenting to a winit window. The window is shared
    /// via `Arc` (the winit 0.30 pattern) so the surface keeps it alive
    /// independently of the caller's handle. Resizes reconfigure the
    /// surface; the pipeline is resolution-independent (pixel-space
    /// geometry plus a frame uniform).
    pub fn new(
        window: std::sync::Arc<winit::window::Window>,
    ) -> Result<WindowedRenderer, RenderError> {
        let instance = wgpu::Instance::new(instance_descriptor());
        let adapter = request_adapter(&instance, true)?;
        let (device, queue) = request_device(&adapter)?;
        let surface = instance
            .create_surface(window.clone())
            .map_err(|err| RenderError::SurfaceLost(err.to_string()))?;

        let capabilities = surface.get_capabilities(&adapter);
        // Scene colors are already-encoded 8-bit sRGB values (the CPU
        // rasterizer's contract): an Srgb surface variant would re-encode
        // them on write (double gamma, washed-out colors). Prefer the plain
        // Unorm variants — Rgba8Unorm first so gate readbacks need no
        // channel swizzle, Bgra8Unorm (the common Metal layer format)
        // second with the swizzle applied at readback.
        let surface_format = capabilities
            .formats
            .iter()
            .copied()
            .find(|format| *format == wgpu::TextureFormat::Rgba8Unorm)
            .or_else(|| {
                capabilities
                    .formats
                    .iter()
                    .copied()
                    .find(|format| *format == wgpu::TextureFormat::Bgra8Unorm)
            })
            .or_else(|| {
                capabilities.formats.iter().copied().find(|format| {
                    !matches!(
                        format,
                        wgpu::TextureFormat::Rgba8UnormSrgb | wgpu::TextureFormat::Bgra8UnormSrgb
                    )
                })
            })
            .or_else(|| capabilities.formats.first().copied())
            .ok_or_else(|| RenderError::SurfaceLost("surface reports no formats".into()))?;
        let surface_is_bgra = surface_format == wgpu::TextureFormat::Bgra8Unorm;

        let size = window.inner_size();
        let width = size.width.max(1);
        let height = size.height.max(1);
        let adapter_info = adapter.get_info().name;
        let surface_supports_copy = capabilities.usages.contains(wgpu::TextureUsages::COPY_SRC);

        let uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix frame uniform"),
            size: 16,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let instance_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix quad instances"),
            size: (MAX_INSTANCES * INSTANCE_STRIDE as usize) as u64,
            usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let bind_group_layout = create_bind_group_layout(&device);
        let bind_group = create_bind_group(&device, &bind_group_layout, &uniform_buffer);
        let pipeline = create_pipeline(&device, &bind_group_layout, surface_format);
        let images = ImageRenderer::new(
            device.clone(),
            queue.clone(),
            &bind_group_layout,
            surface_format,
        );
        let shadows = ShadowRenderer::new(
            device.clone(),
            queue.clone(),
            &bind_group_layout,
            surface_format,
        );

        let mut renderer = WindowedRenderer {
            device,
            queue,
            surface,
            surface_format,
            pipeline,
            uniform_buffer,
            instance_buffer,
            bind_group,
            images,
            shadows,
            assets: AssetTable::new(),
            asset_key_map: std::collections::HashMap::new(),
            width,
            height,
            content_offset: (0.0, 0.0),
            batch: None,
            fonts: None,
            text_pipeline: None,
            atlas: AtlasRegistry::new(),
            text_groups: Vec::new(),
            adapter_info,
            surface_supports_copy,
            surface_is_bgra,
            frame_logical: (width as f32, height as f32),
            capture_pending: false,
            captured: None,
            checksum_pending: false,
            checksum_previous: None,
            checksum_shots: Vec::new(),
        };
        renderer.configure_surface(width, height);
        Ok(renderer)
    }

    /// Configure the font sources for text nodes (same FFL contract as the
    /// headless lane: explicit app-embedded assets only).
    pub fn set_font_library(&mut self, library: FontLibrary) {
        self.fonts = Some(library);
        self.text_pipeline = Some(TextPipeline::new(&self.device, self.surface_format));
        self.atlas = AtlasRegistry::new();
    }

    /// Present a scene document to the surface's current texture.
    pub fn present(&mut self, document: &SceneDocument) -> Result<(), RenderError> {
        let (shapes_frame, text_nodes) = crate::headless::split_text_nodes(&document.frame);
        let batch = SceneBatch::build(&shapes_frame, &self.assets)?;
        self.content_offset = (
            document.frame.content_offset_x,
            document.frame.content_offset_y,
        );
        // The shape/image/shadow passes draw in the frame's logical space
        // (the shaders divide coordinates by the uniform's logical size),
        // so the uniform must carry the document's logical dims, not the
        // surface's display size — the two differ at any non-1:1 scale
        // (the same fix the headless lane carries).
        self.frame_logical = (
            document.frame.logical_width.max(1) as f32,
            document.frame.logical_height.max(1) as f32,
        );

        if !text_nodes.is_empty() {
            let scale = (
                f64::from(self.width) / document.frame.logical_width.max(1) as f64,
                f64::from(self.height) / document.frame.logical_height.max(1) as f64,
            );
            let library = self.fonts.as_mut().ok_or_else(|| {
                RenderError::Text(
                    "text nodes need font sources; call set_font_library before \
                     presenting text nodes"
                        .to_string(),
                )
            })?;
            let mut layouts: Vec<(TextLayout, Rgba)> = Vec::new();
            for (node, color) in &text_nodes {
                if let Some(layout) = layout_scene_node(node, scale, library)? {
                    layouts.push((layout, *color));
                }
            }
            let node_glyphs: Vec<NodeGlyphs<'_>> = layouts
                .iter()
                .map(|(layout, color)| NodeGlyphs {
                    glyphs: layout.glyphs(),
                    color: *color,
                })
                .collect();
            let pipeline = self
                .text_pipeline
                .as_mut()
                .ok_or_else(|| RenderError::Text("text pipeline missing".to_string()))?;
            // Glyph quads are logical-space (layout_scene_node rasterizes
            // at device scale then converts placement back to logical
            // units), so the text uniform carries the same logical dims +
            // logical content offset the shape pass uses — the text-parity
            // contract shared with the headless lane.
            pipeline.write_frame_uniform(
                &self.queue,
                self.frame_logical.0,
                self.frame_logical.1,
                self.content_offset,
            );
            let groups =
                pipeline.prepare(&self.device, &self.queue, &mut self.atlas, &node_glyphs)?;
            self.text_groups = groups;
        } else {
            self.text_groups.clear();
        }

        self.finish_present(batch)
    }

    /// Install the asset table scene `image` nodes resolve against (the
    /// same contract as the headless lane).
    pub fn set_asset_table(&mut self, table: AssetTable) {
        self.asset_key_map = table.texture_key_map();
        self.assets = table;
    }

    /// Handle window resize: reconfigures the surface at the new size.
    pub fn resize(&mut self, width: u32, height: u32) -> Result<(), RenderError> {
        self.configure_surface(width.max(1), height.max(1));
        Ok(())
    }

    /// The adapter this renderer runs on (gate evidence, numeric/text only).
    pub fn adapter_name(&self) -> &str {
        &self.adapter_info
    }

    /// Arm a full-pixel capture of the next present; the bytes come back
    /// from [`WindowedRenderer::frame_rgba`] after that present. Surface
    /// textures cannot be read after present, so the copy rides the
    /// present's own command encoder.
    pub fn capture_next_present(&mut self) {
        self.capture_pending = true;
    }

    /// The last captured present's tight RGBA bytes
    /// (`width * height * 4`, row padding unpacked).
    pub fn frame_rgba(&self) -> Result<Vec<u8>, RenderError> {
        self.captured.clone().ok_or(RenderError::NotPresented)
    }

    /// Arm the two-shot drawable checksum (the #416 readback contract):
    /// the first two presents after arming read the surface back, digest
    /// it, and log `[rust-scene] drawable checksum=...` lines with a
    /// distinct-byte count (a blank drawable is provable) and, on the
    /// second shot, `changed=yes/no` against the first digest. Log-only:
    /// a readback failure is logged and never fails the run. CI smoke
    /// arming mirrors #416's env gate, `LUVATRIX_MACOS_DRAWABLE_CHECKSUM`.
    pub fn arm_drawable_checksum(&mut self) {
        self.checksum_pending = true;
        self.checksum_shots.clear();
    }

    /// Whether the #416 checksum env gate is armed (the smoke contract).
    pub fn drawable_checksum_env_armed() -> bool {
        match std::env::var("LUVATRIX_MACOS_DRAWABLE_CHECKSUM") {
            Ok(value) => !value.trim().is_empty() && value.trim() != "0",
            Err(_) => false,
        }
    }

    /// The checksum observations taken since the last arming (numeric
    /// evidence for tests and smoke assertions; the same shots the
    /// present path logs).
    pub fn drawable_checksum_evidence(&self) -> Vec<DrawableChecksum> {
        self.checksum_shots.clone()
    }

    /// Transform-only revision, same contract as the headless lane: updates
    /// the offset uniform and re-presents the retained batch to the surface
    /// without rebuilding any geometry. Requires a prior `present`.
    pub fn set_content_offset(&mut self, x: f64, y: f64) -> Result<(), RenderError> {
        if self.batch.is_none() {
            return Err(RenderError::NotPresented);
        }
        self.content_offset = (x, y);
        let uniform = uniform_bytes(
            self.frame_logical.0,
            self.frame_logical.1,
            self.content_offset,
        );
        self.queue.write_buffer(&self.uniform_buffer, 0, &uniform);
        if let Some(pipeline) = self.text_pipeline.as_ref() {
            pipeline.write_frame_uniform(
                &self.queue,
                self.frame_logical.0,
                self.frame_logical.1,
                self.content_offset,
            );
        }
        // The render path needs &mut self (capture/checksum state), so the
        // retained batch rides the call by value and goes straight back.
        let batch = self.batch.take().expect("batch checked above");
        let result = self.render_to_surface(&batch);
        self.batch = Some(batch);
        result
    }

    fn finish_present(&mut self, batch: SceneBatch) -> Result<(), RenderError> {
        let uniform = uniform_bytes(
            self.frame_logical.0,
            self.frame_logical.1,
            self.content_offset,
        );
        self.queue.write_buffer(&self.uniform_buffer, 0, &uniform);
        self.queue
            .write_buffer(&self.instance_buffer, 0, batch.shape_instance_bytes());
        self.images.write_instances(batch.image_instance_bytes());
        self.shadows.write_instances(batch.shadow_instance_bytes());
        {
            let WindowedRenderer {
                images,
                shadows,
                asset_key_map,
                assets,
                ..
            } = self;
            images.ensure_textures(batch.image_keys(), asset_key_map, assets)?;
            shadows.ensure_textures(batch.shadow_params())?;
        }
        self.render_to_surface(&batch)?;
        self.batch = Some(batch);
        Ok(())
    }

    fn render_to_surface(&mut self, batch: &SceneBatch) -> Result<(), RenderError> {
        let frame = match self.surface.get_current_texture() {
            wgpu::CurrentSurfaceTexture::Success(texture) => texture,
            wgpu::CurrentSurfaceTexture::Suboptimal(texture) => texture,
            wgpu::CurrentSurfaceTexture::Timeout => {
                return Err(RenderError::SurfaceLost("surface texture timeout".into()))
            }
            wgpu::CurrentSurfaceTexture::Occluded => {
                return Err(RenderError::SurfaceLost("surface occluded".into()))
            }
            wgpu::CurrentSurfaceTexture::Outdated => {
                return Err(RenderError::SurfaceLost("surface outdated".into()))
            }
            wgpu::CurrentSurfaceTexture::Lost => {
                return Err(RenderError::SurfaceLost("surface lost".into()))
            }
            wgpu::CurrentSurfaceTexture::Validation => {
                return Err(RenderError::SurfaceLost("surface validation error".into()))
            }
        };
        let view = frame
            .texture
            .create_view(&wgpu::TextureViewDescriptor::default());

        // Resolve every segment's texture bind group before opening the
        // pass (ensured before render; checked up front).
        let mut image_groups = Vec::new();
        let mut shadow_groups = Vec::new();
        for segment in batch.segments() {
            match segment {
                DrawSegment::Images { asset, .. } => {
                    let key = &batch.image_keys()[*asset];
                    image_groups.push(self.images.texture_bind_group(key)?);
                }
                DrawSegment::Shadows { params, .. } => {
                    shadow_groups.push(
                        self.shadows
                            .texture_bind_group(&batch.shadow_params()[*params])?,
                    );
                }
                DrawSegment::Shapes { .. } => {}
            }
        }

        let clear = batch.clear_color();
        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("luvatrix window present"),
            });
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("luvatrix scene pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &view,
                    depth_slice: None,
                    resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color {
                            r: f64::from(clear[0]),
                            g: f64::from(clear[1]),
                            b: f64::from(clear[2]),
                            a: f64::from(clear[3]),
                        }),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            pass.set_bind_group(0, &self.bind_group, &[]);
            let mut image_index = 0;
            let mut shadow_index = 0;
            for segment in batch.segments() {
                match segment {
                    DrawSegment::Shapes { first, count } => {
                        pass.set_pipeline(&self.pipeline);
                        pass.set_vertex_buffer(
                            0,
                            self.instance_buffer
                                .slice(u64::from(first * INSTANCE_STRIDE)..),
                        );
                        pass.draw(0..4, 0..*count);
                    }
                    DrawSegment::Images { first, count, .. } => {
                        pass.set_pipeline(&self.images.pipeline);
                        pass.set_vertex_buffer(
                            0,
                            self.images
                                .instance_buffer()
                                .slice(u64::from(first * crate::images::IMAGE_INSTANCE_STRIDE)..),
                        );
                        pass.set_bind_group(1, image_groups[image_index], &[]);
                        image_index += 1;
                        pass.draw(0..4, 0..*count);
                    }
                    DrawSegment::Shadows { first, count, .. } => {
                        pass.set_pipeline(&self.shadows.draw_pipeline);
                        pass.set_vertex_buffer(
                            0,
                            self.shadows
                                .instance_buffer
                                .slice(u64::from(first * crate::shadows::SHADOW_INSTANCE_STRIDE)..),
                        );
                        pass.set_bind_group(1, shadow_groups[shadow_index], &[]);
                        shadow_index += 1;
                        pass.draw(0..4, 0..*count);
                    }
                }
            }
            if let Some(pipeline) = self.text_pipeline.as_ref() {
                if !self.text_groups.is_empty() {
                    pipeline.draw(&mut pass, &self.text_groups);
                }
            }
        }
        // The capture/copy path rides the present's own encoder: surface
        // textures cannot be read after present, so the drawable checksum
        // and full-pixel captures must copy before the submit. The two-shot
        // checksum fires on the first two presents after arming (the second
        // reports changed=yes/no against the first digest, mirroring #416).
        let wants_readback =
            self.capture_pending || self.checksum_pending || self.checksum_previous.is_some();
        let readback_buffer = if wants_readback {
            self.copy_surface_to_readback(&mut encoder, &frame.texture)
        } else {
            None
        };
        self.queue.submit([encoder.finish()]);
        self.queue.present(frame);
        if let Some(buffer) = readback_buffer {
            let bytes = self.read_readback_tight(&buffer)?;
            if self.capture_pending {
                self.captured = Some(bytes.clone());
                self.capture_pending = false;
            }
            if self.checksum_pending || self.checksum_previous.is_some() {
                self.record_checksum_shot(bytes);
            }
        }
        Ok(())
    }

    fn copy_surface_to_readback(
        &self,
        encoder: &mut wgpu::CommandEncoder,
        texture: &wgpu::Texture,
    ) -> Option<wgpu::Buffer> {
        if !self.surface_supports_copy {
            // The checksum contract is log-only: never fail the run.
            eprintln!(
                "[rust-scene] drawable checksum unavailable: surface does not support COPY_SRC"
            );
            return None;
        }
        let bytes_per_row = padded_row_bytes(self.width);
        let buffer = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix window readback"),
            size: u64::from(bytes_per_row) * u64::from(self.height),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        encoder.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo {
                texture,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyBufferInfo {
                buffer: &buffer,
                layout: wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(bytes_per_row),
                    rows_per_image: Some(self.height),
                },
            },
            wgpu::Extent3d {
                width: self.width,
                height: self.height,
                depth_or_array_layers: 1,
            },
        );
        Some(buffer)
    }

    fn read_readback_tight(&self, buffer: &wgpu::Buffer) -> Result<Vec<u8>, RenderError> {
        let bytes_per_row = padded_row_bytes(self.width);
        let (sender, receiver) = std::sync::mpsc::channel();
        let slice = buffer.slice(..);
        slice.map_async(wgpu::MapMode::Read, move |result| {
            let _ = sender.send(result);
        });
        self.device
            .poll(wgpu::PollType::wait_indefinitely())
            .map_err(|err| RenderError::Wgpu(err.to_string()))?;
        receiver
            .recv()
            .map_err(|_| RenderError::Wgpu("readback channel closed".to_string()))?
            .map_err(|err| RenderError::Wgpu(err.to_string()))?;
        let tight_row = self.width * 4;
        let mut out = Vec::with_capacity((tight_row * self.height) as usize);
        {
            let data = slice
                .get_mapped_range()
                .map_err(|err| RenderError::Wgpu(err.to_string()))?;
            for y in 0..self.height {
                let start = y as usize * bytes_per_row as usize;
                out.extend_from_slice(&data[start..start + tight_row as usize]);
            }
        }
        buffer.unmap();
        if self.surface_is_bgra {
            // The BGRA surface (the common Metal layer format) stores
            // channels B,G,R,A in memory; gate evidence follows the RGBA
            // byte contract of the headless lane, so swizzle in place.
            for pixel_bytes in out.chunks_exact_mut(4) {
                pixel_bytes.swap(0, 2);
            }
        }
        Ok(out)
    }

    /// Digest one readback as a checksum shot: FNV-1a over the (swizzled)
    /// bytes, the distinct-byte count of the sampled window (a blank
    /// drawable is provable), and the log-only contract line. Never fails
    /// the run — the #416 semantics.
    fn record_checksum_shot(&mut self, bytes: Vec<u8>) {
        let digest = fnv1a64(&bytes);
        let sample = &bytes[..bytes.len().min(64 * 1024)];
        let mut seen = [false; 256];
        for byte in sample {
            seen[*byte as usize] = true;
        }
        let distinct_bytes = seen.iter().filter(|seen| **seen).count();
        let changed = self.checksum_previous.map(|previous| digest != previous);
        let changed_log = match changed {
            Some(true) => " changed=yes",
            Some(false) => " changed=no",
            None => "",
        };
        eprintln!(
            "[rust-scene] drawable checksum={digest:016x} {}x{} distinct_bytes={distinct_bytes}{changed_log}",
            self.width, self.height
        );
        self.checksum_shots.push(DrawableChecksum {
            digest,
            width: self.width,
            height: self.height,
            distinct_bytes,
            changed,
        });
        match self.checksum_previous {
            None => self.checksum_previous = Some(digest),
            Some(_) => {
                // Two shots fired (first primed the comparison, second
                // reported changed=yes/no): disarm.
                self.checksum_previous = None;
                self.checksum_pending = false;
            }
        }
    }

    fn configure_surface(&mut self, width: u32, height: u32) {
        self.width = width;
        self.height = height;
        let usage = if self.surface_supports_copy {
            // COPY_SRC enables the drawable-checksum readback (the #416
            // contract) and the gate's full-pixel captures.
            wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC
        } else {
            wgpu::TextureUsages::RENDER_ATTACHMENT
        };
        self.surface.configure(
            &self.device,
            &wgpu::SurfaceConfiguration {
                usage,
                format: self.surface_format,
                color_space: wgpu::SurfaceColorSpace::Srgb,
                width,
                height,
                present_mode: wgpu::PresentMode::Fifo,
                alpha_mode: wgpu::CompositeAlphaMode::Opaque,
                view_formats: vec![],
                desired_maximum_frame_latency: 2,
            },
        );
    }
}
