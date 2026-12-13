use crate::batch::{DrawSegment, SceneBatch, INSTANCE_STRIDE, MAX_INSTANCES};
use crate::error::RenderError;
use crate::fnv1a64;
use crate::images::{AssetTable, ImageRenderer, TextureKey};
use crate::shadows::ShadowRenderer;
use crate::text::{
    layout_scene_node, AtlasRegistry, FontLibrary, NodeGlyphs, PresentTextStats, TextDrawGroup,
    TextLayout, TextPipeline,
};
use luvatrix_scene::{Rgba, SceneDocument, SceneFrame, SceneNode};

const OUTPUT_FORMAT: wgpu::TextureFormat = wgpu::TextureFormat::Rgba8Unorm;

/// Bounded-cache statistics reported for gate evidence: how many entries the
/// cache holds, how many bytes of GPU texture memory it accounts for, and
/// how many textures were built (uploaded for images, rendered for shadows)
/// since renderer creation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CacheStats {
    pub entries: usize,
    pub bytes: u64,
    pub builds: u64,
}

/// Headless scene renderer: renders scene v0 documents to an RGBA texture
/// and reads the frame back for checksum goldens. The CI lane is lavapipe
/// (software Vulkan); on macOS the same adapter selection prefers Metal.
///
/// Per stage B: one instanced batch per present, content offset applied as
/// a uniform transform (`set_content_offset` never rebuilds geometry),
/// Metal-first device selection, wgpu pinned at the workspace's version.
/// RUST-05 adds the image pipeline (asset-table textures with a bounded
/// LRU cache) and the shadow pipeline (render-to-texture gaussians with a
/// retained bounded silhouette cache); both draw as z-ordered segments in
/// the same pass as the shape fills.
///
/// Offset semantics: `present` applies the frame's `content_offset` fields
/// into the uniform; `set_content_offset` is the retained-scene revision —
/// it re-renders the existing batch with a new transform and leaves every
/// instance stream untouched.
pub struct HeadlessRenderer {
    pub(crate) adapter_name: String,
    pub(crate) adapter_backend: wgpu::Backend,
    pub(crate) width: u32,
    pub(crate) height: u32,
    pub(crate) device: wgpu::Device,
    pub(crate) queue: wgpu::Queue,
    pub(crate) pipeline: wgpu::RenderPipeline,
    pub(crate) uniform_buffer: wgpu::Buffer,
    pub(crate) instance_buffer: wgpu::Buffer,
    pub(crate) bind_group: wgpu::BindGroup,
    pub(crate) output_texture: wgpu::Texture,
    pub(crate) output_view: wgpu::TextureView,
    pub(crate) images: ImageRenderer,
    pub(crate) shadows: ShadowRenderer,
    pub(crate) assets: AssetTable,
    pub(crate) asset_key_map: std::collections::HashMap<TextureKey, String>,
    pub(crate) content_offset: (f64, f64),
    /// The presented frame's logical pixel space, written into the frame
    /// uniform (the shaders divide logical-space coordinates by it). The
    /// display size lives in `width`/`height`; the two differ whenever the
    /// app renders at a non-1:1 scale (`--render-scale`, retina backing).
    pub(crate) frame_logical: (f32, f32),
    pub(crate) batch: Option<SceneBatch>,
    pub(crate) fonts: Option<FontLibrary>,
    pub(crate) text_pipeline: Option<TextPipeline>,
    pub(crate) atlas: AtlasRegistry,
    pub(crate) text_groups: Vec<TextDrawGroup>,
    pub(crate) last_text_stats: PresentTextStats,
}

// The browser lane replaces wgpu's panic-on-uncaptured-error default
// with fail-closed recording: the shell surfaces the recorded error to
// JS after each wasm operation, so a GL-device error arrives as an
// actionable message instead of a dead wasm trap (the async promise
// never settles after an abort).
#[cfg(target_arch = "wasm32")]
thread_local! {
    static WASM_UNCAPTURED_ERROR: std::cell::RefCell<Option<String>> =
        const { std::cell::RefCell::new(None) };
}

