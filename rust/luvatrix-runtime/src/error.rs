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
    /// An image id that is not a valid opaque key: path separators, `..`
    /// components, leading dots, control characters, or over-length ids.
    InvalidAssetId { image_id: String },
    /// A valid-shaped image id that resolves to no asset in the table.
    MissingAsset { image_id: String },
    /// The asset payload's FNV-1a hash does not match the table's hash.
    AssetHashMismatch {
        image_id: String,
        expected: u64,
        actual: u64,
    },
    /// The asset payload's byte count does not match width * height * 4.
    AssetBytesMismatch {
        image_id: String,
        expected: usize,
        actual: usize,
    },
    /// A single asset payload over the per-asset byte bound.
    AssetTooLarge {
        image_id: String,
        bytes: u64,
        max: u64,
    },
    /// Asset dimensions outside `[1, MAX_ASSET_DIM]`.
    AssetDimsInvalid {
        image_id: String,
        width: u32,
        height: u32,
        max: u32,
    },
    /// The table's total payload bytes over the table-wide bound.
    AssetTableBytesExceeded { bytes: u64, max: u64 },
    /// A shadow blur radius over the bounded gaussian kernel support.
    ShadowBlurUnsupported { blur_radius: f64, max: f64 },
    /// A shadow silhouette texture over the dimension bound.
    ShadowTextureTooLarge { width: u64, height: u64, max: u64 },
    /// A frame's texture working set over the cache budget (images or
    /// shadows); never an unbounded upload.
    TextureBudgetExceeded { needed: u64, budget: u64 },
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
            RenderError::InvalidAssetId { image_id } => write!(
                f,
                "invalid image id {image_id:?}: ids are opaque keys — no path \
                 separators, no '..' components, no leading dot, no control \
                 characters, at most {} bytes",
                crate::images::MAX_IMAGE_ID_LEN
            ),
            RenderError::MissingAsset { image_id } => {
                write!(f, "image id {image_id:?} is not in the asset table")
            }
            RenderError::AssetHashMismatch {
                image_id,
                expected,
                actual,
            } => write!(
                f,
                "asset {image_id:?} hash mismatch: manifest says {expected}, \
                 payload hashes to {actual}"
            ),
            RenderError::AssetBytesMismatch {
                image_id,
                expected,
                actual,
            } => write!(
                f,
                "asset {image_id:?} payload is {actual} bytes, expected \
                 width * height * 4 = {expected}"
            ),
            RenderError::AssetTooLarge {
                image_id,
                bytes,
                max,
            } => write!(
                f,
                "asset {image_id:?} is {bytes} bytes, over the {max}-byte \
                 per-asset bound"
            ),
            RenderError::AssetDimsInvalid {
                image_id,
                width,
                height,
                max,
            } => write!(
                f,
                "asset {image_id:?} has invalid dimensions {width}x{height}: \
                 dimensions must be between 1 and {max}"
            ),
            RenderError::AssetTableBytesExceeded { bytes, max } => write!(
                f,
                "asset table payload totals {bytes} bytes, over the {max}-byte bound"
            ),
            RenderError::ShadowBlurUnsupported { blur_radius, max } => write!(
                f,
                "shadow blur_radius {blur_radius} exceeds the bounded gaussian \
                 kernel support of {max}"
            ),
            RenderError::ShadowTextureTooLarge { width, height, max } => write!(
                f,
                "shadow silhouette texture {width}x{height} exceeds the \
                 {max}-pixel dimension bound"
            ),
            RenderError::TextureBudgetExceeded { needed, budget } => write!(
                f,
                "frame needs {needed} bytes of texture cache, over the \
                 {budget}-byte budget"
            ),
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
