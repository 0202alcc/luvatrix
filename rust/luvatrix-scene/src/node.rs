use crate::color::Rgba;
use crate::error::{validation_error, SceneError};
use serde::{Deserialize, Serialize};

/// The 2D scene node vocabulary — the verified `scene_graph.py` node set,
/// serialized with a `type` tag matching the Android JSON names.
///
/// 3D nodes, `SvgNode`, and `CpuLayerNode` stay out of scene v0 by design
/// (plan §3): they remain on the existing renderers until the Rust runtime
/// grows a 3D tier.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum SceneNode {
    Clear {
        #[serde(default = "Rgba::black_default")]
        color_rgba: Rgba,
    },
    ShaderRect {
        x: f64,
        y: f64,
        width: f64,
        height: f64,
        #[serde(default = "ShaderKind::solid_default")]
        shader: ShaderKind,
        #[serde(default = "Rgba::black_default")]
        color_rgba: Rgba,
        #[serde(default)]
        uniforms: Vec<f64>,
        #[serde(default)]
        z_index: i64,
    },
    Rect {
        x: f64,
        y: f64,
        width: f64,
        height: f64,
        color_rgba: Rgba,
        #[serde(default)]
        z_index: i64,
    },
    RoundedRect {
        x: f64,
        y: f64,
        width: f64,
        height: f64,
        radius: f64,
        color_rgba: Rgba,
        #[serde(default)]
        z_index: i64,
        #[serde(default = "Rgba::transparent_default")]
        stroke_rgba: Rgba,
        #[serde(default)]
        stroke_width: f64,
        #[serde(default = "StrokeAlign::inside_default")]
        stroke_align: StrokeAlign,
    },
    Circle {
        cx: f64,
        cy: f64,
        radius: f64,
        fill_rgba: Rgba,
        #[serde(default = "Rgba::transparent_default")]
        stroke_rgba: Rgba,
        #[serde(default)]
        stroke_width: f64,
        #[serde(default = "StrokeAlign::inside_default")]
        stroke_align: StrokeAlign,
        #[serde(default)]
        z_index: i64,
    },
    Text {
        text: String,
        x: f64,
        y: f64,
        #[serde(default = "default_font_family")]
        font_family: String,
        #[serde(default = "default_font_size_px")]
        font_size_px: f64,
        #[serde(default = "Rgba::white_default")]
        color_rgba: Rgba,
        #[serde(default)]
        z_index: i64,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        max_width_px: Option<f64>,
        #[serde(default)]
        rotation_deg: f64,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        cache_key: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        line_height_px: Option<f64>,
        #[serde(default)]
        letter_spacing_px: f64,
        #[serde(default = "default_font_weight")]
        font_weight: i64,
        #[serde(default = "AlignHorizontal::left_default")]
        align_horizontal: AlignHorizontal,
        #[serde(default = "AlignVertical::top_default")]
        align_vertical: AlignVertical,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        box_width_px: Option<f64>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        box_height_px: Option<f64>,
    },
    Image {
        image_id: String,
        x: f64,
        y: f64,
        width: f64,
        height: f64,
        #[serde(default)]
        z_index: i64,
    },
    Shadow {
        x: f64,
        y: f64,
        width: f64,
        height: f64,
        radius: f64,
        color_rgba: Rgba,
        #[serde(default)]
        offset_x: f64,
        #[serde(default)]
        offset_y: f64,
        #[serde(default)]
        blur_radius: f64,
        #[serde(default)]
        spread: f64,
        #[serde(default)]
        z_index: i64,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ShaderKind {
    #[serde(rename = "solid")]
    Solid,
    #[serde(rename = "full_suite_background")]
    FullSuiteBackground,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum AlignHorizontal {
    #[serde(rename = "LEFT")]
    Left,
    #[serde(rename = "CENTER")]
    Center,
    #[serde(rename = "RIGHT")]
    Right,
    #[serde(rename = "JUSTIFIED")]
    Justified,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum AlignVertical {
    #[serde(rename = "TOP")]
    Top,
    #[serde(rename = "CENTER")]
    Center,
    #[serde(rename = "BOTTOM")]
    Bottom,
}

/// Figma's stroke alignment vocabulary: which side of the shape boundary
/// the stroke band hugs. `Inside` is Figma's default when a node carries
/// no `strokeAlign`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum StrokeAlign {
    #[serde(rename = "INSIDE")]
    Inside,
    #[serde(rename = "CENTER")]
    Center,
    #[serde(rename = "OUTSIDE")]
    Outside,
}

impl StrokeAlign {
    pub(crate) fn inside_default() -> StrokeAlign {
        StrokeAlign::Inside
    }
}

impl ShaderKind {
    fn solid_default() -> ShaderKind {
        ShaderKind::Solid
    }
}

impl AlignHorizontal {
    fn left_default() -> AlignHorizontal {
        AlignHorizontal::Left
    }
}

impl AlignVertical {
    fn top_default() -> AlignVertical {
        AlignVertical::Top
    }
}

impl Rgba {
    pub(crate) fn black_default() -> Rgba {
        Rgba::BLACK
    }

    pub(crate) fn white_default() -> Rgba {
        Rgba::WHITE
    }

    pub(crate) fn transparent_default() -> Rgba {
        Rgba::TRANSPARENT
    }
}

fn default_font_family() -> String {
    "Comic Mono".to_string()
}

fn default_font_size_px() -> f64 {
    14.0
}

fn default_font_weight() -> i64 {
    400
}

impl SceneNode {
    /// Mirror of `getattr(node, "z_index", 0)`: `Clear` has no z_index and
    /// sorts as 0, matching the Python `SceneFrame` post-init sort.
    pub fn z_index(&self) -> i64 {
        match self {
            SceneNode::Clear { .. } => 0,
            SceneNode::ShaderRect { z_index, .. }
            | SceneNode::Rect { z_index, .. }
            | SceneNode::RoundedRect { z_index, .. }
            | SceneNode::Circle { z_index, .. }
            | SceneNode::Text { z_index, .. }
            | SceneNode::Image { z_index, .. }
            | SceneNode::Shadow { z_index, .. } => *z_index,
        }
    }

    /// Validate in the Python `__post_init__` field order so error parity
    /// holds; the mirrored messages are asserted by the stage A tests.
    pub(crate) fn validate(&self) -> Result<(), SceneError> {
        match self {
            SceneNode::Clear { .. } => Ok(()),
            SceneNode::ShaderRect {
                x,
                y,
                width,
                height,
                uniforms,
                ..
            } => {
                validate_rect(*x, *y, *width, *height)?;
                for value in uniforms {
                    finite(*value, "uniform")?;
                }
                Ok(())
            }
            SceneNode::Rect {
                x,
                y,
                width,
                height,
                ..
            } => validate_rect(*x, *y, *width, *height),
            SceneNode::RoundedRect {
                x,
                y,
                width,
                height,
                radius,
                stroke_width,
                ..
            } => {
                validate_rect(*x, *y, *width, *height)?;
                check_non_negative(*radius, "radius")?;
                check_non_negative(*stroke_width, "stroke_width")
            }
            SceneNode::Circle {
                cx,
                cy,
                radius,
                stroke_width,
                ..
            } => {
                finite(*cx, "cx")?;
                finite(*cy, "cy")?;
                check_non_negative(*radius, "radius")?;
                check_non_negative(*stroke_width, "stroke_width")
            }
            SceneNode::Text {
                font_size_px,
                max_width_px,
                rotation_deg,
                line_height_px,
                letter_spacing_px,
                font_weight,
                box_width_px,
                box_height_px,
                ..
            } => {
                if *font_size_px <= 0.0 {
                    return Err(validation_error("font_size_px must be > 0"));
                }
                if let Some(max_width_px) = max_width_px {
                    if *max_width_px <= 0.0 {
                        return Err(validation_error("max_width_px must be > 0 when provided"));
                    }
                }
                if let Some(line_height_px) = line_height_px {
                    if *line_height_px <= 0.0 {
                        return Err(validation_error("line_height_px must be > 0 when provided"));
                    }
                }
                if *font_weight <= 0 {
                    return Err(validation_error("font_weight must be > 0"));
                }
                if let Some(box_width_px) = box_width_px {
                    if *box_width_px <= 0.0 {
                        return Err(validation_error("box_width_px must be > 0 when provided"));
                    }
                }
                if let Some(box_height_px) = box_height_px {
                    if *box_height_px <= 0.0 {
                        return Err(validation_error("box_height_px must be > 0 when provided"));
                    }
                }
                finite(*rotation_deg, "rotation_deg")?;
                finite(*letter_spacing_px, "letter_spacing_px").map(|_| ())
            }
            SceneNode::Image {
                image_id,
                x,
                y,
                width,
                height,
                ..
            } => {
                if image_id.is_empty() {
                    return Err(validation_error("image_id must be non-empty"));
                }
                validate_rect(*x, *y, *width, *height)
            }
            SceneNode::Shadow {
                x,
                y,
                width,
                height,
                radius,
                offset_x,
                offset_y,
                blur_radius,
                spread,
                ..
            } => {
                validate_rect(*x, *y, *width, *height)?;
                check_non_negative(*radius, "radius")?;
                check_non_negative(*blur_radius, "blur_radius")?;
                finite(*offset_x, "offset_x")?;
                finite(*offset_y, "offset_y")?;
                finite(*spread, "spread").map(|_| ())
            }
        }
    }
}

/// Mirror of the Python `_validate_rect` helper.
pub(crate) fn validate_rect(x: f64, y: f64, width: f64, height: f64) -> Result<(), SceneError> {
    finite(x, "x")?;
    finite(y, "y")?;
    let width = finite(width, "width")?;
    let height = finite(height, "height")?;
    if width <= 0.0 || height <= 0.0 {
        return Err(validation_error("width and height must be > 0"));
    }
    Ok(())
}

/// Mirror of the Python `_finite` helper.
pub(crate) fn finite(value: f64, label: &str) -> Result<f64, SceneError> {
    if value.is_finite() {
        Ok(value)
    } else {
        Err(validation_error(format!("{label} must be finite")))
    }
}

fn check_non_negative(value: f64, label: &str) -> Result<(), SceneError> {
    let value = finite(value, label)?;
    if value < 0.0 {
        return Err(validation_error(format!("{label} must be >= 0")));
    }
    Ok(())
}