/// Take the first uncaptured wgpu device error recorded on this lane
/// (wasm32 only). `None` means no error was recorded.
#[cfg(target_arch = "wasm32")]
pub fn take_wasm_uncaptured_error() -> Option<String> {
    WASM_UNCAPTURED_ERROR.take()
}

impl HeadlessRenderer {
    /// Create a renderer for a fixed pixel size, headless (no surface).
    ///
    /// Fails with an actionable error when no adapter is available — the
    /// headless gate never skips silently. Native only in practice: the
    /// blocking adapter/device request parks the thread, which cannot
    /// happen on wasm32 (no blocking on the browser's single thread) —
    /// there `connect_wasm` drives the same construction asynchronously.
    pub fn new(width: u32, height: u32) -> Result<HeadlessRenderer, RenderError> {
        if width == 0 || height == 0 {
            return Err(RenderError::Wgpu(
                "renderer size must be non-zero".to_string(),
            ));
        }
        #[cfg(target_arch = "wasm32")]
        {
            let _ = (width, height);
            Err(RenderError::Wgpu(
                "HeadlessRenderer::new blocks on the native event loop; on \
                 wasm32 use HeadlessRenderer::connect_wasm (the browser drives \
                 the event loop)"
                    .to_string(),
            ))
        }
        #[cfg(not(target_arch = "wasm32"))]
        {
            let instance = wgpu::Instance::new(instance_descriptor());
            let adapter = request_adapter(&instance, true)?;
            HeadlessRenderer::from_parts(width, height, adapter)
        }
    }

    /// Native construction from a chosen adapter: the clamped device
    /// request, then the shared renderer build (`build_renderer`) — the
    /// identical GPU state every lane constructs.
    fn from_parts(
        width: u32,
        height: u32,
        adapter: wgpu::Adapter,
    ) -> Result<HeadlessRenderer, RenderError> {
        let adapter_info = adapter.get_info();
        let (device, queue) = request_device(&adapter)?;
        Ok(build_renderer(
            width,
            height,
            adapter_info.name,
            adapter_info.backend,
            device,
            queue,
        ))
    }

    /// The browser-lane constructor (RUST-12): the adapter/device requests
    /// resolve through the JS event loop, then the same renderer is built
    /// `new` builds natively. The caller owns the `instance` (its
    /// descriptor names the D6 lane) and, for WebGL2, the canvas-backed
    /// `compatible_surface` created from that same instance (the wgpu GL
    /// adapter on the web enumerates against the surface's webgl2
    /// context) — `wgpu::Backends::BROWSER_WEBGPU` needs no surface.
    #[cfg(target_arch = "wasm32")]
    pub async fn connect_wasm(
        width: u32,
        height: u32,
        instance: &wgpu::Instance,
        compatible_surface: Option<&wgpu::Surface<'_>>,
    ) -> Result<HeadlessRenderer, RenderError> {
        if width == 0 || height == 0 {
            return Err(RenderError::Wgpu(
                "renderer size must be non-zero".to_string(),
            ));
        }
        let adapter = instance
            .request_adapter(&wgpu::RequestAdapterOptions {
                compatible_surface,
                ..Default::default()
            })
            .await
            .map_err(|err| RenderError::Wgpu(err.to_string()))?;
        let adapter_info = adapter.get_info();
        let adapter_name = adapter_info.name;
        // The browser lanes request the adapter's own limits: the WebGL2
        // adapter reports its real (lower) caps — e.g. no compute
        // workgroups — and wgpu's default device limits would exceed them.
        // The runtime draws with vertex/fragment passes only, so the
        // adapter's limits are the honest ceiling (a scene that needs
        // more fails closed with the specific limit named).
        let (device, queue) = adapter
            .request_device(&wgpu::DeviceDescriptor {
                label: Some("luvatrix runtime device"),
                required_limits: adapter.limits(),
                ..Default::default()
            })
            .await
            .map_err(|err: wgpu::RequestDeviceError| RenderError::Wgpu(err.to_string()))?;
        #[cfg(target_arch = "wasm32")]
        {
            // Fail closed, never trap: record uncaptured device errors so
            // the shell can surface them as actionable JS errors.
            device.on_uncaptured_error(std::sync::Arc::new(|error| {
                WASM_UNCAPTURED_ERROR.with(|slot| {
                    slot.borrow_mut().get_or_insert_with(|| format!("{error}"));
                });
            }));
        }
        let renderer = build_renderer(
            width,
            height,
            adapter_name,
            adapter_info.backend,
            device,
            queue,
        );
        Ok(renderer)
    }

