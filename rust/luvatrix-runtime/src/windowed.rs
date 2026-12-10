use crate::error::RenderError;
use crate::headless::request_adapter;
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
    pub(crate) pipeline: wgpu::RenderPipeline,
    pub(crate) uniform_buffer: wgpu::Buffer,
    pub(crate) instance_buffer: wgpu::Buffer,
    pub(crate) content_offset: (f64, f64),
    pub(crate) batch: Option<crate::batch::QuadBatch>,
}

impl WindowedRenderer {
    /// Create a renderer presenting to a winit window. Resizes reconfigure
    /// the surface; the pipeline is resolution-independent (pixel-space
    /// geometry plus a frame uniform).
    pub fn new(window: &winit::window::Window) -> Result<WindowedRenderer, RenderError> {
        todo!("RUST-03 green commit: surface creation, Metal-first selection, pipeline setup")
    }

    /// Present a scene document to the surface's current texture.
    pub fn present(&mut self, document: &SceneDocument) -> Result<(), RenderError> {
        todo!("RUST-03 green commit: surface present path")
    }

    /// Handle window resize: reconfigures the surface at the new size.
    pub fn resize(&mut self, width: u32, height: u32) -> Result<(), RenderError> {
        todo!("RUST-03 green commit: surface reconfiguration on resize")
    }

    /// Transform-only revision, same contract as the headless lane.
    pub fn set_content_offset(&mut self, x: f64, y: f64) -> Result<(), RenderError> {
        todo!("RUST-03 green commit: uniform-only content offset update")
    }
}
