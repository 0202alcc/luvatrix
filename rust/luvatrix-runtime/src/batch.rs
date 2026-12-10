use crate::error::RenderError;
use crate::fnv1a64;
use luvatrix_scene::{SceneFrame, SceneNode};

/// Bounded quad capacity per present (stage F): a frame over this limit is
/// rejected with `TooManyQuads`, never an unbounded upload.
pub const MAX_INSTANCES: usize = 65_536;

/// Byte stride of one quad instance in the vertex buffer.
pub const INSTANCE_STRIDE: u32 = 32;

/// Shape kinds encoded into the instance stream; the fragment stage switches
/// on these (rect is the rounded-rect SDF with radius 0).
pub const KIND_RECT: u32 = 0;
pub const KIND_ROUNDED: u32 = 1;
pub const KIND_CIRCLE: u32 = 2;

/// One instanced quad batch built from a scene frame: the clear color plus
/// the packed instance bytes, and a geometry digest that changes only when
/// geometry changes — content-offset revisions leave it untouched.
#[derive(Debug)]
pub struct QuadBatch {
    clear_color: [f32; 4],
    instance_bytes: Vec<u8>,
    geometry_digest: u64,
}

impl QuadBatch {
    /// Build the batch for a frame, preserving the frame's node order (the
    /// scene parser's stable z-index sort already ran; within equal z the
    /// emission order draws back to front).
    ///
    /// Scope rules for this row: `Clear` must be the first node; `Rect`,
    /// `RoundedRect`, and `Circle` fills are supported (stroke_width > 0 is
    /// out of scope and errors rather than silently dropping the stroke);
    /// `Text`, `Image`, `Shadow`, and `ShaderRect` belong to RUST-04/05.
    pub fn build(frame: &SceneFrame) -> Result<QuadBatch, RenderError> {
        let nodes = frame.nodes.as_slice();
        let clear_rgba = match nodes.first() {
            Some(SceneNode::Clear { color_rgba }) => *color_rgba,
            _ => return Err(RenderError::ClearNotFirst),
        };
        let clear_color = rgba_to_f32(clear_rgba);

        // Fail fast on the capacity bound before allocating instance bytes.
        let quad_nodes = nodes.len() - 1;
        if quad_nodes > MAX_INSTANCES {
            return Err(RenderError::TooManyQuads {
                count: quad_nodes,
                max: MAX_INSTANCES,
            });
        }

        let mut instance_bytes = Vec::with_capacity(quad_nodes * INSTANCE_STRIDE as usize);
        for node in &nodes[1..] {
            match node {
                SceneNode::Clear { .. } => return Err(RenderError::ClearNotFirst),
                SceneNode::Rect {
                    x,
                    y,
                    width,
                    height,
                    color_rgba,
                    ..
                } => push_instance(
                    &mut instance_bytes,
                    (*x as f32, *y as f32, *width as f32, *height as f32),
                    KIND_RECT,
                    0.0,
                    *color_rgba,
                ),
                SceneNode::RoundedRect {
                    x,
                    y,
                    width,
                    height,
                    radius,
                    color_rgba,
                    stroke_width,
                    ..
                } => {
                    if *stroke_width > 0.0 {
                        return Err(RenderError::UnsupportedNode(
                            "rounded_rect stroke".to_string(),
                        ));
                    }
                    push_instance(
                        &mut instance_bytes,
                        (*x as f32, *y as f32, *width as f32, *height as f32),
                        KIND_ROUNDED,
                        *radius as f32,
                        *color_rgba,
                    );
                }
                SceneNode::Circle {
                    cx,
                    cy,
                    radius,
                    fill_rgba,
                    stroke_width,
                    ..
                } => {
                    if *stroke_width > 0.0 {
                        return Err(RenderError::UnsupportedNode("circle stroke".to_string()));
                    }
                    let radius = *radius as f32;
                    push_instance(
                        &mut instance_bytes,
                        (
                            *cx as f32 - radius,
                            *cy as f32 - radius,
                            radius * 2.0,
                            radius * 2.0,
                        ),
                        KIND_CIRCLE,
                        radius,
                        *fill_rgba,
                    );
                }
                SceneNode::ShaderRect { .. } => {
                    return Err(RenderError::UnsupportedNode("shader_rect".to_string()));
                }
                SceneNode::Text { .. } => {
                    return Err(RenderError::UnsupportedNode("text".to_string()));
                }
                SceneNode::Image { .. } => {
                    return Err(RenderError::UnsupportedNode("image".to_string()));
                }
                SceneNode::Shadow { .. } => {
                    return Err(RenderError::UnsupportedNode("shadow".to_string()));
                }
            }
        }

        let geometry_digest = fnv1a64(&instance_bytes);
        Ok(QuadBatch {
            clear_color,
            instance_bytes,
            geometry_digest,
        })
    }