    /// The backend family the active adapter was enumerated from — the
    /// Android/Linux Vulkan lanes assert it (RUST-11): forced-backend
    /// selection must never silently land on another API.
    pub fn adapter_backend(&self) -> wgpu::Backend {
        self.adapter_backend
    }

    /// Create a renderer restricted to one backend set (RUST-11): the
    /// Android shell and the desktop Linux Vulkan conformance lane force
    /// `Backends::VULKAN`; unlike `new` this never falls back to another
    /// backend family and fails closed when the requested one has no
    /// adapter.
    pub fn new_for_backends(
        width: u32,
        height: u32,
        backends: wgpu::Backends,
    ) -> Result<HeadlessRenderer, RenderError> {
        if width == 0 || height == 0 {
            return Err(RenderError::Wgpu(
                "renderer size must be non-zero".to_string(),
            ));
        }
        let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
        descriptor.backends = backends;
        let instance = wgpu::Instance::new(descriptor);
        let adapter = request_adapter_for(&instance, backends)?;
        HeadlessRenderer::from_parts(width, height, adapter)
    }

    /// Configure the font sources for text nodes. Per the FFL boundary the
    /// app hands the runtime its embedded font assets (plus optional
    /// `LUVATRIX_FONT_DIRS` entries); nothing is scanned implicitly.
    pub fn set_font_library(&mut self, library: FontLibrary) {
        self.fonts = Some(library);
        self.text_pipeline = Some(TextPipeline::new(&self.device, OUTPUT_FORMAT));
        self.atlas = AtlasRegistry::new();
    }

    /// Text-side stats from the last present: draw calls (one per text
    /// node per atlas page), glyph quads, and distinct atlas keys.
    pub fn last_present_stats(&self) -> PresentTextStats {
        self.last_text_stats
    }

    /// Present a scene document: builds the batch and renders one
    /// instanced pass into the output texture with the frame's content
    /// offset applied, then the text pass over the scene's text nodes.
    pub fn present(&mut self, document: &SceneDocument) -> Result<(), RenderError> {
        let (shapes_frame, text_nodes) = split_text_nodes(&document.frame);
        let batch = SceneBatch::build(&shapes_frame, &self.assets)?;
        self.content_offset = (
            document.frame.content_offset_x,
            document.frame.content_offset_y,
        );
        // The shape/image/shadow passes draw in the frame's logical space
        // (the shaders divide coordinates by the uniform's logical size),
        // so the uniform must carry the document's logical dims, not this
        // renderer's display size — the two differ at any non-1:1 scale.
        self.frame_logical = (
            document.frame.logical_width.max(1) as f32,
            document.frame.logical_height.max(1) as f32,
        );

        let mut text_stats = PresentTextStats::default();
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
            text_stats.text_glyphs = node_glyphs.iter().map(|node| node.glyphs.len()).sum();
            let pipeline = self
                .text_pipeline
                .as_mut()
                .ok_or_else(|| RenderError::Text("text pipeline missing".to_string()))?;
            // Glyph quads are logical-space (layout_scene_node rasterizes at
            // device scale then converts placement back to logical units),
            // so the text uniform carries the same logical dims + logical
            // content offset the shape pass uses — the CPU rasterizer's
            // subtract-before-scaling contract, pinned by the text-parity
            // gate at display != logical.
            pipeline.write_frame_uniform(
                &self.queue,
                self.frame_logical.0,
                self.frame_logical.1,
                self.content_offset,
            );
            let groups =
                pipeline.prepare(&self.device, &self.queue, &mut self.atlas, &node_glyphs)?;
            text_stats.text_atlas_keys = groups
                .iter()
                .map(|group| group.key.clone())
                .collect::<std::collections::HashSet<_>>()
                .len();
            self.text_groups = groups;
        } else {
            self.text_groups.clear();
        }

