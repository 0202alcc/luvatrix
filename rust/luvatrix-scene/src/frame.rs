use crate::error::SceneError;
use crate::node::SceneNode;
use serde::{Deserialize, Serialize};

/// How a frame maps onto the display surface, mirroring the Python
/// `presentation_mode` strings.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum PresentationMode {
    #[serde(rename = "crop_fit")]
    CropFit,
    #[serde(rename = "preserve_aspect")]
    PreserveAspect,
    #[serde(rename = "stretch")]
    Stretch,
}

/// The serializable frame header plus the node list.
///
/// Runtime-only fields of the Python `SceneFrame` (telemetry, adaptive
/// quality tier, animation clock) are deliberately not part of the format:
/// v0 is the authoring-to-runtime contract, not a telemetry envelope.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SceneFrame {
    pub revision: i64,
    pub logical_width: i64,
    pub logical_height: i64,
    pub display_width: i64,
    pub display_height: i64,
    pub ts_ns: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub presentation_mode: Option<PresentationMode>,
    #[serde(default)]
    pub content_offset_x: f64,
    #[serde(default)]
    pub content_offset_y: f64,
    #[serde(default)]
    pub retained: bool,
    pub nodes: Vec<SceneNode>,
}

impl SceneFrame {
    /// Range checks in the Python `SceneFrame.__post_init__` order, then
    /// per-node validation, then the stable z-index normalization.
    pub(crate) fn validate(&mut self) -> Result<(), SceneError> {
        todo!("RUST-01 green commit: frame range checks and z-order normalization")
    }
}
