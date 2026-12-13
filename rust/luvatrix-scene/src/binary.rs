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
//! Encoding is a pure serialization of an already-valid document (the
//! same posture as the JSON serializer): the version gate is asserted,
//! nodes are emitted in z-sorted order for determinism, but no semantic
//! validation runs — that is decode's job. Decoding is strict and
//! fail-closed: bad magic, unsupported encoding version, non-zero
//! reserved byte, truncated payloads, trailing bytes, invalid UTF-8,
//! unknown node tags, and unknown enum codes are all errors — and the
//! decoded document then runs the same semantic validation as the JSON
//! path (`SceneDocument::validate`), so a binary payload can never
//! smuggle past the Python `__post_init__` validators.

use crate::document::{SceneDocument, SCENE_FORMAT_VERSION};
use crate::error::{validation_error, SceneError};
use crate::frame::PresentationMode;
use crate::node::{AlignHorizontal, AlignVertical, SceneNode, ShaderKind, StrokeAlign};
use crate::Rgba;

/// Magic bytes at the head of every binary v1 payload.
pub const MAGIC: [u8; 4] = *b"LUSC";

/// The binary container version this module reads and writes.
pub const BINARY_ENCODING_VERSION: u8 = 1;

/// Size of the fixed header (everything up to and including `node_count`).
pub const HEADER_LEN: usize = 4 + 1 + 1 + 1 + 1 + 6 * 8 + 2 * 8 + 4;

const NODE_CLEAR: u8 = 1;
const NODE_SHADER_RECT: u8 = 2;
const NODE_RECT: u8 = 3;
const NODE_ROUNDED_RECT: u8 = 4;
const NODE_CIRCLE: u8 = 5;
const NODE_TEXT: u8 = 6;
const NODE_IMAGE: u8 = 7;
const NODE_SHADOW: u8 = 8;

/// Encode a scene-format-v0 document to the deterministic binary v1 wire
/// bytes (the payload the Android shell presents over JNI). Panics on a
/// non-v0 document — the same fail-loud posture as the JSON serializer.
pub fn encode_document(document: &SceneDocument) -> Vec<u8> {
    assert!(
        document.version == SCENE_FORMAT_VERSION,
        "binary v1 encodes scene format v0 documents only (got version {})",
        document.version
    );
    // Deterministic emission order: z-sorted like the JSON path's
    // validate step, without re-running semantic validation. Frames
    // arrive pre-sorted in practice (SceneFrame construction sorts), so
    // the already-sorted case stays O(n).
    let mut nodes = document.frame.nodes.clone();
    if !nodes.is_sorted_by_key(SceneNode::z_index) {
        nodes.sort_by_key(SceneNode::z_index);
    }

    let mut out = Vec::with_capacity(HEADER_LEN + nodes.len() * 64);
    out.extend_from_slice(&MAGIC);
    out.push(BINARY_ENCODING_VERSION);
    out.push(presentation_tag(document.frame.presentation_mode));
    out.push(u8::from(document.frame.retained));
    out.push(0); // reserved
    out.extend_from_slice(&document.frame.revision.to_le_bytes());
    out.extend_from_slice(&document.frame.logical_width.to_le_bytes());
    out.extend_from_slice(&document.frame.logical_height.to_le_bytes());
    out.extend_from_slice(&document.frame.display_width.to_le_bytes());
    out.extend_from_slice(&document.frame.display_height.to_le_bytes());
    out.extend_from_slice(&document.frame.ts_ns.to_le_bytes());
    out.extend_from_slice(&document.frame.content_offset_x.to_le_bytes());
    out.extend_from_slice(&document.frame.content_offset_y.to_le_bytes());
    out.extend_from_slice(&(nodes.len() as u32).to_le_bytes());
    for node in &nodes {
        encode_node(&mut out, node);
    }
    out
}

