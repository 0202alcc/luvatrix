//! The #411 placement model: the text-pipeline mirror of
//! `scene_rasterizer._text_mask_for_node`.
//!
//! Contract (stage A goldens, all values at scale 1.0):
//! - wrapping: greedy word wrap measured through the chain
//!   (`_wrap_text_lines`), explicit newlines kept as hard lines;
//! - letter spacing: per-glyph pen advance with no trailing space
//!   (`_measure_line_with_spacing` / `_draw_line_with_spacing`);
//! - half-leading: `baseline0 = area_top + (line_height - font_h) / 2 + ascent_em * font_size`
//!   where `font_h = line_height_em * font_size` and the line area is aligned inside the declared
//!   box (vertical CENTER/BOTTOM, horizontal LEFT/CENTER/RIGHT);
//! - a box on either axis switches the model from ink-anchored
//!   (no box: the ink's top-left lands at the node position) to
//!   line-area placement;
//! - glyph pens are binned to whole pixels (PIL rounds the run origin and
//!   per-glyph advances to the nearest px), so placement parity holds.
//!
//! Coordinates: placement runs in display pixels exactly like the CPU
//! reference, then reports logical pixels (positions and ink box divided
//! by the scale) while each `LaidGlyph` keeps its raster-sized bitmap for
//! the atlas (`size_px` records the effective raster size).
//!
//! Deviation from the reference, deliberate: embedded newlines render no
//! glyph in the no-wrap path (PIL draws nothing for them), and they are
//! dropped pre-shaping because cosmic-text shapes one paragraph at a time.

use super::font::{FontChainSpec, FontLibrary, FontSpec, GlyphImage, TextError};
use luvatrix_scene::{AlignHorizontal, AlignVertical, SceneNode};

/// One font-split run of a laid-out line, mirroring
/// `font_fallback.split_runs` (default-ignorables dropped).
#[derive(Debug, Clone)]
pub struct TextRun {
    pub source: String,
    pub text: String,
}

