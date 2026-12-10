use std::fmt;

/// Failure modes for parsing or validating a scene document.
#[derive(Debug)]
pub enum SceneError {
    /// JSON-level failure: malformed JSON, wrong types, unknown enum tags.
    Parse(serde_json::Error),
    /// Schema violation; the message mirrors the Python validator text.
    Validation(String),
}

impl fmt::Display for SceneError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SceneError::Parse(err) => write!(f, "scene format parse error: {err}"),
            SceneError::Validation(message) => write!(f, "scene format error: {message}"),
        }
    }
}

impl std::error::Error for SceneError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            SceneError::Parse(err) => Some(err),
            SceneError::Validation(_) => None,
        }
    }
}

impl From<serde_json::Error> for SceneError {
    fn from(err: serde_json::Error) -> Self {
        SceneError::Parse(err)
    }
}

pub(crate) fn validation_error(message: impl Into<String>) -> SceneError {
    SceneError::Validation(message.into())
}