/// Decode and validate a binary v1 payload back into a scene document.
/// Strict: the whole payload must be consumed by exactly `node_count`
/// well-formed records, and the document then runs full semantic
/// validation.
pub fn decode_document(payload: &[u8]) -> Result<SceneDocument, SceneError> {
    let mut reader = Reader::new(payload);
    let magic = reader.take(4, "magic")?;
    if magic != MAGIC {
        return Err(validation_error(format!(
            "binary scene magic mismatch: {magic:?} (expected {:?})",
            MAGIC
        )));
    }
    let version = reader.u8("encoding version")?;
    if version != BINARY_ENCODING_VERSION {
        return Err(validation_error(format!(
            "unsupported binary encoding version: {version} (expected {BINARY_ENCODING_VERSION})"
        )));
    }
    let presentation = match reader.u8("presentation mode tag")? {
        0 => None,
        1 => Some(PresentationMode::CropFit),
        2 => Some(PresentationMode::PreserveAspect),
        3 => Some(PresentationMode::Stretch),
        tag => {
            return Err(validation_error(format!(
                "unknown presentation mode tag: {tag}"
            )))
        }
    };
    let retained = match reader.u8("retained flag")? {
        0 => false,
        1 => true,
        flag => return Err(validation_error(format!("invalid retained flag: {flag}"))),
    };
    let reserved = reader.u8("reserved byte")?;
    if reserved != 0 {
        return Err(validation_error(format!(
            "reserved header byte must be zero, got {reserved}"
        )));
    }
    let revision = reader.i64("revision")?;
    let logical_width = reader.i64("logical_width")?;
    let logical_height = reader.i64("logical_height")?;
    let display_width = reader.i64("display_width")?;
    let display_height = reader.i64("display_height")?;
    let ts_ns = reader.i64("ts_ns")?;
    let content_offset_x = reader.f64("content_offset_x")?;
    let content_offset_y = reader.f64("content_offset_y")?;
    let node_count = reader.u32("node count")? as usize;
    // Allocation bound (stage H): node_count is untrusted, but every node
    // record needs at least its tag byte, so a count beyond the payload
    // length is a lying header — the capacity is bounded by the payload
    // size and the truncated reads below turn the lie into an error
    // instead of an allocation amplification.
    let mut nodes = Vec::with_capacity(node_count.min(reader.remaining()));
    for _ in 0..node_count {
        nodes.push(decode_node(&mut reader)?);
    }
    if !reader.is_empty() {
        return Err(validation_error(format!(
            "binary scene payload has {} trailing bytes",
            reader.remaining()
        )));
    }

    let mut document = SceneDocument {
        version: SCENE_FORMAT_VERSION,
        frame: crate::SceneFrame {
            revision,
            logical_width,
            logical_height,
            display_width,
            display_height,
            ts_ns,
            presentation_mode: presentation,
            content_offset_x,
            content_offset_y,
            retained,
            nodes,
        },
    };
    document.validate()?;
    Ok(document)
}

fn presentation_tag(mode: Option<PresentationMode>) -> u8 {
    match mode {
        None => 0,
        Some(PresentationMode::CropFit) => 1,
        Some(PresentationMode::PreserveAspect) => 2,
        Some(PresentationMode::Stretch) => 3,
    }
}

fn shader_tag(shader: ShaderKind) -> u8 {
    match shader {
        ShaderKind::Solid => 0,
        ShaderKind::FullSuiteBackground => 1,
    }
}

fn align_h_tag(align: AlignHorizontal) -> u8 {
    match align {
        AlignHorizontal::Left => 0,
        AlignHorizontal::Center => 1,
        AlignHorizontal::Right => 2,
        AlignHorizontal::Justified => 3,
    }
}

fn align_v_tag(align: AlignVertical) -> u8 {
    match align {
        AlignVertical::Top => 0,
        AlignVertical::Center => 1,
        AlignVertical::Bottom => 2,
    }
}

fn encode_rgba(out: &mut Vec<u8>, rgba: Rgba) {
    out.push(rgba.0);
    out.push(rgba.1);
    out.push(rgba.2);
    out.push(rgba.3);
}

fn encode_str(out: &mut Vec<u8>, text: &str) {
    let bytes = text.as_bytes();
    out.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
    out.extend_from_slice(bytes);
}

fn encode_opt_f64(out: &mut Vec<u8>, value: Option<f64>) {
    match value {
        None => out.push(0),
        Some(value) => {
            out.push(1);
            out.extend_from_slice(&value.to_le_bytes());
        }
    }
}

fn encode_opt_str(out: &mut Vec<u8>, value: Option<&str>) {
    match value {
        None => out.push(0),
        Some(value) => {
            out.push(1);
            encode_str(out, value);
        }
    }
}