        let text_draw_calls = self.finish_present(batch)?;
        text_stats.text_draw_calls = text_draw_calls;
        self.last_text_stats = text_stats;
        Ok(())
    }

    /// Transform-only revision (retained scroll): updates the content-offset
    /// uniform and re-renders the existing batch without rebuilding any
    /// geometry. The instance streams are byte-identical afterwards; text
    /// re-renders through the same uniform transform.
    pub fn set_content_offset(&mut self, x: f64, y: f64) -> Result<(), RenderError> {
        let batch = self.batch.as_ref().ok_or(RenderError::NotPresented)?;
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
        let _ = self.render(batch)?;
        Ok(())
    }

    /// Install the asset table scene `image` nodes resolve against. The
    /// bridge (RUST-07) sets this once per app (or replaces it when assets
    /// change); scenes without image nodes need no table.
    pub fn set_asset_table(&mut self, table: AssetTable) {
        self.asset_key_map = table.texture_key_map();
        self.assets = table;
    }

    /// Insert or replace one asset in the live table (the bridge's
    /// per-frame payload path): computes the FNV-1a content hash and
    /// refreshes the texture key map so the new payload resolves on the
    /// next present without a whole-table swap.
    pub fn insert_asset(
        &mut self,
        image_id: &str,
        width: u32,
        height: u32,
        rgba: Vec<u8>,
    ) -> Result<u64, RenderError> {
        let hash = self.assets.insert(image_id, width, height, rgba)?;
        self.asset_key_map = self.assets.texture_key_map();
        Ok(hash)
    }

    /// Present textured quads directly (clear + one draw pass), in the given
    /// order. The scene `image` node path and RUST-04's rotated glyph quads
    /// share this pipeline; the presented quad batch is retained so
    /// `set_content_offset` re-renders it as a transform-only revision.
    pub fn present_textured_quads(
        &mut self,
        clear_rgba: luvatrix_scene::Rgba,
        quads: &[crate::images::TexturedQuad],
    ) -> Result<(), RenderError> {
        let batch = SceneBatch::build_from_quads(clear_rgba, quads, &self.assets)?;
        self.content_offset = (0.0, 0.0);
        // Direct quad presents are pixel-space: the quads' destination
        // rects already address this renderer's output size.
        self.frame_logical = (self.width as f32, self.height as f32);
        // Direct quad presents replace the whole scene: stale text groups
        // from a prior present must not ride along.
        self.text_groups.clear();
        self.finish_present(batch)?;
        Ok(())
    }

    /// Image texture cache statistics (bounded LRU: entries, bytes, builds).
    pub fn image_cache_stats(&self) -> CacheStats {
        self.images.stats()
    }

    /// Shadow silhouette cache statistics (bounded LRU: entries, bytes,
    /// builds).
    pub fn shadow_cache_stats(&self) -> CacheStats {
        self.shadows.stats()
    }

    /// Adjust the image texture cache budget (bytes). The default is
    /// `images::IMAGE_CACHE_DEFAULT_BUDGET_BYTES`.
    pub fn set_image_cache_budget_bytes(&mut self, budget: u64) {
        self.images.set_budget(budget);
    }

    /// Adjust the shadow silhouette cache budget (bytes). The default is
    /// `shadows::SHADOW_CACHE_DEFAULT_BUDGET_BYTES`.
    pub fn set_shadow_cache_budget_bytes(&mut self, budget: u64) {
        self.shadows.set_budget(budget);
    }

    /// Shared present tail: write the instance streams, make every
    /// referenced texture resident (uploads on miss, silhouette renders on
    /// miss, LRU eviction as needed), then record the single z-ordered
    /// pass plus the text draw groups, and retain the batch. Returns the
    /// text draw-call count for `last_present_stats`.
    fn finish_present(&mut self, batch: SceneBatch) -> Result<usize, RenderError> {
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
            let HeadlessRenderer {
                images,
                shadows,
                asset_key_map,
                assets,
                ..
            } = self;
            images.ensure_textures(batch.image_keys(), asset_key_map, assets)?;
            shadows.ensure_textures(batch.shadow_params())?;
        }
        let text_draw_calls = self.render(&batch)?;
        self.batch = Some(batch);
        Ok(text_draw_calls)
    }

    /// Read the presented frame back as tight RGBA bytes (row padding from
    /// the buffer copy is unpacked).
    ///
    /// Native lane: the map callback is delivered by the blocking
    /// `device.poll`. On wasm32 use `frame_rgba_wasm` — the browser event
    /// loop drives the callback there; this method would hang, so it
    /// fails closed there instead.
    pub fn frame_rgba(&self) -> Result<Vec<u8>, RenderError> {
        if self.batch.is_none() {
            return Err(RenderError::NotPresented);
        }
        #[cfg(target_arch = "wasm32")]
        {
            Err(RenderError::Wgpu(
                "frame_rgba blocks on the native event loop; on wasm32 use \
                 frame_rgba_wasm"
                    .to_string(),
            ))
        }
        #[cfg(not(target_arch = "wasm32"))]
        {
            let readback = self.copy_frame_to_readback()?;
            let (sender, receiver) = std::sync::mpsc::channel();
            let slice = readback.slice(..);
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

            let out = self.unpack_readback(&readback);
            readback.unmap();
            Ok(out)
        }
    }

    /// The wasm32 readback twin (RUST-12): copy → map with a JS promise
    /// bridge → await on the browser event loop, with a bounded
    /// poll-driven delivery pass before the await (the WebGL2 lane's map
    /// callback only fires from `Device::poll`; the WebGPU backend
    /// delivers automatically from the event loop).
    #[cfg(target_arch = "wasm32")]
    pub async fn frame_rgba_wasm(&self) -> Result<Vec<u8>, RenderError> {
        if self.batch.is_none() {
            return Err(RenderError::NotPresented);
        }
        let readback = self.copy_frame_to_readback()?;
        let slice = readback.slice(..);
        let promise = js_sys::Promise::new(&mut |resolve, reject| {
            let resolve: js_sys::Function = resolve;
            let reject: js_sys::Function = reject;
            slice.map_async(wgpu::MapMode::Read, move |result| {
                let context = &wasm_bindgen::JsValue::UNDEFINED;
                let outcome = match result {
                    Ok(()) => resolve.call0(context),
                    Err(ref err) => {
                        reject.call1(context, &wasm_bindgen::JsValue::from_str(&err.to_string()))
                    }
                };
                if let Err(js_error) = outcome {
                    wasm_bindgen::throw_val(js_error);
                }
            });
        });
        // Deliver the map callback before awaiting: on the WebGL2 lane
        // (wgpu-core) the copy submission executes synchronously under GL
        // and one `Device::poll` fires the registered map callback; a few
        // extra polls with microtask yields absorb slow-GPU turns. A
        // queue-empty-gated loop would never exit here — the GL lane's
        // poll status does not report an empty queue — so the loop is
        // bounded and the promise is the completion signal. The WebGPU
        // backend treats poll as a no-op (callbacks arrive automatically
        // from the event loop) and the promise resolves while awaited.
        for _ in 0..8 {
            let _ = self
                .device
                .poll(wgpu::PollType::Poll)
                .map_err(|err| RenderError::Wgpu(err.to_string()))?;
            wasm_bindgen_futures::JsFuture::from(js_sys::Promise::resolve(
                &wasm_bindgen::JsValue::UNDEFINED,
            ))
            .await
            .map_err(|_| RenderError::Wgpu("event-loop yield failed".to_string()))?;
        }
        wasm_bindgen_futures::JsFuture::from(promise)
            .await
            .map_err(|_| RenderError::Wgpu("wasm frame readback map failed".to_string()))?;
        let out = self.unpack_readback(&readback);
        readback.unmap();
        Ok(out)
    }

    /// Copy the presented frame into a fresh MAP_READ buffer and submit —
    /// the shared head of both readback lanes.
    fn copy_frame_to_readback(&self) -> Result<wgpu::Buffer, RenderError> {
        let bytes_per_row = padded_row_bytes(self.width);
        let readback = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("luvatrix frame readback"),
            size: u64::from(bytes_per_row) * u64::from(self.height),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("luvatrix frame readback"),
            });
        encoder.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo {
                texture: &self.output_texture,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyBufferInfo {
                buffer: &readback,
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
        self.queue.submit([encoder.finish()]);
        Ok(readback)
    }

    /// Unpack the padded readback rows into tight RGBA bytes — the shared
    /// tail of both readback lanes. Requires the buffer mapped.
    fn unpack_readback(&self, readback: &wgpu::Buffer) -> Vec<u8> {
        let bytes_per_row = padded_row_bytes(self.width);
        let tight_row = self.width * 4;
        let mut out = Vec::with_capacity((tight_row * self.height) as usize);
        {
            let data = readback
                .slice(..)
                .get_mapped_range()
                .expect("readback buffer mapped before unpack");
            for y in 0..self.height {
                let start = y as usize * bytes_per_row as usize;
                out.extend_from_slice(&data[start..start + tight_row as usize]);
            }
        }
        out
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

    /// Record the z-ordered draw pass: shape fills, image quads, and shadow
    /// quads in the batch's segment order, then the text draw groups, all
    /// under the shared frame uniform.
    fn render(&self, batch: &SceneBatch) -> Result<usize, RenderError> {
        // Resolve every segment's texture bind group before opening the
        // pass so the ensured-before-render invariant is checked up front
        // and the pass records pure draw commands.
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
                label: Some("luvatrix scene present"),
            });
        let mut text_draw_calls = 0;
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("luvatrix scene pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &self.output_view,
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
                    text_draw_calls = pipeline.draw(&mut pass, &self.text_groups);
                }
            }
        }
        self.queue.submit([encoder.finish()]);
        Ok(text_draw_calls)
    }
}

