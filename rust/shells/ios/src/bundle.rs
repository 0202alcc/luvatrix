//! Scene-app bundle loading: scene document, interaction prototype, asset
//! manifest, pre-rasterized payloads, and app-embedded font sources.

use std::fmt;
use std::path::{Path, PathBuf};

use luvatrix_runtime::AssetTable;
use luvatrix_scene::{SceneDocument, ScenePrototype};

/// How payload-less assets resolve.
///
/// `Strict` is the production contract: every image node's asset id must
/// have a payload file. `Substitute` is the smoke-lane contract: a missing
/// payload substitutes a neutral synthetic quad at the referencing node's
/// dimensions and the substitution is recorded as loud evidence (the
/// parity gate's skipped/substituted-node precedent).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PayloadPolicy {
    Strict,
    Substitute,
}

/// One substituted asset (smoke-lane evidence, numeric/text only).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AssetSubstitution {
    pub asset_id: String,
    pub width: u32,
    pub height: u32,
}

/// A loaded scene-app bundle: everything the shell needs to present and
/// interact, with no Python and no network anywhere on the path.
#[derive(Debug)]
pub struct SceneAppBundle {
    pub document: SceneDocument,
    pub prototype: Option<ScenePrototype>,
    pub assets: AssetTable,
    pub substitutions: Vec<AssetSubstitution>,
    pub font_dirs: Vec<PathBuf>,
}

/// Fail-closed bundle errors, each naming the file or asset id that failed.
#[derive(Debug)]
pub enum ShellError {
    /// A required bundle file is absent.
    MissingFile(PathBuf),
    /// Filesystem failure while reading a bundle file.
    Io(PathBuf, std::io::Error),
    /// Malformed JSON (or a parse/validation failure inside it).
    Parse { file: String, message: String },
    /// A contract violation with an actionable message (traversal ids,
    /// manifest mismatches, bad sidecars, interpreter build failures).
    Invalid(String),
    /// Strict policy found an asset id with no payload file.
    MissingPayload { asset_id: String },
    /// A payload file exists but its sidecar/bytes are inconsistent.
    Payload { asset_id: String, message: String },
}

impl fmt::Display for ShellError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ShellError::MissingFile(path) => {
                write!(f, "missing bundle file: {}", path.display())
            }
            ShellError::Io(path, err) => {
                write!(f, "cannot read bundle file {}: {err}", path.display())
            }
            ShellError::Parse { file, message } => {
                write!(f, "malformed {file}: {message}")
            }
            ShellError::Invalid(message) => write!(f, "{message}"),
            ShellError::MissingPayload { asset_id } => {
                write!(
                    f,
                    "strict payload policy: no payload for asset `{asset_id}` \
                     (pre-rasterize payloads at bundle build time, or run the \
                     smoke lane with --allow-asset-substitution)"
                )
            }
            ShellError::Payload { asset_id, message } => {
                write!(f, "payload for asset `{asset_id}`: {message}")
            }
        }
    }
}

impl std::error::Error for ShellError {}

impl SceneAppBundle {
    /// Load a bundle directory. `font_dirs` are extra font source dirs
    /// (the `LUVATRIX_FONT_DIRS` policy path); a bundle-local `fonts/`
    /// dir is prepended when present. Fail-closed on every contract
    /// violation above.
    pub fn load(
        _dir: &Path,
        _policy: PayloadPolicy,
        _font_dirs: &[PathBuf],
    ) -> Result<SceneAppBundle, ShellError> {
        todo!("RUST-10 stage A red: bundle loading not implemented")
    }
}