    pub fn clear_color(&self) -> [f32; 4] {
        self.clear_color
    }

    pub fn instance_bytes(&self) -> &[u8] {
        &self.instance_bytes
    }

    /// FNV-1a over the packed instances: equal digests mean identical
    /// geometry, which is what the retained-scroll contract asserts.
    pub fn geometry_digest(&self) -> u64 {
        self.geometry_digest
    }

    pub fn instance_count(&self) -> usize {
        self.instance_bytes.len() / INSTANCE_STRIDE as usize
    }
}

fn rgba_to_f32(color: luvatrix_scene::Rgba) -> [f32; 4] {
    [
        f32::from(color.0) / 255.0,
        f32::from(color.1) / 255.0,
        f32::from(color.2) / 255.0,
        f32::from(color.3) / 255.0,
    ]
}

/// One z-ordered run of same-kind draws in a presented batch: consecutive
/// nodes sharing a pipeline state (shape fill, one image texture, or one
/// shadow silhouette) merge into a single draw, and the segment order is
/// the frame's z-sorted emission order (the Metal target's z-ordered
/// same-kind-run pattern).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DrawSegment {
    /// Instanced shape fills referencing the shape instance buffer.
    Shapes { first: u32, count: u32 },
    /// Textured image quads referencing the image instance buffer; `asset`
    /// indexes the batch's resolved asset keys.
    Images {
        first: u32,
        count: u32,
        asset: usize,
    },
    /// Shadow quads referencing the shadow instance buffer; `params`
    /// indexes the batch's shadow parameter keys.
    Shadows {
        first: u32,
        count: u32,
        params: usize,
    },
}

/// The full batch for one presented frame: the clear color, the three
/// instance streams (shapes, image quads, shadow quads), their resolved
/// texture keys, the z-ordered segments, and a geometry digest that changes
/// only when geometry changes — content-offset revisions leave it
/// untouched.
///
/// This is the RUST-05 stage A contract skeleton; `build` lands with the
/// green commit.
#[derive(Debug)]
pub struct SceneBatch {
    clear_color: [f32; 4],
    shape_instance_bytes: Vec<u8>,
    image_instance_bytes: Vec<u8>,
    image_keys: Vec<crate::images::ImageAsset>,
    shadow_instance_bytes: Vec<u8>,
    shadow_params: Vec<crate::shadows::ShadowParams>,
    segments: Vec<DrawSegment>,
    geometry_digest: u64,
}

impl SceneBatch {
    /// Build the whole batch for a frame against the asset table. Image
    /// nodes resolve their ids here (fail-closed on traversal-shaped or
    /// absent ids); shadow nodes collect their silhouette params; all
    /// node kinds sort stably by z (the parser already normalized the
    /// order) and merge into same-kind segments.
    pub fn build(
        frame: &luvatrix_scene::SceneFrame,
        assets: &crate::images::AssetTable,
    ) -> Result<SceneBatch, RenderError> {
        let _ = (frame, assets);
        todo!("RUST-05: scene batch build")
    }

    pub fn clear_color(&self) -> [f32; 4] {
        self.clear_color
    }

    pub fn segments(&self) -> &[DrawSegment] {
        &self.segments
    }

    /// FNV-1a over every packed instance stream plus the segment layout:
    /// equal digests mean identical geometry, which is what the
    /// retained-scroll contract asserts.
    pub fn geometry_digest(&self) -> u64 {
        self.geometry_digest
    }
}

fn push_instance(
    bytes: &mut Vec<u8>,
    rect: (f32, f32, f32, f32),
    kind: u32,
    radius: f32,
    color: luvatrix_scene::Rgba,
) {
    bytes.extend_from_slice(&rect.0.to_le_bytes());
    bytes.extend_from_slice(&rect.1.to_le_bytes());
    bytes.extend_from_slice(&rect.2.to_le_bytes());
    bytes.extend_from_slice(&rect.3.to_le_bytes());
    bytes.extend_from_slice(&kind.to_le_bytes());
    bytes.extend_from_slice(&radius.to_le_bytes());
    bytes.extend_from_slice(&[color.0, color.1, color.2, color.3]);
    bytes.extend_from_slice(&[0u8; 4]);
}