/// Shared renderer construction (native `new` and wasm `connect_wasm`
/// build the identical GPU state — one construction path, two adapter
/// resolution strategies).
fn build_renderer(
    width: u32,
    height: u32,
    adapter_name: String,
    adapter_backend: wgpu::Backend,
    device: wgpu::Device,
    queue: wgpu::Queue,
) -> HeadlessRenderer {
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
    let pipeline = create_pipeline(&device, &bind_group_layout, OUTPUT_FORMAT);
    let images = ImageRenderer::new(
        device.clone(),
        queue.clone(),
        &bind_group_layout,
        OUTPUT_FORMAT,
    );
    let shadows = ShadowRenderer::new(
        device.clone(),
        queue.clone(),
        &bind_group_layout,
        OUTPUT_FORMAT,
    );

    let output_texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("luvatrix output frame"),
        size: wgpu::Extent3d {
            width,
            height,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: OUTPUT_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
        view_formats: &[],
        texture_binding_view_dimension: None,
    });
    let output_view = output_texture.create_view(&wgpu::TextureViewDescriptor::default());

    HeadlessRenderer {
        adapter_name,
        adapter_backend,
        width,
        height,
        device,
        queue,
        pipeline,
        uniform_buffer,
        instance_buffer,
        bind_group,
        output_texture,
        output_view,
        images,
        shadows,
        assets: AssetTable::new(),
        asset_key_map: std::collections::HashMap::new(),
        content_offset: (0.0, 0.0),
        frame_logical: (width as f32, height as f32),
        batch: None,
        fonts: None,
        text_pipeline: None,
        atlas: AtlasRegistry::new(),
        text_groups: Vec::new(),
        last_text_stats: PresentTextStats::default(),
    }
}