fn encode_node(out: &mut Vec<u8>, node: &SceneNode) {
    match node {
        SceneNode::Clear { color_rgba } => {
            out.push(NODE_CLEAR);
            encode_rgba(out, *color_rgba);
        }
        SceneNode::ShaderRect {
            x,
            y,
            width,
            height,
            shader,
            color_rgba,
            uniforms,
            z_index,
        } => {
            out.push(NODE_SHADER_RECT);
            out.extend_from_slice(&x.to_le_bytes());
            out.extend_from_slice(&y.to_le_bytes());
            out.extend_from_slice(&width.to_le_bytes());
            out.extend_from_slice(&height.to_le_bytes());
            out.push(shader_tag(*shader));
            encode_rgba(out, *color_rgba);
            out.extend_from_slice(&(uniforms.len() as u32).to_le_bytes());
            for uniform in uniforms {
                out.extend_from_slice(&uniform.to_le_bytes());
            }
            out.extend_from_slice(&z_index.to_le_bytes());
        }
        SceneNode::Rect {
            x,
            y,
            width,
            height,
            color_rgba,
            z_index,
        } => {
            out.push(NODE_RECT);
            out.extend_from_slice(&x.to_le_bytes());
            out.extend_from_slice(&y.to_le_bytes());
            out.extend_from_slice(&width.to_le_bytes());
            out.extend_from_slice(&height.to_le_bytes());
            encode_rgba(out, *color_rgba);
            out.extend_from_slice(&z_index.to_le_bytes());
        }
        SceneNode::RoundedRect {
            x,
            y,
            width,
            height,
            radius,
            color_rgba,
            z_index,
            stroke_rgba,
            stroke_width,
            ..
        } => {
            out.push(NODE_ROUNDED_RECT);
            out.extend_from_slice(&x.to_le_bytes());
            out.extend_from_slice(&y.to_le_bytes());
            out.extend_from_slice(&width.to_le_bytes());
            out.extend_from_slice(&height.to_le_bytes());
            out.extend_from_slice(&radius.to_le_bytes());
            encode_rgba(out, *color_rgba);
            out.extend_from_slice(&z_index.to_le_bytes());
            encode_rgba(out, *stroke_rgba);
            out.extend_from_slice(&stroke_width.to_le_bytes());
        }
        SceneNode::Circle {
            cx,
            cy,
            radius,
            fill_rgba,
            stroke_rgba,
            stroke_width,
            z_index,
            ..
        } => {
            out.push(NODE_CIRCLE);
            out.extend_from_slice(&cx.to_le_bytes());
            out.extend_from_slice(&cy.to_le_bytes());
            out.extend_from_slice(&radius.to_le_bytes());
            encode_rgba(out, *fill_rgba);
            encode_rgba(out, *stroke_rgba);
            out.extend_from_slice(&stroke_width.to_le_bytes());
            out.extend_from_slice(&z_index.to_le_bytes());
        }
        SceneNode::Text {
            text,
            x,
            y,
            font_family,
            font_size_px,
            color_rgba,
            z_index,
            max_width_px,
            rotation_deg,
            cache_key,
            line_height_px,
            letter_spacing_px,
            font_weight,
            align_horizontal,
            align_vertical,
            box_width_px,
            box_height_px,
        } => {
            out.push(NODE_TEXT);
            encode_str(out, text);
            out.extend_from_slice(&x.to_le_bytes());
            out.extend_from_slice(&y.to_le_bytes());
            encode_str(out, font_family);
            out.extend_from_slice(&font_size_px.to_le_bytes());
            encode_rgba(out, *color_rgba);
            out.extend_from_slice(&z_index.to_le_bytes());
            encode_opt_f64(out, *max_width_px);
            out.extend_from_slice(&rotation_deg.to_le_bytes());
            encode_opt_str(out, cache_key.as_deref());
            encode_opt_f64(out, *line_height_px);
            out.extend_from_slice(&letter_spacing_px.to_le_bytes());
            out.extend_from_slice(&font_weight.to_le_bytes());
            out.push(align_h_tag(*align_horizontal));
            out.push(align_v_tag(*align_vertical));
            encode_opt_f64(out, *box_width_px);
            encode_opt_f64(out, *box_height_px);
        }
        SceneNode::Image {
            image_id,
            x,
            y,
            width,
            height,
            z_index,
        } => {
            out.push(NODE_IMAGE);
            encode_str(out, image_id);
            out.extend_from_slice(&x.to_le_bytes());
            out.extend_from_slice(&y.to_le_bytes());
            out.extend_from_slice(&width.to_le_bytes());
            out.extend_from_slice(&height.to_le_bytes());
            out.extend_from_slice(&z_index.to_le_bytes());
        }
        SceneNode::Shadow {
            x,
            y,
            width,
            height,
            radius,
            color_rgba,
            offset_x,
            offset_y,
            blur_radius,
            spread,
            z_index,
        } => {
            out.push(NODE_SHADOW);
            out.extend_from_slice(&x.to_le_bytes());
            out.extend_from_slice(&y.to_le_bytes());
            out.extend_from_slice(&width.to_le_bytes());
            out.extend_from_slice(&height.to_le_bytes());
            out.extend_from_slice(&radius.to_le_bytes());
            encode_rgba(out, *color_rgba);
            out.extend_from_slice(&offset_x.to_le_bytes());
            out.extend_from_slice(&offset_y.to_le_bytes());
            out.extend_from_slice(&blur_radius.to_le_bytes());
            out.extend_from_slice(&spread.to_le_bytes());
            out.extend_from_slice(&z_index.to_le_bytes());
        }
    }
}

