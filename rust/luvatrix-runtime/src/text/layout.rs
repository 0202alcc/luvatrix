//! The #411 placement model: the text-pipeline mirror of
//! `scene_rasterizer._text_mask_for_node`.
//!
//! Contract (stage A goldens, all values at scale 1.0):
//! - wrapping: greedy word wrap measured through the chain
//!   (`_wrap_text_lines`), explicit newlines kept;
//! - letter spacing: per-glyph pen advance with no trailing space
//!   (`_measure_line_with_spacing` / `_draw_line_with_spacing`);
//! - half-leading: `baseline0 = area_top + (line_height - font_h) / 2
//!   + ascent_em * font_size` where `font_h = line_height_em * font_size`
//!   and the line area is aligned inside the declared box
//!   (vertical CENTER/BOTTOM, horizontal LEFT/CENTER/RIGHT);
//! - a box on either axis switches the model from ink-anchored
//!   (no box: the ink's top-left lands at the node position) to
//!   line-area placement;
//! - glyph pens are binned to whole pixels (PIL rounds the run origin and
//!   per-glyph advances to the nearest px), so placement parity holds.

use super::font::{FontChainSpec, FontLibrary, FontSpec, TextError};
use luvatrix_scene::{AlignHorizontal, AlignVertical, SceneNode};

/// One font-split run of a laid-out line, mirroring
/// `font_fallback.split_runs` (default-ignorables dropped).
#[derive(Debug, Clone)]
pub struct TextRun {
    pub source: String,
    pub text: String,
}

/// One glyph placed on screen: `x`/`y` are the ink origin in logical px,
/// `width`/`height` the rasterized bitmap size in raster px.
#[derive(Debug, Clone)]
pub struct LaidGlyph {
    pub x: f64,
    pub y: f64,
    pub width: u32,
    pub height: u32,
    pub source: String,
    pub glyph_id: u16,
    pub size_px: f64,
    pub weight: i64,
}

/// One laid-out line: the wrapped text, its measured width, and the
/// maximum PIL-style ascent across its runs.
#[derive(Debug, Clone)]
pub struct LineLayout {
    pub text: String,
    pub width: f64,
    pub ascent: f64,
}

/// A fully laid-out text node.
#[derive(Debug, Clone)]
pub struct TextLayout {
    lines: Vec<LineLayout>,
    line_height: f64,
    total_ascent: f64,
    total_descent: f64,
    has_box: bool,
    origin_x: f64,
    area_top: f64,
    baseline0: f64,
    runs: Vec<Vec<TextRun>>,
    ink_box: Option<(f64, f64, f64, f64)>,
    glyphs: Vec<LaidGlyph>,
}

impl TextLayout {
    /// The wrapped lines in order.
    pub fn lines(&self) -> &[LineLayout] {
        &self.lines
    }

    /// The node's line height in px (declared, or 1.2x font size).
    pub fn line_height(&self) -> f64 {
        self.line_height
    }

    /// Max PIL-style ascent across the whole text (mirrors
    /// `_measure_chain_metrics` over the full node text).
    pub fn total_ascent(&self) -> f64 {
        self.total_ascent
    }

    /// Max PIL-style descent across the whole text.
    pub fn total_descent(&self) -> f64 {
        self.total_descent
    }

    /// Whether the node declared a box on either axis.
    pub fn has_box(&self) -> bool {
        self.has_box
    }

    /// Horizontal line-area origin: the aligned left edge (box model).
    pub fn origin_x(&self) -> f64 {
        self.origin_x
    }

    /// Vertical line-area top: the aligned top edge (box model).
    pub fn area_top(&self) -> f64 {
        self.area_top
    }

    /// First-line baseline via half-leading over the font's own line
    /// height (the #411 formula).
    pub fn baseline0(&self) -> f64 {
        self.baseline0
    }

    /// Font-split runs per line (the fallback-chain probe surface).
    pub fn runs(&self) -> &[Vec<TextRun>] {
        &self.runs
    }

    /// Screen-space ink rect (x0, y0, x1, y1) in logical px, `None` when
    /// nothing renders (empty/whitespace-only text).
    pub fn ink_box(&self) -> Option<(f64, f64, f64, f64)> {
        self.ink_box
    }

    /// The placed glyphs in draw order.
    pub fn glyphs(&self) -> &[LaidGlyph] {
        &self.glyphs
    }
}

/// Lay out one scene node at the given (sx, sy) scale. Returns `Ok(None)`
/// for non-text nodes. The glyph bitmaps are rasterized at the scaled size
/// while positions stay in logical px.
pub fn layout_scene_node(
    node: &SceneNode,
    scale: (f64, f64),
    library: &mut FontLibrary,
) -> Result<Option<TextLayout>, TextError> {
    todo!("green")
}
