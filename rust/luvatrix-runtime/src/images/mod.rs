//! Scene image assets: the runtime side of the scene-format asset table.
//!
//! Scene v0 references images by opaque `image_id`; the RGBA payload bytes
//! never travel inside the scene JSON. The runtime resolves ids against the
//! asset table (`id -> hash -> bytes`, the RUST-02 emitter contract): each
//! asset carries a FNV-1a 64-bit content hash, its pixel dimensions, and the
//! raw RGBA8 payload. The bridge (RUST-07) and the test lane fill the table;
//! scene documents only name ids.
//!
//! Security posture (stage F): image ids are opaque map keys — they never
//! reach the filesystem, and traversal-shaped ids (path separators, `..`
//! components, leading dots, control characters) are rejected outright so
//! hostile scene JSON cannot smuggle path-like payloads into the table.
//! Payload dimensions and byte counts are bounded, and the GPU texture
//! cache is a bounded LRU keyed by `(hash, width, height)` so re-presents
//! retain textures without unbounded memory growth.

use crate::error::RenderError;
use std::collections::HashMap;

/// Maximum accepted image id length (bytes).
pub const MAX_IMAGE_ID_LEN: usize = 128;

/// Maximum accepted asset dimension per axis.
pub const MAX_ASSET_DIM: u32 = 8192;

/// Maximum accepted bytes for a single asset payload.
pub const MAX_ASSET_BYTES: u64 = 64 * 1024 * 1024;

/// Maximum total payload bytes the table accepts across all assets.
pub const ASSET_TABLE_MAX_BYTES: u64 = 64 * 1024 * 1024;

/// Maximum entries in the GPU image texture cache (the #416 retained-texture
/// pattern caps dynamic layer textures at 64).
pub const IMAGE_CACHE_MAX_ENTRIES: usize = 64;

/// Default GPU texture cache budget in bytes.
pub const IMAGE_CACHE_DEFAULT_BUDGET_BYTES: u64 = 32 * 1024 * 1024;

/// One image asset: id-resolved payload with its content hash.
#[derive(Debug, Clone)]
pub struct ImageAsset {
    hash: u64,
    width: u32,
    height: u32,
    rgba: Vec<u8>,
}

impl ImageAsset {
    pub fn hash(&self) -> u64 {
        self.hash
    }

    pub fn width(&self) -> u32 {
        self.width
    }

    pub fn height(&self) -> u32 {
        self.height
    }

    pub fn rgba(&self) -> &[u8] {
        &self.rgba
    }
}

/// The `id -> hash -> bytes` asset table. Ids are validated on insert and on
/// every lookup, so traversal-shaped ids from scene JSON fail closed.
#[derive(Debug, Default)]
pub struct AssetTable {
    assets: HashMap<String, ImageAsset>,
    payload_bytes: u64,
}

impl AssetTable {
    pub fn new() -> AssetTable {
        AssetTable {
            assets: HashMap::new(),
            payload_bytes: 0,
        }
    }

    /// Insert an asset under `image_id`, computing and storing its FNV-1a
    /// content hash. Returns the hash.
    pub fn insert(
        &mut self,
        image_id: &str,
        width: u32,
        height: u32,
        rgba: Vec<u8>,
    ) -> Result<u64, RenderError> {
        let _ = (image_id, width, height);
        let _ = &mut self.assets;
        let _ = &mut self.payload_bytes;
        let _ = rgba;
        todo!("RUST-05: asset table insert")
    }

    /// Insert an asset whose FNV-1a content hash is already known (the
    /// emitter manifest path); rejects a hash mismatch.
    pub fn insert_with_hash(
        &mut self,
        image_id: &str,
        expected_hash: u64,
        width: u32,
        height: u32,
        rgba: Vec<u8>,
    ) -> Result<(), RenderError> {
        let _ = (image_id, expected_hash, width, height);
        let _ = &mut self.assets;
        let _ = &mut self.payload_bytes;
        let _ = rgba;
        todo!("RUST-05: asset table verified insert")
    }

    /// Resolve an id against the table. Fails closed on traversal-shaped or
    /// otherwise invalid ids (`InvalidAssetId`) and on absent ids
    /// (`MissingAsset`).
    pub fn asset(&self, image_id: &str) -> Result<&ImageAsset, RenderError> {
        let _ = image_id;
        let _ = &self.assets;
        todo!("RUST-05: asset table lookup")
    }

    /// True when the id is valid-shaped and present. Invalid-shaped ids are
    /// absent by definition (the table rejects them at insert).
    pub fn contains(&self, image_id: &str) -> bool {
        let _ = (image_id, &self.assets);
        todo!("RUST-05: asset table membership")
    }

    pub fn len(&self) -> usize {
        self.assets.len()
    }

    pub fn is_empty(&self) -> bool {
        self.assets.is_empty()
    }

    /// Total payload bytes held by the table.
    pub fn payload_bytes(&self) -> u64 {
        self.payload_bytes
    }
}

/// A textured quad drawn through the image pipeline. Scene `image` nodes
/// lower to this shape with `rotation_deg = 0` and `opacity = 1`; the text
/// pipeline (RUST-04) reuses it for rotated glyph quads, and the bridge
/// (RUST-07) for arbitrary layer quads.
#[derive(Debug, Clone)]
pub struct TexturedQuad {
    pub asset_id: String,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    pub rotation_deg: f64,
    /// Opacity multiplier in `[0, 1]` applied over the texture's own alpha.
    pub opacity: f64,
}

impl TexturedQuad {
    pub fn new(asset_id: &str, x: f64, y: f64, width: f64, height: f64) -> TexturedQuad {
        TexturedQuad {
            asset_id: asset_id.to_string(),
            x,
            y,
            width,
            height,
            rotation_deg: 0.0,
            opacity: 1.0,
        }
    }
}
