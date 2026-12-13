use crate::error::RenderError;
use crate::fnv1a64;
use crate::images::TexturedQuad;
use crate::images::{pack_image_instance, AssetTable, TextureKey};
use crate::shadows::{pack_shadow_instance, place_shadow, ShadowParams};
use crate::transform::Rotation;
use luvatrix_scene::{Rgba, SceneFrame, SceneNode};

/// Bounded quad capacity per present (stage F): a frame over this limit is
/// rejected with `TooManyQuads`, never an unbounded upload.
pub const MAX_INSTANCES: usize = 65_536;

/// Byte stride of one shape quad instance in the vertex buffer: rect
/// (16) + kind (4) + radius (4) + fill color (4) + stroke color (4) +
/// stroke width (4) + stroke alignment code (4).
pub const INSTANCE_STRIDE: u32 = 40;

/// Shape kinds encoded into the instance stream; the fragment stage switches
/// on these (rect is the rounded-rect SDF with radius 0).
pub const KIND_RECT: u32 = 0;
pub const KIND_ROUNDED: u32 = 1;
pub const KIND_CIRCLE: u32 = 2;

/// Stroke alignment codes on the instance stream, matching the scene
/// schema's `StrokeAlign` discriminants (Figma's strokeAlign).
pub const STROKE_ALIGN_INSIDE: u32 = 0;
pub const STROKE_ALIGN_CENTER: u32 = 1;
pub const STROKE_ALIGN_OUTSIDE: u32 = 2;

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
    /// indexes the batch's resolved texture keys.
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
#[derive(Debug)]
pub struct SceneBatch {
    clear_color: [f32; 4],
    shape_instance_bytes: Vec<u8>,
    image_instance_bytes: Vec<u8>,
    image_keys: Vec<TextureKey>,
    shadow_instance_bytes: Vec<u8>,
    shadow_params: Vec<ShadowParams>,
    segments: Vec<DrawSegment>,
    geometry_digest: u64,
}