/// Split a frame into its shape-only frame (Clear + non-text nodes, order
/// preserved) and its text nodes with their colors. Text routing lives in
/// the text module per the row's scope; the shape batch never sees text
/// nodes (RUST-03's unsupported-node contract stays intact for them).
pub(crate) fn split_text_nodes(frame: &SceneFrame) -> (SceneFrame, Vec<(&SceneNode, Rgba)>) {
    let mut text_nodes = Vec::new();
    let mut nodes = Vec::with_capacity(frame.nodes.len());
    for node in &frame.nodes {
        match node {
            SceneNode::Text { color_rgba, .. } => text_nodes.push((node, *color_rgba)),
            _ => nodes.push(node.clone()),
        }
    }
    let mut shapes = frame.clone();
    shapes.nodes = nodes;
    (shapes, text_nodes)
}

pub(crate) fn instance_descriptor() -> wgpu::InstanceDescriptor {
    let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
    descriptor.backends = wgpu::Backends::PRIMARY;
    descriptor
}

pub(crate) fn request_adapter(
    instance: &wgpu::Instance,
    metal_first: bool,
) -> Result<wgpu::Adapter, RenderError> {
    if metal_first {
        let metal = pollster::block_on(instance.enumerate_adapters(wgpu::Backends::METAL));
        if let Some(adapter) = metal.into_iter().next() {
            return Ok(adapter);
        }
    }
    let primary = pollster::block_on(instance.enumerate_adapters(wgpu::Backends::PRIMARY));
    primary.into_iter().next().ok_or(RenderError::NoAdapter(
        "no Vulkan/Metal/DX12 adapter enumerated".to_string(),
    ))
}