fn decode_node(reader: &mut Reader<'_>) -> Result<SceneNode, SceneError> {
    let tag = reader.u8("node tag")?;
    let node = match tag {
        NODE_CLEAR => SceneNode::Clear {
            color_rgba: reader.rgba("clear color")?,
        },
        NODE_SHADER_RECT => SceneNode::ShaderRect {
            x: reader.f64("shader_rect x")?,
            y: reader.f64("shader_rect y")?,
            width: reader.f64("shader_rect width")?,
            height: reader.f64("shader_rect height")?,
            shader: match reader.u8("shader tag")? {
                0 => ShaderKind::Solid,
                1 => ShaderKind::FullSuiteBackground,
                tag => return Err(validation_error(format!("unknown shader tag: {tag}"))),
            },
            color_rgba: reader.rgba("shader_rect color")?,
            uniforms: {
                let count = reader.u32("uniform count")? as usize;
                let mut uniforms = Vec::with_capacity(count);
                for _ in 0..count {
                    uniforms.push(reader.f64("uniform")?);
                }
                uniforms
            },
            z_index: reader.i64("shader_rect z_index")?,
        },
        NODE_RECT => SceneNode::Rect {
            x: reader.f64("rect x")?,
            y: reader.f64("rect y")?,
            width: reader.f64("rect width")?,
            height: reader.f64("rect height")?,
            color_rgba: reader.rgba("rect color")?,
            z_index: reader.i64("rect z_index")?,
        },
        NODE_ROUNDED_RECT => SceneNode::RoundedRect {
            x: reader.f64("rounded_rect x")?,
            y: reader.f64("rounded_rect y")?,
            width: reader.f64("rounded_rect width")?,
            height: reader.f64("rounded_rect height")?,
            radius: reader.f64("rounded_rect radius")?,
            color_rgba: reader.rgba("rounded_rect color")?,
            z_index: reader.i64("rounded_rect z_index")?,
            stroke_rgba: reader.rgba("rounded_rect stroke")?,
            stroke_width: reader.f64("rounded_rect stroke_width")?,
            stroke_align: StrokeAlign::Inside,
        },
        NODE_CIRCLE => SceneNode::Circle {
            cx: reader.f64("circle cx")?,
            cy: reader.f64("circle cy")?,
            radius: reader.f64("circle radius")?,
            fill_rgba: reader.rgba("circle fill")?,
            stroke_rgba: reader.rgba("circle stroke")?,
            stroke_width: reader.f64("circle stroke_width")?,
            stroke_align: StrokeAlign::Inside,
            z_index: reader.i64("circle z_index")?,
        },
        NODE_TEXT => {
            let text = reader.str("text")?;
            let x = reader.f64("text x")?;
            let y = reader.f64("text y")?;
            let font_family = reader.str("text font_family")?;
            let font_size_px = reader.f64("text font_size_px")?;
            let color_rgba = reader.rgba("text color")?;
            let z_index = reader.i64("text z_index")?;
            let max_width_px = reader.opt_f64("text max_width_px")?;
            let rotation_deg = reader.f64("text rotation_deg")?;
            let cache_key = reader.opt_str("text cache_key")?;
            let line_height_px = reader.opt_f64("text line_height_px")?;
            let letter_spacing_px = reader.f64("text letter_spacing_px")?;
            let font_weight = reader.i64("text font_weight")?;
            let align_horizontal = match reader.u8("text align_horizontal tag")? {
                0 => AlignHorizontal::Left,
                1 => AlignHorizontal::Center,
                2 => AlignHorizontal::Right,
                3 => AlignHorizontal::Justified,
                tag => {
                    return Err(validation_error(format!(
                        "unknown text align_horizontal tag: {tag}"
                    )))
                }
            };
            let align_vertical = match reader.u8("text align_vertical tag")? {
                0 => AlignVertical::Top,
                1 => AlignVertical::Center,
                2 => AlignVertical::Bottom,
                tag => {
                    return Err(validation_error(format!(
                        "unknown text align_vertical tag: {tag}"
                    )))
                }
            };
            let box_width_px = reader.opt_f64("text box_width_px")?;
            let box_height_px = reader.opt_f64("text box_height_px")?;
            SceneNode::Text {
                text,
                x,
                y,
                font_family,
                font_size_px,
                color_rgba,
                z_index,
                max_width_px,
                rotation_deg,
                cache_key,
                line_height_px,
                letter_spacing_px,
                font_weight,
                align_horizontal,
                align_vertical,
                box_width_px,
                box_height_px,
            }
        }
        NODE_IMAGE => SceneNode::Image {
            image_id: reader.str("image_id")?,
            x: reader.f64("image x")?,
            y: reader.f64("image y")?,
            width: reader.f64("image width")?,
            height: reader.f64("image height")?,
            z_index: reader.i64("image z_index")?,
        },
        NODE_SHADOW => SceneNode::Shadow {
            x: reader.f64("shadow x")?,
            y: reader.f64("shadow y")?,
            width: reader.f64("shadow width")?,
            height: reader.f64("shadow height")?,
            radius: reader.f64("shadow radius")?,
            color_rgba: reader.rgba("shadow color")?,
            offset_x: reader.f64("shadow offset_x")?,
            offset_y: reader.f64("shadow offset_y")?,
            blur_radius: reader.f64("shadow blur_radius")?,
            spread: reader.f64("shadow spread")?,
            z_index: reader.i64("shadow z_index")?,
        },
        tag => {
            return Err(validation_error(format!(
                "unknown binary scene node tag: {tag}"
            )))
        }
    };
    Ok(node)
}