impl SceneBatch {
    /// Build the whole batch for a frame against the asset table. Image
    /// nodes resolve their ids here (fail-closed on traversal-shaped or
    /// absent ids); shadow nodes collect their silhouette params; nodes
    /// merge into same-kind segments in the parser's stable z order.
    ///
    /// Scope rules: `Clear` must be the first node; `Rect`, `RoundedRect`,
    /// and `Circle` fills are supported with their Figma strokes (weight,
    /// color, alignment INSIDE/CENTER/OUTSIDE — the stroke band rides the
    /// same instance); `Image` and `Shadow` are this
    /// row's node kinds; `Text` (RUST-04) and `ShaderRect` error honestly.
    /// A spread that consumes a shadow's box paints nothing (CSS vanish
    /// semantics) and caches nothing.
    pub fn build(frame: &SceneFrame, assets: &AssetTable) -> Result<SceneBatch, RenderError> {
        let nodes = frame.nodes.as_slice();
        let clear_rgba = match nodes.first() {
            Some(SceneNode::Clear { color_rgba }) => *color_rgba,
            _ => return Err(RenderError::ClearNotFirst),
        };

        // Fail fast on the capacity bound before allocating instance bytes.
        let quad_nodes = nodes.len() - 1;
        if quad_nodes > MAX_INSTANCES {
            return Err(RenderError::TooManyQuads {
                count: quad_nodes,
                max: MAX_INSTANCES,
            });
        }

        let mut batch = SceneBatch {
            clear_color: rgba_to_f32(clear_rgba),
            shape_instance_bytes: Vec::with_capacity(quad_nodes * INSTANCE_STRIDE as usize),
            image_instance_bytes: Vec::new(),
            image_keys: Vec::new(),
            shadow_instance_bytes: Vec::new(),
            shadow_params: Vec::new(),
            segments: Vec::new(),
            geometry_digest: 0,
        };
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
                } => {
                    let first = batch.shape_instance_bytes.len() / INSTANCE_STRIDE as usize;
                    push_shape_instance(
                        &mut batch.shape_instance_bytes,
                        (*x as f32, *y as f32, *width as f32, *height as f32),
                        KIND_RECT,
                        0.0,
                        *color_rgba,
                        (Rgba::TRANSPARENT, 0.0, STROKE_ALIGN_INSIDE),
                    );
                    batch.push_shape_segment(first as u32);
                }
                SceneNode::RoundedRect {
                    x,
                    y,
                    width,
                    height,
                    radius,
                    color_rgba,
                    stroke_width,
                    stroke_rgba,
                    stroke_align,
                    ..
                } => {
                    let first = batch.shape_instance_bytes.len() / INSTANCE_STRIDE as usize;
                    push_shape_instance(
                        &mut batch.shape_instance_bytes,
                        (*x as f32, *y as f32, *width as f32, *height as f32),
                        KIND_ROUNDED,
                        *radius as f32,
                        *color_rgba,
                        (
                            *stroke_rgba,
                            *stroke_width as f32,
                            stroke_align_code(stroke_align),
                        ),
                    );
                    batch.push_shape_segment(first as u32);
                }
                SceneNode::Circle {
                    cx,
                    cy,
                    radius,
                    fill_rgba,
                    stroke_width,
                    stroke_rgba,
                    stroke_align,
                    ..
                } => {
                    let radius = *radius as f32;
                    let first = batch.shape_instance_bytes.len() / INSTANCE_STRIDE as usize;
                    push_shape_instance(
                        &mut batch.shape_instance_bytes,
                        (
                            *cx as f32 - radius,
                            *cy as f32 - radius,
                            radius * 2.0,
                            radius * 2.0,
                        ),
                        KIND_CIRCLE,
                        radius,
                        *fill_rgba,
                        (
                            *stroke_rgba,
                            *stroke_width as f32,
                            stroke_align_code(stroke_align),
                        ),
                    );
                    batch.push_shape_segment(first as u32);
                }
                SceneNode::Image {
                    image_id,
                    x,
                    y,
                    width,
                    height,
                    ..
                } => {
                    let asset = assets.asset(image_id)?;
                    let key = TextureKey::of(asset);
                    let asset_index = batch.push_image_key(key);
                    let first = batch.image_instance_bytes.len()
                        / crate::images::IMAGE_INSTANCE_STRIDE as usize;
                    let corners = Rotation::new(0.0).dest_quad_corners(*x, *y, *width, *height);
                    pack_image_instance(&mut batch.image_instance_bytes, corners, 1.0);
                    batch.push_image_segment(first as u32, asset_index);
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
                    ..
                } => {
                    let placement = place_shadow(
                        *x,
                        *y,
                        *offset_x,
                        *offset_y,
                        ShadowParams::new(*width, *height, *radius, *blur_radius, *spread),
                    )?;
                    let Some(placement) = placement else { continue };
                    let params_index = batch.push_shadow_params(placement.params);
                    let first = batch.shadow_instance_bytes.len()
                        / crate::shadows::SHADOW_INSTANCE_STRIDE as usize;
                    pack_shadow_instance(
                        &mut batch.shadow_instance_bytes,
                        (
                            placement.dest_x,
                            placement.dest_y,
                            f64::from(placement.tex_width),
                            f64::from(placement.tex_height),
                        ),
                        [color_rgba.0, color_rgba.1, color_rgba.2, color_rgba.3],
                    );
                    batch.push_shadow_segment(first as u32, params_index);
                }
                SceneNode::ShaderRect { .. } => {
                    return Err(RenderError::UnsupportedNode("shader_rect".to_string()));
                }
                SceneNode::Text { .. } => {
                    return Err(RenderError::UnsupportedNode("text".to_string()));
                }
            }
        }

        batch.geometry_digest = batch.compute_digest();
        Ok(batch)
    }

    /// Build a batch of textured quads directly (the `present_textured_quads`
    /// entry): one image segment run per contiguous same-asset group, the
    /// same pipeline and cache the scene image path uses.
    pub fn build_from_quads(
        clear_rgba: Rgba,
        quads: &[TexturedQuad],
        assets: &AssetTable,
    ) -> Result<SceneBatch, RenderError> {
        if quads.len() > MAX_INSTANCES {
            return Err(RenderError::TooManyQuads {
                count: quads.len(),
                max: MAX_INSTANCES,
            });
        }
        let mut batch = SceneBatch {
            clear_color: rgba_to_f32(clear_rgba),
            shape_instance_bytes: Vec::new(),
            image_instance_bytes: Vec::with_capacity(quads.len() * 48),
            image_keys: Vec::new(),
            shadow_instance_bytes: Vec::new(),
            shadow_params: Vec::new(),
            segments: Vec::new(),
            geometry_digest: 0,
        };
        for quad in quads {
            let asset = assets.asset(&quad.asset_id)?;
            let key = TextureKey::of(asset);
            let asset_index = batch.push_image_key(key);
            let first =
                batch.image_instance_bytes.len() / crate::images::IMAGE_INSTANCE_STRIDE as usize;
            let corners = Rotation::new(quad.rotation_deg).dest_quad_corners(
                quad.x,
                quad.y,
                quad.width,
                quad.height,
            );
            pack_image_instance(&mut batch.image_instance_bytes, corners, quad.opacity);
            batch.push_image_segment(first as u32, asset_index);
        }
        batch.geometry_digest = batch.compute_digest();
        Ok(batch)
    }

    fn push_shape_segment(&mut self, first: u32) {
        match self.segments.last_mut() {
            Some(DrawSegment::Shapes { count, .. }) => *count += 1,
            _ => self.segments.push(DrawSegment::Shapes { first, count: 1 }),
        }
    }

    fn push_image_key(&mut self, key: TextureKey) -> usize {
        match self.image_keys.iter().position(|k| *k == key) {
            Some(index) => index,
            None => {
                self.image_keys.push(key);
                self.image_keys.len() - 1
            }
        }
    }

    fn push_image_segment(&mut self, first: u32, asset: usize) {
        match self.segments.last_mut() {
            Some(DrawSegment::Images {
                asset: prev, count, ..
            }) if *prev == asset => {
                *count += 1;
            }
            _ => self.segments.push(DrawSegment::Images {
                first,
                count: 1,
                asset,
            }),
        }
    }

    fn push_shadow_params(&mut self, params: ShadowParams) -> usize {
        match self.shadow_params.iter().position(|p| *p == params) {
            Some(index) => index,
            None => {
                self.shadow_params.push(params);
                self.shadow_params.len() - 1
            }
        }
    }

    fn push_shadow_segment(&mut self, first: u32, params: usize) {
        match self.segments.last_mut() {
            Some(DrawSegment::Shadows {
                params: prev,
                count,
                ..
            }) if *prev == params => {
                *count += 1;
            }
            _ => self.segments.push(DrawSegment::Shadows {
                first,
                count: 1,
                params,
            }),
        }
    }

    /// FNV-1a over every packed instance stream, the resolved texture keys,
    /// the silhouette params, and the segment layout: equal digests mean
    /// identical geometry, which is what the retained-scroll contract
    /// asserts. Content offset never participates.
    fn compute_digest(&self) -> u64 {
        let mut digest_input = Vec::new();
        digest_input.extend_from_slice(&self.shape_instance_bytes);
        digest_input.extend_from_slice(&self.image_instance_bytes);
        for key in &self.image_keys {
            digest_input.extend_from_slice(&key.hash.to_le_bytes());
            digest_input.extend_from_slice(&key.width.to_le_bytes());
            digest_input.extend_from_slice(&key.height.to_le_bytes());
        }
        digest_input.extend_from_slice(&self.shadow_instance_bytes);
        for params in &self.shadow_params {
            digest_input.extend_from_slice(&params.width.to_bits().to_le_bytes());
            digest_input.extend_from_slice(&params.height.to_bits().to_le_bytes());
            digest_input.extend_from_slice(&params.radius.to_bits().to_le_bytes());
            digest_input.extend_from_slice(&params.blur_radius.to_bits().to_le_bytes());
            digest_input.extend_from_slice(&params.spread.to_bits().to_le_bytes());
        }
        for segment in &self.segments {
            let (kind, first, count, extra) = match segment {
                DrawSegment::Shapes { first, count } => (0u8, *first, *count, 0u32),
                DrawSegment::Images {
                    first,
                    count,
                    asset,
                } => (1u8, *first, *count, *asset as u32),
                DrawSegment::Shadows {
                    first,
                    count,
                    params,
                } => (2u8, *first, *count, *params as u32),
            };
            digest_input.extend_from_slice(&kind.to_le_bytes());
            digest_input.extend_from_slice(&first.to_le_bytes());
            digest_input.extend_from_slice(&count.to_le_bytes());
            digest_input.extend_from_slice(&extra.to_le_bytes());
        }
        fnv1a64(&digest_input)
    }

    pub fn clear_color(&self) -> [f32; 4] {
        self.clear_color
    }

    pub fn segments(&self) -> &[DrawSegment] {
        &self.segments
    }

    pub fn shape_instance_bytes(&self) -> &[u8] {
        &self.shape_instance_bytes
    }

    pub fn image_instance_bytes(&self) -> &[u8] {
        &self.image_instance_bytes
    }

    pub(crate) fn image_keys(&self) -> &[TextureKey] {
        &self.image_keys
    }

    pub fn shadow_instance_bytes(&self) -> &[u8] {
        &self.shadow_instance_bytes
    }

    pub fn shadow_params(&self) -> &[ShadowParams] {
        &self.shadow_params
    }

    pub fn geometry_digest(&self) -> u64 {
        self.geometry_digest
    }
}