/// Enumerate adapters from exactly the requested backend set (RUST-11's
/// forced-backend lanes): no fallback, no silent re-selection.
pub(crate) fn request_adapter_for(
    instance: &wgpu::Instance,
    backends: wgpu::Backends,
) -> Result<wgpu::Adapter, RenderError> {
    let adapters = pollster::block_on(instance.enumerate_adapters(backends));
    adapters
        .into_iter()
        .next()
        .ok_or(RenderError::NoAdapter(format!(
            "no adapter enumerated for {backends:?}"
        )))
}

pub(crate) fn request_device(
    adapter: &wgpu::Adapter,
) -> Result<(wgpu::Device, wgpu::Queue), RenderError> {
    let limits = requestable_limits(&adapter.limits());
    pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
        label: Some("luvatrix runtime device"),
        required_limits: limits,
        ..Default::default()
    }))
    .map_err(|err: wgpu::RequestDeviceError| RenderError::Wgpu(err.to_string()))
}

/// The device limits the runtime requests: the wgpu defaults, clamped to
/// the adapter's supported limits where the defaults exceed them. The
/// known case is the iOS simulator's Metal adapter capping inter-stage
/// shader variables at 15 against the default 16 (the RUST-10/M2 platform
/// quirk the row's stage B anticipated); the scene and text shaders use
/// at most 5 inter-stage locations, so the clamp changes nothing on any
/// adapter that supports the defaults.
pub(crate) fn requestable_limits(supported: &wgpu::Limits) -> wgpu::Limits {
    let defaults = wgpu::Limits::default();
    wgpu::Limits {
        max_inter_stage_shader_variables: defaults
            .max_inter_stage_shader_variables
            .min(supported.max_inter_stage_shader_variables),
        ..defaults
    }
}