/// Strict little-endian cursor over the payload: every read either succeeds
/// with a complete value or fails with the field that was truncated.
struct Reader<'a> {
    payload: &'a [u8],
    offset: usize,
}

impl<'a> Reader<'a> {
    fn new(payload: &'a [u8]) -> Reader<'a> {
        Reader { payload, offset: 0 }
    }

    fn remaining(&self) -> usize {
        self.payload.len() - self.offset
    }

    fn is_empty(&self) -> bool {
        self.remaining() == 0
    }

    fn take(&mut self, len: usize, what: &str) -> Result<&'a [u8], SceneError> {
        if self.remaining() < len {
            return Err(validation_error(format!(
                "binary scene payload truncated: {what} needs {len} bytes, {} left",
                self.remaining()
            )));
        }
        let slice = &self.payload[self.offset..self.offset + len];
        self.offset += len;
        Ok(slice)
    }

    fn u8(&mut self, what: &str) -> Result<u8, SceneError> {
        Ok(self.take(1, what)?[0])
    }

    fn u32(&mut self, what: &str) -> Result<u32, SceneError> {
        Ok(u32::from_le_bytes(
            self.take(4, what)?.try_into().expect("slice length"),
        ))
    }

    fn i64(&mut self, what: &str) -> Result<i64, SceneError> {
        Ok(i64::from_le_bytes(
            self.take(8, what)?.try_into().expect("slice length"),
        ))
    }

    fn f64(&mut self, what: &str) -> Result<f64, SceneError> {
        Ok(f64::from_le_bytes(
            self.take(8, what)?.try_into().expect("slice length"),
        ))
    }

    fn rgba(&mut self, what: &str) -> Result<Rgba, SceneError> {
        let bytes = self.take(4, what)?;
        Ok(Rgba(bytes[0], bytes[1], bytes[2], bytes[3]))
    }

    fn str(&mut self, what: &str) -> Result<String, SceneError> {
        let len = self.u32(what)?;
        let bytes = self.take(len as usize, what)?;
        std::str::from_utf8(bytes)
            .map(|text| text.to_string())
            .map_err(|_| validation_error(format!("{what} is not valid UTF-8")))
    }

    fn opt_f64(&mut self, what: &str) -> Result<Option<f64>, SceneError> {
        match self.u8(what)? {
            0 => Ok(None),
            1 => self.f64(what).map(Some),
            tag => Err(validation_error(format!(
                "invalid option tag for {what}: {tag}"
            ))),
        }
    }

    fn opt_str(&mut self, what: &str) -> Result<Option<String>, SceneError> {
        match self.u8(what)? {
            0 => Ok(None),
            1 => self.str(what).map(Some),
            tag => Err(validation_error(format!(
                "invalid option tag for {what}: {tag}"
            ))),
        }
    }
}

// The scene format version is a property of the decoded document, not a
// wire field: encoding v1 is defined as the container for scene format
// version `SCENE_FORMAT_VERSION` and decode pins it there.
const _: () = assert!(SCENE_FORMAT_VERSION == 0);
