use crate::error::SceneError;
use crate::frame::SceneFrame;
use serde::{Deserialize, Serialize};

/// The scene format version this crate reads and writes. v0 is JSON.
pub const SCENE_FORMAT_VERSION: u8 = 0;

/// The canonical scene document: the version envelope plus one frame.
///
/// JSON shape: `{"version": 0, "frame": {...}}`. The emitter side (Python,
/// RUST-02) and the runtime side both speak exactly this shape; the stage A
/// fixtures pin it byte-for-byte.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SceneDocument {
    pub version: u8,
    pub frame: SceneFrame,
}

impl SceneDocument {
    /// Parse and validate a scene document from JSON.
    pub fn from_json_str(text: &str) -> Result<SceneDocument, SceneError> {
        let _ = text;
        todo!("RUST-01 green commit: scene document parsing and validation")
    }

    /// Validate in place: version gate first, then the frame.
    pub fn validate(&mut self) -> Result<(), SceneError> {
        todo!("RUST-01 green commit: version gate and frame validation")
    }

    /// Serialize to the canonical pretty JSON used by the fixture goldens.
    pub fn to_json_pretty(&self) -> String {
        serde_json::to_string_pretty(self).expect("scene document serialization is infallible")
    }
}