pub(crate) fn create_bind_group_layout(device: &wgpu::Device) -> wgpu::BindGroupLayout {
    device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("luvatrix frame uniform layout"),
        entries: &[wgpu::BindGroupLayoutEntry {
            binding: 0,
            visibility: wgpu::ShaderStages::VERTEX,
            ty: wgpu::BindingType::Buffer {
                ty: wgpu::BufferBindingType::Uniform,
                has_dynamic_offset: false,
                min_binding_size: wgpu::BufferSize::new(16),
            },
            count: None,
        }],
    })
}

pub(crate) fn create_bind_group(
    device: &wgpu::Device,
    layout: &wgpu::BindGroupLayout,
    uniform_buffer: &wgpu::Buffer,
) -> wgpu::BindGroup {
    device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("luvatrix frame bind group"),
        layout,
        entries: &[wgpu::BindGroupEntry {
            binding: 0,
            resource: uniform_buffer.as_entire_binding(),
        }],
    })
}

pub(crate) fn create_pipeline(
    device: &wgpu::Device,
    bind_group_layout: &wgpu::BindGroupLayout,
    target_format: wgpu::TextureFormat,
) -> wgpu::RenderPipeline {
    let shader = device.create_shader_module(wgpu::include_wgsl!("scene.wgsl"));
    let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("luvatrix scene pipeline layout"),
        bind_group_layouts: &[Some(bind_group_layout)],
        immediate_size: 0,
    });
    let vertex_buffers = wgpu::VertexBufferLayout {
        array_stride: u64::from(INSTANCE_STRIDE),
        step_mode: wgpu::VertexStepMode::Instance,
        attributes: &[
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Float32x4,
                offset: 0,
                shader_location: 0,
            },
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Uint32,
                offset: 16,
                shader_location: 1,
            },
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Float32,
                offset: 20,
                shader_location: 2,
            },
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Unorm8x4,
                offset: 24,
                shader_location: 3,
            },
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Unorm8x4,
                offset: 28,
                shader_location: 4,
            },
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Float32,
                offset: 32,
                shader_location: 5,
            },
            wgpu::VertexAttribute {
                format: wgpu::VertexFormat::Uint32,
                offset: 36,
                shader_location: 6,
            },
        ],
    };
    device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("luvatrix scene pipeline"),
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
    })
}

pub(crate) fn uniform_bytes(
    logical_width: f32,
    logical_height: f32,
    content_offset: (f64, f64),
) -> [u8; 16] {
    let mut out = [0u8; 16];
    out[0..4].copy_from_slice(&logical_width.to_le_bytes());
    out[4..8].copy_from_slice(&logical_height.to_le_bytes());
    out[8..12].copy_from_slice(&(content_offset.0 as f32).to_le_bytes());
    out[12..16].copy_from_slice(&(content_offset.1 as f32).to_le_bytes());
    out
}

pub(crate) fn padded_row_bytes(width: u32) -> u32 {
    (width * 4).div_ceil(256) * 256
}

#[cfg(test)]
mod limits_tests {
    use super::requestable_limits;

    #[test]
    fn clamps_to_the_adapter_support_on_the_inter_stage_cap() {
        let supported = wgpu::Limits {
            max_inter_stage_shader_variables: 15,
            ..Default::default()
        };
        assert_eq!(
            requestable_limits(&supported).max_inter_stage_shader_variables,
            15,
            "the iOS simulator's Metal adapter caps inter-stage variables at 15"
        );
    }

    #[test]
    fn keeps_the_defaults_where_the_adapter_supports_them() {
        let supported = wgpu::Limits::default();
        assert_eq!(
            requestable_limits(&supported).max_inter_stage_shader_variables,
            supported.max_inter_stage_shader_variables
        );
    }
}
