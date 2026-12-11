//! Binary scene encoding v1 (resolved D7): the LVXS successor wire format.
//!
//! Scene format v0 travels as canonical JSON through M1 (the authoring
//! emitters and the fixtures pin that shape). At M3 the mobile payload
//! sizes demanded a binary encoding, so this module defines encoding **v1
//! of the binary container** for the same scene-format-v0 document — a
//! strict, deterministic, little-endian byte layout emitted by the Python
//! side (`luvatrix_core.core.scene_binary`) and decoded by the Rust
//! runtime (the Android JNI shell hands `libluvatrix_runtime.so` payloads
//! produced by this encoder). The committed fixture
//! `tests/fixtures/all_nodes.bin` pins the two implementations
//! byte-for-byte so they can never drift.
//!
//! Layout (all integers little-endian; `f64` = IEEE-754 LE):
//!
//! ```text
//! magic            4s    b"LUSC"
//! encoding version u8    1 (BINARY_ENCODING_VERSION)
//! presentation tag u8    0 none, 1 crop_fit, 2 preserve_aspect, 3 stretch
//! retained         u8    0 / 1
//! reserved         u8    0 (rejected when non-zero)
//! revision         i64
//! logical_width    i64
//! logical_height   i64
//! display_width    i64
//! display_height   i64
//! ts_ns            i64
//! content_offset_x f64
//! content_offset_y f64
//! node_count       u32
//! node records     ...   tag u8 + fields, in the frame's z-sorted order
//! ```
//!
//! Node records (str = `u32` byte length + UTF-8; rgba = 4 × u8;
//! `opt-f64`/`opt-str` = u8 tag (0 none, 1 some) + payload when some):
//!
//! | tag | node         | fields |
//! |-----|--------------|--------|
//! | 1   | clear        | rgba |
//! | 2   | shader_rect  | x, y, w, h f64; shader u8 (0 solid, 1 full_suite_background); rgba; uniform_count u32; uniforms f64[] |
//! | 3   | rect         | x, y, w, h f64; rgba; z_index i64 |
//! | 4   | rounded_rect | x, y, w, h, radius f64; rgba; z_index i64; stroke_rgba; stroke_width f64 |
//! | 5   | circle       | cx, cy, radius f64; fill_rgba; stroke_rgba; stroke_width f64; z_index i64 |
//! | 6   | text         | text str; x, y f64; font_family str; font_size_px f64; color_rgba; z_index i64; max_width_px opt-f64; rotation_deg f64; cache_key opt-str; line_height_px opt-f64; letter_spacing_px f64; font_weight i64; align_horizontal u8 (0 LEFT, 1 CENTER, 2 RIGHT, 3 JUSTIFIED); align_vertical u8 (0 TOP, 1 CENTER, 2 BOTTOM); box_width_px opt-f64; box_height_px opt-f64 |
//! | 7   | image        | image_id str; x, y, w, h f64; z_index i64 |
//! | 8   | shadow       | x, y, w, h, radius f64; color_rgba; offset_x, offset_y, blur_radius, spread f64; z_index i64 |
//!
//! Decoding is strict and fail-closed: bad magic, unsupported encoding
//! version, non-zero reserved byte, truncated payloads, trailing bytes,
//! invalid UTF-8, unknown node tags, and unknown enum codes are all
//! errors — and the decoded document then runs the same semantic
//! validation as the JSON path (`SceneDocument::validate`), so a binary
//! payload can never smuggle past the Python `__post_init__` validators.

use crate::document::{SceneDocument, SCENE_FORMAT_VERSION};
use crate::error::SceneError;

/// Magic bytes at the head of every binary v1 payload.
pub const MAGIC: [u8; 4] = *b"LUSC";

/// The binary container version this module reads and writes.
pub const BINARY_ENCODING_VERSION: u8 = 1;

/// Size of the fixed header (everything up to and including `node_count`).
pub const HEADER_LEN: usize = 4 + 1 + 1 + 1 + 1 + 6 * 8 + 2 * 8 + 4;

/// Encode a scene-format-v0 document to the deterministic binary v1 wire
/// bytes (the payload the Android shell presents over JNI).
pub fn encode_document(document: &SceneDocument) -> Vec<u8> {
    todo!("RUST-11 stage B: binary scene encoding v1")
}

/// Decode and validate a binary v1 payload back into a scene document.
/// Strict: the whole payload must be consumed by exactly `node_count`
/// well-formed records.
pub fn decode_document(payload: &[u8]) -> Result<SceneDocument, SceneError> {
    todo!("RUST-11 stage B: binary scene encoding v1")
}

// The scene format version is a property of the decoded document, not a
// wire field: encoding v1 is defined as the container for scene format
// version `SCENE_FORMAT_VERSION` and decode pins it there.
const _: () = assert!(SCENE_FORMAT_VERSION == 0);