/// One glyph placed on screen: `x`/`y` are the ink origin in logical px,
/// `width`/`height` the ink size in logical px; `image` carries the
/// raster-sized mask for the atlas.
#[derive(Debug, Clone)]
pub struct LaidGlyph {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    pub image: GlyphImage,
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

/// A fully laid-out text node. Formula components (`origin_x`, `area_top`,
/// `baseline0`) and the ink box are reported in logical pixels.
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
/// for non-text nodes.
pub fn layout_scene_node(
    node: &SceneNode,
    scale: (f64, f64),
    library: &mut FontLibrary,
) -> Result<Option<TextLayout>, TextError> {
    let SceneNode::Text {
        text,
        x,
        y,
        font_family,
        font_size_px,
        max_width_px,
        line_height_px,
        letter_spacing_px,
        font_weight,
        align_horizontal,
        align_vertical,
        box_width_px,
        box_height_px,
        ..
    } = node
    else {
        return Ok(None);
    };

    let (sx, sy) = scale;
    let sx = if sx > 0.0 { sx } else { 1.0 };
    let sy = if sy > 0.0 { sy } else { 1.0 };

    // Effective display-pixel parameters (the CPU reference's scale pass).
    let font_size = (*font_size_px * sy).max(1.0);
    let declared_line_height = line_height_px.unwrap_or(0.0) * sy;
    let line_height = if declared_line_height > 0.0 {
        declared_line_height
    } else {
        font_size * 1.2
    };
    let spacing = *letter_spacing_px * sy;
    let max_width = max_width_px.map(|w| w * sx).unwrap_or(0.0);

    let chain = library.chain(font_family, *font_weight)?;
    let primary = chain.fonts[0].clone();

    // Greedy word wrap through the chain (mirrors _wrap_text_lines; the
    // wrap measurement ignores letter spacing, exactly like the reference).
    let lines: Vec<String> = if max_width > 0.0 {
        wrap_text(&chain, library, text, max_width, font_size, spacing)?
    } else {
        vec![text.clone()]
    };

    // Font-split runs per line (mirrors split_runs: default-ignorables and
    // bare newlines dropped, whitespace stays on the primary, consecutive
    // same-source chars merge).
    let mut per_line_runs: Vec<Vec<(FontSpec, String)>> = Vec::with_capacity(lines.len());
    for line in &lines {
        per_line_runs.push(split_runs(&chain, line));
    }

    // Whole-text metrics (mirrors _measure_chain_metrics over node.text).
    let mut total_ascent = 1.0;
    let mut total_descent = 0.0;
    let mut have_runs = false;
    for runs in &per_line_runs {
        for (font, run_text) in runs {
            if run_text.is_empty() {
                continue;
            }
            let (ascent, descent) = font.pil_ascent_descent(font_size);
            if !have_runs {
                total_ascent = ascent;
                total_descent = descent;
                have_runs = true;
            } else {
                total_ascent = total_ascent.max(ascent);
                total_descent = total_descent.max(descent);
            }
        }
    }

    // Shape every run, measure widths, rasterize and place into the
    // reference's uncropped image space.
    let mut line_layouts: Vec<LineLayout> = Vec::with_capacity(lines.len());
    let mut line_runs: Vec<Vec<TextRun>> = Vec::with_capacity(lines.len());
    struct PlacedGlyph {
        image_x: i64,
        image_y: i64,
        source: String,
        glyph_id: u16,
        image: GlyphImage,
    }
    let mut placed: Vec<Vec<PlacedGlyph>> = Vec::with_capacity(lines.len());
    let mut ink: Option<(i64, i64, i64, i64)> = None;

    for (line_index, runs) in per_line_runs.iter().enumerate() {
        // Per-line ascent (draw_runs aligns runs on the line's max ascent).
        let line_ascent = runs
            .iter()
            .map(|(font, _)| font.pil_ascent_descent(font_size).0)
            .fold(0.0f64, |acc, a| acc.max(a));

        let mut line_placed: Vec<PlacedGlyph> = Vec::new();
        // Per-placed metadata for the clamp-box truncation: the run index,
        // the glyph's start byte into that run's text, the pen advance the
        // glyph consumed (advance + letter spacing, the pen increments),
        // and the placed-list length after this glyph — the correspondence
        // map: line_meta indexes EVERY shaped glyph (spaces and zero-ink
        // glyphs included) while line_placed holds only inked glyphs, so
        // the truncation must map its meta cut index through this count.
        let mut line_meta: Vec<(usize, usize, f64, usize)> = Vec::new();
        let mut line_width = 0.0;
        let mut glyph_count = 0usize;
        let mut pen = 0.0f64;
        for (run_index, (font, run_text)) in runs.iter().enumerate() {
            let (font_ascent, _) = font.pil_ascent_descent(font_size);
            // PIL renders a run at its rounded origin; the effective
            // baseline is the run origin plus the font's ascent.
            let run_y = line_index as f64 * line_height + (line_ascent - font_ascent);
            let baseline_int = (run_y + 0.5).floor() as i64 + font_ascent as i64;
            for glyph in library.shape_run(font, run_text)? {
                glyph_count += 1;
                line_width += glyph.x_advance * font_size;
                let pen_int = (pen + glyph.x_offset * font_size + 0.5).floor() as i64;
                let y_off = (glyph.y_offset * font_size + 0.5).floor() as i64;
                let consumed = glyph.x_advance * font_size + spacing;
                pen += consumed;
                // Every shaped glyph carries truncation metadata (spaces
                // and .notdef included — their advances are part of the
                // pen even though they paint no ink).
                line_meta.push((run_index, glyph.start_byte, consumed, line_placed.len()));

                let image = match library.rasterize_glyph(font, glyph.glyph_id, font_size)? {
                    Some(image) if image.width > 0 && image.height > 0 => image,
                    // Spaces and other zero-ink glyphs draw nothing.
                    _ => continue,
                };
                let image_x = pen_int + i64::from(image.left);
                // swash's placement.top is positive-up: the image top edge
                // sits `top` px above the baseline.
                let image_y = baseline_int - i64::from(image.top) + y_off;
                let x1 = image_x + i64::from(image.width);
                let y1 = image_y + i64::from(image.height);
                ink = Some(match ink {
                    None => (image_x, image_y, x1, y1),
                    Some((ix0, iy0, ix1, iy1)) => {
                        (ix0.min(image_x), iy0.min(image_y), ix1.max(x1), iy1.max(y1))
                    }
                });
                line_placed.push(PlacedGlyph {
                    image_x,
                    image_y,
                    source: font.source().to_string(),
                    glyph_id: glyph.glyph_id,
                    image,
                });
            }
        }
        // Trailing letter spacing is never counted (the reference draws
        // spacing after every char but measures without the last).
        if glyph_count > 0 {
            line_width += spacing * (glyph_count as f64 - 1.0).max(0.0);
        }

        // The clamp-box truncation (Alec's Dec 12 defect: long session
        // titles run into the timestamps): a line exceeding its declared
        // box ends with an ellipsis inside the box — the Figma design's
        // own textAutoResize truncation. Lines within the box are never
        // touched; nodes without a width clamp are never clamped.
        let mut line_text = lines[line_index].clone();
        let clamp_w = box_width_px.unwrap_or(0.0) * sx;
        if clamp_w > 0.0 && line_width > clamp_w && !runs.is_empty() && !line_meta.is_empty() {
            let (first_font, _) = &runs[0];
            let ell_run = "\u{2026}";
            let mut ell_total = 0.0f64;
            let mut ell_placed: Option<(i64, i64, GlyphImage, u16)> = None;
            let (first_ascent, _) = first_font.pil_ascent_descent(font_size);
            let run_y = line_index as f64 * line_height + (line_ascent - first_ascent);
            let baseline_int = (run_y + 0.5).floor() as i64 + first_ascent as i64;
            for glyph in library.shape_run(first_font, ell_run)? {
                ell_total += glyph.x_advance * font_size;
                if let Some(image) =
                    library.rasterize_glyph(first_font, glyph.glyph_id, font_size)?
                {
                    if image.width > 0 && image.height > 0 {
                        ell_placed = Some((
                            i64::from(image.left),
                            i64::from(image.top),
                            image,
                            glyph.glyph_id,
                        ));
                    }
                }
            }
            // Drop trailing glyphs (by pen position) until the kept line
            // plus the ellipsis fits the box; rebuild the kept text from
            // the per-glyph run/byte metadata as we go. The placed list is
            // truncated through the correspondence map (the meta index
            // counts every shaped glyph; line_placed holds only inked
            // glyphs — a bare truncate(cut) would over-keep glyphs past
            // the cut, burying the ellipsis and painting past the box).
            let mut cut = line_meta.len();
            let mut pen_cut = pen;
            while cut > 0 && pen_cut + ell_total + spacing > clamp_w {
                pen_cut -= line_meta[cut - 1].2;
                cut -= 1;
            }
            let kept_placed_len = if cut > 0 { line_meta[cut - 1].3 } else { 0 };
            // The kept text: the full prefix of every fully-kept run plus
            // the cut run's text up to the first dropped glyph's start.
            let (cut_run, cut_byte) = if cut < line_meta.len() {
                (line_meta[cut].0, line_meta[cut].1)
            } else {
                (usize::MAX, 0)
            };
            let mut kept = String::new();
            for (run_index, (font, run_text)) in runs.iter().enumerate() {
                if run_index > cut_run {
                    break;
                }
                if run_index < cut_run {
                    kept.push_str(run_text);
                } else {
                    kept.push_str(&run_text[..cut_byte.min(run_text.len())]);
                }
                let _ = font;
            }
            kept.push('\u{2026}');
            // Truncate the placed glyphs to the cut and place the
            // ellipsis at the kept pen position.
            // Truncate the placed glyphs to the mapped length (the
            // correspondence map, never the raw meta index).
            line_placed.truncate(kept_placed_len);
            if let Some((left, top, image, glyph_id)) = ell_placed {
                let image_x = (pen_cut + spacing + 0.5).floor() as i64 + left;
                let image_y = baseline_int - top;
                let x1 = image_x + i64::from(image.width);
                let y1 = image_y + i64::from(image.height);
                ink = Some(match ink {
                    None => (image_x, image_y, x1, y1),
                    Some((ix0, iy0, ix1, iy1)) => {
                        (ix0.min(image_x), iy0.min(image_y), ix1.max(x1), iy1.max(y1))
                    }
                });
                line_placed.push(PlacedGlyph {
                    image_x,
                    image_y,
                    source: first_font.source().to_string(),
                    glyph_id,
                    image,
                });
            }
            line_width = pen_cut + spacing + ell_total;
            line_text = kept;
        }

        line_layouts.push(LineLayout {
            text: line_text,
            width: line_width,
            ascent: line_ascent,
        });
        line_runs.push(
            runs.iter()
                .map(|(font, run_text)| TextRun {
                    source: font.source().to_string(),
                    text: run_text.clone(),
                })
                .collect(),
        );
        placed.push(line_placed);
    }

    let total_width = line_layouts
        .iter()
        .map(|line| line.width)
        .fold(1.0f64, |acc, w| acc.max(w));

    // The #411 placement formula (display px, then scaled to logical).
    let paste_x = x * sx;
    let paste_y = y * sy;
    let has_box = box_width_px.is_some() || box_height_px.is_some();
    let box_w = box_width_px.unwrap_or(0.0) * sx;
    let box_h = box_height_px.unwrap_or(0.0) * sy;
    let line_count = lines.len() as f64;

    let (origin_x, area_top, baseline0);
    if has_box {
        origin_x = match (align_horizontal, box_w > 0.0) {
            (AlignHorizontal::Center, true) => paste_x + (box_w - total_width) / 2.0,
            (AlignHorizontal::Right, true) => paste_x + box_w - total_width,
            _ => paste_x,
        };
        area_top = match (align_vertical, box_h > 0.0) {
            (AlignVertical::Center, true) => paste_y + (box_h - line_count * line_height) / 2.0,
            (AlignVertical::Bottom, true) => paste_y + box_h - line_count * line_height,
            _ => paste_y,
        };
        let font_h = primary.line_height_em() * font_size;
        baseline0 = area_top + (line_height - font_h) / 2.0 + primary.ascent_em() * font_size;
    } else {
        origin_x = paste_x;
        area_top = paste_y;
        baseline0 = 0.0;
    }

    let ink_box_image = ink;
    let mut glyphs: Vec<LaidGlyph> = Vec::new();
    let mut ink_box: Option<(f64, f64, f64, f64)> = None;
    for line_placed in placed {
        for placed_glyph in line_placed {
            let (screen_x, screen_y) = match (has_box, ink_box_image) {
                (true, _) => (
                    origin_x + placed_glyph.image_x as f64,
                    baseline0 - total_ascent + placed_glyph.image_y as f64,
                ),
                // Ink-anchored: the ink's top-left lands at the node pos.
                (false, Some((ix0, iy0, _, _))) => (
                    paste_x + (placed_glyph.image_x - ix0) as f64,
                    paste_y + (placed_glyph.image_y - iy0) as f64,
                ),
                (false, None) => continue,
            };
            let logical_x = screen_x / sx;
            let logical_y = screen_y / sy;
            let logical_w = f64::from(placed_glyph.image.width) / sx;
            let logical_h = f64::from(placed_glyph.image.height) / sy;
            ink_box = Some(match ink_box {
                None => (
                    logical_x,
                    logical_y,
                    logical_x + logical_w,
                    logical_y + logical_h,
                ),
                Some((bx0, by0, bx1, by1)) => (
                    bx0.min(logical_x),
                    by0.min(logical_y),
                    bx1.max(logical_x + logical_w),
                    by1.max(logical_y + logical_h),
                ),
            });
            glyphs.push(LaidGlyph {
                x: logical_x,
                y: logical_y,
                width: logical_w,
                height: logical_h,
                image: placed_glyph.image,
                source: placed_glyph.source,
                glyph_id: placed_glyph.glyph_id,
                size_px: font_size,
                weight: *font_weight,
            });
        }
    }

    Ok(Some(TextLayout {
        lines: line_layouts,
        line_height,
        total_ascent,
        total_descent,
        has_box,
        origin_x: origin_x / sx,
        area_top: area_top / sy,
        baseline0: baseline0 / sy,
        runs: line_runs,
        ink_box,
        glyphs,
    }))
}

/// Mirrors `font_fallback.split_runs`: consecutive chars grouped by their
/// covering font; default-ignorables and bare newlines dropped.
fn split_runs(chain: &FontChainSpec, text: &str) -> Vec<(FontSpec, String)> {
    let mut runs: Vec<(FontSpec, String)> = Vec::new();
    for ch in text.chars() {
        if ch == '\n' || super::font::is_default_ignorable(ch) {
            continue;
        }
        let font = font_for(chain, ch);
        if let Some(last) = runs.last_mut() {
            if last.0.source() == font.source() {
                last.1.push(ch);
                continue;
            }
        }
        runs.push((font, ch.to_string()));
    }
    runs
}

/// Mirrors `FontChain.font_for`: whitespace and total-misses stay on the
/// primary; otherwise the first font covering the glyph.
fn font_for(chain: &FontChainSpec, ch: char) -> FontSpec {
    if ch.is_whitespace() {
        return chain.fonts[0].clone();
    }
    for font in &chain.fonts {
        if font.covers(ch) {
            return font.clone();
        }
    }
    chain.fonts[0].clone()
}

/// Mirrors `_wrap_text_lines`: greedy word wrap measured through the chain
/// (explicit newlines kept; the measure ignores letter spacing like the
/// reference).
fn wrap_text(
    chain: &FontChainSpec,
    library: &mut FontLibrary,
    text: &str,
    max_width: f64,
    font_size: f64,
    spacing: f64,
) -> Result<Vec<String>, TextError> {
    let _ = spacing; // the wrap measurement ignores spacing (reference parity)
    let mut lines: Vec<String> = Vec::new();
    for hard_line in text.split('\n') {
        let words: Vec<&str> = hard_line.split(' ').collect();
        let mut current = String::new();
        for word in words {
            let candidate = if current.is_empty() {
                word.to_string()
            } else {
                format!("{current} {word}")
            };
            let fits = current.is_empty()
                || measure_text(chain, library, &candidate, font_size)? <= max_width;
            if fits {
                current = candidate;
            } else {
                lines.push(current);
                current = word.to_string();
            }
        }
        lines.push(current);
    }
    Ok(lines)
}

fn measure_text(
    chain: &FontChainSpec,
    library: &mut FontLibrary,
    text: &str,
    font_size: f64,
) -> Result<f64, TextError> {
    let mut width = 0.0;
    for (font, run_text) in split_runs(chain, text) {
        for glyph in library.shape_run(&font, &run_text)? {
            width += glyph.x_advance * font_size;
        }
    }
    Ok(width)
}
