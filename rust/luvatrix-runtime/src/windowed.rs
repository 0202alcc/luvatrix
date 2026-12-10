use crate::batch::{QuadBatch, INSTANCE_STRIDE, MAX_INSTANCES};
use crate::error::RenderError;
use crate::headless::{
    create_bind_group, create_bind_group_layout, create_pipeline, instance_descriptor,
    request_adapter, request_device, uniform_bytes,
};
use luvatrix_scene::SceneDocument;

/// Windowed scene renderer over a winit window: same batched pipeline as the
/// headless lane, presented to a surface with resize handling. Metal is
/// preferred when present (the M1 lane); other platforms fall back to
/// wgpu's primary backends.
///
/// Compiled on every platform in this row; exercised on a real window from
/// RUST-08 (the Mac gate) — the headless VM has no display, so this path is
/// not covered by the stage A tests here.
pub struct WindowedRenderer {
    pub(crate) device: wgpu::Device,
    pub(crate) queue: wgpu::Queue,
    pub(crate) surface: wgpu::Surface<'static>,
    pub(crate) surface_format: wgpu::TextureFormat,
    pub(crate) pipeline: wgpu::RenderPipeline,
    pub(crate) uniform_buffer: wgpu::Buffer,
    pub(crate) instance_buffer: wgpu::Buffer,
    pub(crate) bind_group: wgpu::BindGroup,
    pub(crate) width: u32,
    pub(crate) height: u32,
    pub(crate) content_offset: (f64, f64),
    pub(crate) batch: Option<QuadBatch>,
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
        let surface_format = capabilities
            .formats
            .iter()
            .copied()
            .find(|format| *format == wgpu::TextureFormat::Rgba8Unorm)
            .or_else(|| capabilities.formats.first().copied())
            .ok_or_else(|| RenderError::SurfaceLost("surface reports no formats".into()))?;

        let size = window.inner_size();
        let width = size.width.max(1);
        let height = size.height.max(1);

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

        let mut renderer = WindowedRenderer {
            device,
            queue,
            surface,
            surface_format,
            pipeline,
            uniform_buffer,
            instance_buffer,
            bind_group,
            width,
            height,
            content_offset: (0.0, 0.0),
            batch: None,
        };
        renderer.configure_surface(width, height);
        Ok(renderer)
    }

    /// Present a scene document to the surface's current texture.
    pub fn present(&mut self, document: &SceneDocument) -> Result<(), RenderError> {
        let batch = QuadBatch::build(&document.frame)?;
        self.content_offset = (
            document.frame.content_offset_x,
            document.frame.content_offset_y,
        );
        let uniform = uniform_bytes(self.width as f32, self.height as f32, self.content_offset);
        self.queue.write_buffer(&self.uniform_buffer, 0, &uniform);
        self.queue
            .write_buffer(&self.instance_buffer, 0, batch.instance_bytes());
        self.render_to_surface(&batch)?;
        self.batch = Some(batch);
        Ok(())
    }

    /// Handle window resize: reconfigures the surface at the new size.
    pub fn resize(&mut self, width: u32, height: u32) -> Result<(), RenderError> {
        self.configure_surface(width.max(1), height.max(1));
        Ok(())
    }

    /// Transform-only revision, same contract as the headless lane: updates
    /// the offset uniform and re-presents the retained batch to the surface
    /// without rebuilding any geometry. Requires a prior `present`.
    pub fn set_content_offset(&mut self, x: f64, y: f64) -> Result<(), RenderError> {
        let batch = self.batch.as_ref().ok_or(RenderError::NotPresented)?;
        self.content_offset = (x, y);
        let uniform = uniform_bytes(self.width as f32, self.height as f32, self.content_offset);
        self.queue.write_buffer(&self.uniform_buffer, 0, &uniform);
        self.render_to_surface(batch)
    }

    fn render_to_surface(&self, batch: &QuadBatch) -> Result<(), RenderError> {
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
            pass.set_pipeline(&self.pipeline);
            pass.set_bind_group(0, &self.bind_group, &[]);
            pass.set_vertex_buffer(0, self.instance_buffer.slice(..));
            pass.draw(0..4, 0..batch.instance_count() as u32);
        }
        self.queue.submit([encoder.finish()]);
        self.queue.present(frame);
        Ok(())
    }

    fn configure_surface(&mut self, width: u32, height: u32) {
        self.width = width;
        self.height = height;
        self.surface.configure(
            &self.device,
            &wgpu::SurfaceConfiguration {
                usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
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