fn rgba_to_f32(color: Rgba) -> [f32; 4] {
    [
        f32::from(color.0) / 255.0,
        f32::from(color.1) / 255.0,
        f32::from(color.2) / 255.0,
        f32::from(color.3) / 255.0,
    ]
}

/// Pack one shape quad instance: rect + kind + radius + fill color + the
/// stroke band (color, width, alignment code). Unstroked shapes pack a
/// zero width + transparent stroke, which the fragment stage gates to a
/// zero stroke contribution — the fill-only output stays byte-identical
/// to the pre-stroke layout's rendering (the RUST-03 shape goldens hold).
fn push_shape_instance(
    bytes: &mut Vec<u8>,
    rect: (f32, f32, f32, f32),
    kind: u32,
    radius: f32,
    color: Rgba,
    stroke: (Rgba, f32, u32),
) {
    bytes.extend_from_slice(&rect.0.to_le_bytes());
    bytes.extend_from_slice(&rect.1.to_le_bytes());
    bytes.extend_from_slice(&rect.2.to_le_bytes());
    bytes.extend_from_slice(&rect.3.to_le_bytes());
    bytes.extend_from_slice(&kind.to_le_bytes());
    bytes.extend_from_slice(&radius.to_le_bytes());
    bytes.extend_from_slice(&[color.0, color.1, color.2, color.3]);
    let (stroke_rgba, stroke_width, stroke_align) = stroke;
    bytes.extend_from_slice(&[stroke_rgba.0, stroke_rgba.1, stroke_rgba.2, stroke_rgba.3]);
    bytes.extend_from_slice(&stroke_width.to_le_bytes());
    bytes.extend_from_slice(&stroke_align.to_le_bytes());
}

/// The instance-stream code for a schema stroke alignment.
fn stroke_align_code(align: &luvatrix_scene::StrokeAlign) -> u32 {
    match align {
        luvatrix_scene::StrokeAlign::Inside => STROKE_ALIGN_INSIDE,
        luvatrix_scene::StrokeAlign::Center => STROKE_ALIGN_CENTER,
        luvatrix_scene::StrokeAlign::Outside => STROKE_ALIGN_OUTSIDE,
    }
}
