use std::fmt;

/// Failure modes for scene presentation.
#[derive(Debug)]
pub enum RenderError {
    /// No suitable wgpu adapter on this machine (e.g. missing Vulkan ICD).
    NoAdapter(String),
    /// A node kind outside this row's shape scope was presented.
    UnsupportedNode(String),
    /// The frame's instance count exceeds the bounded batch capacity.
    TooManyQuads { count: usize, max: usize },
    /// A Clear node appeared anywhere but the first position.
    ClearNotFirst,
    /// No frame has been presented yet.
    NotPresented,
    /// The window surface is gone or cannot be configured.
    SurfaceLost(String),
    /// A text-pipeline failure (font resolution, shaping, atlas bounds).
    Text(String),
    /// A wgpu-level failure with its message.
    Wgpu(String),
}

impl fmt::Display for RenderError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            RenderError::NoAdapter(detail) => write!(
                f,
                "no wgpu adapter available (install a Vulkan ICD such as \
                 mesa-vulkan-drivers/lavapipe for headless runs): {detail}"
            ),
            RenderError::UnsupportedNode(kind) => {
                write!(
                    f,
                    "scene v0 renderer core does not support {kind} nodes yet"
                )
            }
            RenderError::TooManyQuads { count, max } => {
                write!(
                    f,
                    "frame has {count} quads, over the bounded batch capacity of {max}"
                )
            }
            RenderError::ClearNotFirst => {
                write!(f, "scene v0 requires the Clear node to be the first node")
            }
            RenderError::NotPresented => write!(f, "no frame presented yet"),
            RenderError::SurfaceLost(detail) => write!(f, "window surface unavailable: {detail}"),
            RenderError::Text(detail) => write!(f, "text pipeline error: {detail}"),
            RenderError::Wgpu(detail) => write!(f, "wgpu error: {detail}"),
        }
    }
}

impl std::error::Error for RenderError {}

impl From<wgpu::RequestAdapterError> for RenderError {
    fn from(err: wgpu::RequestAdapterError) -> Self {
        RenderError::NoAdapter(err.to_string())
    }
}

impl From<crate::text::TextError> for RenderError {
    fn from(err: crate::text::TextError) -> Self {
        RenderError::Text(err.0)
    }
}
