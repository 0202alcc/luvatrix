//! Scene-app bundle loading: scene document, interaction prototype, asset
//! manifest, pre-rasterized payloads, and app-embedded font sources.

use std::fmt;
use std::path::{Path, PathBuf};

use luvatrix_runtime::AssetTable;
use luvatrix_scene::{SceneDocument, SceneNode, ScenePrototype};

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

/// The smallest payload a substituted asset may paint (the cap keeps
/// untrusted scene JSON from demanding huge synthetic buffers).
const MAX_SUBSTITUTE_DIM: i64 = 4096;

/// The synthetic opaque key an emitted (path-shaped) image id maps onto
/// for the renderer's fail-closed `AssetTable` (the bridge's opaque-key
/// contract; the parity gate's `gate-asset-<n>` remap is the positional
/// precedent). Hash-derived so the mapping is order-independent and
/// derivable per-id on both the loader side and the consumer side.
pub fn synthetic_asset_key(image_id: &str) -> String {
    format!(
        "scene-asset-{:016x}",
        luvatrix_runtime::fnv1a64(image_id.as_bytes())
    )
}

impl SceneAppBundle {
    /// Load a bundle directory. `font_dirs` are extra font source dirs
    /// (the `LUVATRIX_FONT_DIRS` policy path); a bundle-local `fonts/`
    /// dir is prepended when present. Fail-closed on every contract
    /// violation above.
    pub fn load(
        dir: &Path,
        policy: PayloadPolicy,
        font_dirs: &[PathBuf],
    ) -> Result<SceneAppBundle, ShellError> {
        let scene_path = dir.join("scene.json");
        let scene_text = read_required(&scene_path)?;
        let document =
            SceneDocument::from_json_str(&scene_text).map_err(|err| ShellError::Parse {
                file: "scene.json".to_string(),
                message: err.to_string(),
            })?;

        let prototype = match read_optional(&dir.join("prototype.json"))? {
            Some(text) => {
                Some(
                    ScenePrototype::from_json_str(&text).map_err(|err| ShellError::Parse {
                        file: "prototype.json".to_string(),
                        message: err.to_string(),
                    })?,
                )
            }
            None => None,
        };

        let manifest_ids = load_manifest_ids(&dir.join("scene-assets.json"))?;
        let image_ids = document
            .frame
            .nodes
            .iter()
            .filter_map(|node| match node {
                SceneNode::Image { image_id, .. } => Some(image_id.as_str()),
                _ => None,
            })
            .collect::<Vec<&str>>();
        if let Some(ids) = manifest_ids.as_ref() {
            for id in &image_ids {
                if !ids.iter().any(|declared| declared == id) {
                    return Err(ShellError::Invalid(format!(
                        "image node references asset id `{id}` that the manifest does not \
                         declare (scene-assets.json is the id contract)"
                    )));
                }
            }
        }

        // Payload lookup is by content-hash filename, never by id-as-path,
        // so untrusted ids cannot traverse. Reject traversal shapes up
        // front anyway: an id that looks like a path attempt is a
        // malformed manifest, not an unresolvable asset.
        for id in &image_ids {
            if id.contains("..") || id.starts_with('/') || id.contains('\\') || id.contains('\0') {
                return Err(ShellError::Invalid(format!(
                    "asset id `{id}` carries a path-traversal shape; ids are opaque keys, \
                     payloads resolve as payloads/<fnv1a64(asset_id)>.rgba"
                )));
            }
        }

        let mut assets = AssetTable::new();
        let mut substitutions = Vec::new();
        for id in &image_ids {
            let hash_name = format!("{:016x}", luvatrix_runtime::fnv1a64(id.as_bytes()));
            let payload_path = dir.join("payloads").join(format!("{hash_name}.rgba"));
            let sidecar_path = dir.join("payloads").join(format!("{hash_name}.json"));
            match (
                std::fs::read(&payload_path),
                std::fs::read_to_string(&sidecar_path),
            ) {
                (Ok(rgba), Ok(sidecar_text)) => {
                    let (width, height) = parse_sidecar(id, &sidecar_text)?;
                    let expected = width as usize * height as usize * 4;
                    if rgba.len() != expected {
                        return Err(ShellError::Payload {
                            asset_id: id.to_string(),
                            message: format!(
                                "sidecar declares {width}x{height} ({expected} bytes) but the \
                                 payload file holds {} bytes",
                                rgba.len()
                            ),
                        });
                    }
                    assets
                        .insert(&synthetic_asset_key(id), width, height, rgba)
                        .map_err(|err| ShellError::Invalid(err.to_string()))?;
                }
                (Err(_), _) if policy == PayloadPolicy::Substitute => {
                    let (width, height) = substitute_dims(&document, id);
                    let bytes = substitute_payload(width, height);
                    assets
                        .insert(&synthetic_asset_key(id), width, height, bytes)
                        .map_err(|err| ShellError::Invalid(err.to_string()))?;
                    substitutions.push(AssetSubstitution {
                        asset_id: id.to_string(),
                        width,
                        height,
                    });
                    eprintln!(
                        "[ios-shell] asset-substituted id={id} {width}x{height} \
                         (no payload in bundle)"
                    );
                }
                (Err(_), _) => {
                    return Err(ShellError::MissingPayload {
                        asset_id: id.to_string(),
                    });
                }
                (Ok(_), Err(_)) => {
                    return Err(ShellError::Payload {
                        asset_id: id.to_string(),
                        message: "the payload's sidecar json is missing or unreadable".to_string(),
                    });
                }
            }
        }

        // Font sources: the bundle's own fonts/ dir (FFL: app-embedded)
        // plus the explicit dirs (the LUVATRIX_FONT_DIRS policy path).
        let mut sources = Vec::new();
        let bundle_fonts = dir.join("fonts");
        if bundle_fonts.is_dir() {
            sources.push(bundle_fonts);
        }
        sources.extend(font_dirs.iter().cloned());

        Ok(SceneAppBundle {
            document,
            prototype,
            assets,
            substitutions,
            font_dirs: sources,
        })
    }
}

fn read_required(path: &Path) -> Result<String, ShellError> {
    std::fs::read_to_string(path).map_err(|err| {
        if err.kind() == std::io::ErrorKind::NotFound {
            ShellError::MissingFile(path.to_path_buf())
        } else {
            ShellError::Io(path.to_path_buf(), err)
        }
    })
}

fn read_optional(path: &Path) -> Result<Option<String>, ShellError> {
    match std::fs::read_to_string(path) {
        Ok(text) => Ok(Some(text)),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(err) => Err(ShellError::Io(path.to_path_buf(), err)),
    }
}

/// The manifest's declared asset ids (None when no manifest file exists).
/// Only ids are read: payloads never inline bytes, and node references are
/// advisory metadata.
fn load_manifest_ids(path: &Path) -> Result<Option<Vec<String>>, ShellError> {
    let text = match read_optional(path)? {
        Some(text) => text,
        None => return Ok(None),
    };
    let value: serde_json::Value =
        serde_json::from_str(&text).map_err(|err| ShellError::Parse {
            file: "scene-assets.json".to_string(),
            message: err.to_string(),
        })?;
    let mut ids = Vec::new();
    if let Some(assets) = value.get("assets").and_then(|a| a.as_array()) {
        for asset in assets {
            let id = asset
                .get("asset_id")
                .and_then(|v| v.as_str())
                .ok_or_else(|| {
                    ShellError::Invalid(
                        "scene-assets.json declares an asset entry without an asset_id string"
                            .to_string(),
                    )
                })?;
            if id.contains("..") || id.starts_with('/') || id.contains('\\') || id.contains('\0') {
                return Err(ShellError::Invalid(format!(
                    "manifest asset id `{id}` carries a path-traversal shape; ids are opaque keys"
                )));
            }
            ids.push(id.to_string());
        }
    }
    Ok(Some(ids))
}

fn parse_sidecar(asset_id: &str, text: &str) -> Result<(u32, u32), ShellError> {
    let value: serde_json::Value =
        serde_json::from_str(text).map_err(|err| ShellError::Payload {
            asset_id: asset_id.to_string(),
            message: format!("sidecar is not valid JSON: {err}"),
        })?;
    let width = value.get("width").and_then(|v| v.as_u64());
    let height = value.get("height").and_then(|v| v.as_u64());
    match (width, height) {
        (Some(width), Some(height)) if width > 0 && height > 0 => Ok((width as u32, height as u32)),
        _ => Err(ShellError::Payload {
            asset_id: asset_id.to_string(),
            message: "sidecar requires positive integer \"width\" and \"height\"".to_string(),
        }),
    }
}

/// The referencing image node's dimensions for a substituted payload
/// (first node wins; the cap keeps untrusted scenes bounded).
fn substitute_dims(document: &SceneDocument, asset_id: &str) -> (u32, u32) {
    for node in &document.frame.nodes {
        if let SceneNode::Image {
            image_id,
            width,
            height,
            ..
        } = node
        {
            if image_id == asset_id {
                let w = ((*width as i64).clamp(1, MAX_SUBSTITUTE_DIM)).max(1) as u32;
                let h = ((*height as i64).clamp(1, MAX_SUBSTITUTE_DIM)).max(1) as u32;
                return (w, h);
            }
        }
    }
    (1, 1)
}

/// A neutral, obviously-synthetic payload (magenta checker): visibly not
/// the authored image, deterministic, and non-blank.
fn substitute_payload(width: u32, height: u32) -> Vec<u8> {
    let mut bytes = Vec::with_capacity((width as usize) * (height as usize) * 4);
    for y in 0..height {
        for x in 0..width {
            let checker = (x / 8 + y / 8) % 2 == 0;
            let (r, g, b) = if checker {
                (255, 0, 255)
            } else {
                (200, 60, 200)
            };
            bytes.extend_from_slice(&[r, g, b, 255]);
        }
    }
    bytes
}
