//! The 2D viewer's DXF lane (Alec's Dec 16 direction): one 2D document
//! viewer opens PDF and DXF, and the DXF side renders REAL 2D geometry —
//! not the CAD pane's empty viewport (the wound the CAD viewers parity
//! lane reported: the DXF format carries no embedded preview and no
//! server raster route covers CAD mimes).
//!
//! The parse turns a DXF drawing's entities into bounded, stroke-based
//! geometry the pages pane paints with the established scene-v0
//! vocabulary (the path-node gap's documented convention: strokes chain
//! thin rects; circles and text are first-class nodes). Coordinates stay
//! in DRAWING UNITS, Y up, exactly as the DXF stores them; the paint maps
//! them into the sheet card's aspect-fit box (flipping Y) so pan, zoom,
//! and the markup pipeline treat a drawing sheet like any other page.
//!
//! V1 entity set (the common 2D drawing set; the rest skip and count):
//! `LINE`, `LWPOLYLINE` (with bulged segments), `POLYLINE` (2D, with
//! vertices), `CIRCLE`, `ARC`, `ELLIPSE` (flattened), `SPLINE` (the
//! control polygon — the documented approximation), `SOLID` (outline),
//! `TEXT`, `MTEXT` (the common format codes stripped), and `INSERT`
//! (block references, expanded translate/scale/rotate, depth-capped).
//! Infinite entities (`RAY`, `XLINE`) and annotation/proxy types carry no
//! bounded 2D content a V1 sheet can draw.

use std::collections::HashMap;
use std::io::Cursor;

use dxf::entities::{Entity, EntityType};
use dxf::Drawing;
use luvatrix_scene::{AlignHorizontal, AlignVertical, Rgba, SceneNode, StrokeAlign};

/// One sheet's element budget: the most strokes + circles + texts a sheet
/// carries (each flattened arc segment rides inside its stroke's point
/// list, so this bounds the paint's node count — the chained-rect
/// convention emits one node per segment).
pub(crate) const DXF_MAX_ELEMENTS_PER_SHEET: usize = 6000;
/// Insert expansion's recursion cap (nested block references).
const DXF_MAX_INSERT_DEPTH: usize = 4;
/// A flattened arc's segment budget (per arc, angular step ~11.25°).
const DXF_MAX_ARC_SEGMENTS: usize = 32;
const DXF_MIN_ARC_SEGMENTS: usize = 2;
/// One stroke's segment budget. The element budget bounds how many
/// ELEMENTS a sheet carries, but a single polyline is ONE element however
/// many vertices it holds — and the paint emits one chained rect per
/// segment. A crafted 20k-vertex polyline would otherwise buy ~20k scene
/// nodes for the price of one budget unit, on both the renderer's and the
/// markup layer's every-frame walk. Capped at 4096 segments (4097
/// points), the same order as the element budget.
const DXF_MAX_SEGMENTS_PER_STROKE: usize = 4096;
/// An empty or degenerate sheet's fallback extent (drawing units) — the
/// empty drawing still paints as a real, empty sheet.
const DXF_EMPTY_EXTENT: f64 = 100.0;
/// The drawing ink's hairline (screen px at the card): CAD drawings
/// draw hairlines — the ink does not scale with the sheet the way a
/// markup stroke does.
const DXF_INK_PX: f64 = 1.5;

/// One stroke: a polyline's points in drawing units (Y up), whether the
/// path closes back to its first point, and the resolved ACI color.
#[derive(Clone, PartialEq)]
pub(crate) struct DxfStroke {
    pub points: Vec<(f64, f64)>,
    pub closed: bool,
    pub color: (u8, u8, u8),
}

/// One circle: the center, the radius (drawing units), and the color.
#[derive(Clone, PartialEq)]
pub(crate) struct DxfCircle {
    pub cx: f64,
    pub cy: f64,
    pub r: f64,
    pub color: (u8, u8, u8),
}

/// One text: the anchor (baseline-left approximation), the text height,
/// the CCW rotation, and the (format-stripped) value.
#[derive(Clone, PartialEq)]
pub(crate) struct DxfText {
    pub x: f64,
    pub y: f64,
    pub height: f64,
    pub rotation_deg: f64,
    pub value: String,
    pub color: (u8, u8, u8),
}

/// One drawing sheet: the model space (or the paper-space entities'
/// merged layout), its drawing-unit extent, and its geometry.
#[derive(Clone, PartialEq)]
pub(crate) struct DxfSheet {
    pub name: String,
    pub width: f64,
    pub height: f64,
    pub strokes: Vec<DxfStroke>,
    pub circles: Vec<DxfCircle>,
    pub texts: Vec<DxfText>,
    /// Whether the element budget cut the sheet's content short (the
    /// honest signal the PR reports; the paint draws what landed).
    pub truncated: bool,
}

/// The parse result: the drawing's sheets (model first, then the merged
/// paper-space layout when the drawing carries paper-space entities).
#[derive(Clone, PartialEq)]
pub(crate) struct ParsedDxf {
    pub sheets: Vec<DxfSheet>,
}

/// The ACI palette's V1 slice (the common indices + the gray ramp); the
/// rest of the palette maps to the default ink. ACI 7 is WHITE — on the
/// pane's white sheet the CAD convention inks it BLACK.
fn aci_color(index: u8) -> (u8, u8, u8) {
    match index {
        1 => (255, 0, 0),
        2 => (255, 255, 0),
        3 => (0, 255, 0),
        4 => (0, 255, 255),
        5 => (0, 0, 255),
        6 => (255, 0, 255),
        7 => (0, 0, 0),
        8 => (128, 128, 128),
        9 => (192, 192, 192),
        250..=255 => {
            let level = 51 + (index as u32 - 250) * 36;
            (level as u8, level as u8, level as u8)
        }
        _ => (0, 0, 0),
    }
}

/// The resolved entity ink: the entity's own color, else its layer's,
/// else the default. BYBLOCK resolves during insert expansion (the
/// insert's own color stands in).
fn entity_color(
    color: &dxf::Color,
    layer: &str,
    layers: &HashMap<String, (u8, u8, u8)>,
    block_color: Option<(u8, u8, u8)>,
) -> (u8, u8, u8) {
    if let Some(index) = color.index() {
        return aci_color(index);
    }
    if color.is_by_block() {
        return block_color.unwrap_or((0, 0, 0));
    }
    if color.is_by_layer() {
        if let Some(ink) = layers.get(layer) {
            return *ink;
        }
    }
    (0, 0, 0)
}

/// One sheet under construction: the geometry pushes carry the shared
/// element budget so a huge drawing truncates instead of flooding the
/// paint.
struct SheetBuilder {
    name: String,
    strokes: Vec<DxfStroke>,
    circles: Vec<DxfCircle>,
    texts: Vec<DxfText>,
    budget: usize,
    /// Whether anything was dropped (a spent element budget or a capped
    /// stroke). The sheet reports it so the paint's reader knows the
    /// drawing landed partially rather than in full.
    truncated: bool,
}

impl SheetBuilder {
    fn new(name: &str) -> Self {
        Self {
            name: name.to_string(),
            strokes: Vec::new(),
            circles: Vec::new(),
            texts: Vec::new(),
            budget: DXF_MAX_ELEMENTS_PER_SHEET,
            truncated: false,
        }
    }

    /// Whether the element budget is spent — the expansion's early exit
    /// (there is nothing left to paint, so there is nothing left to
    /// parse).
    fn spent(&self) -> bool {
        self.budget == 0
    }

    fn push_stroke(
        &mut self,
        mut points: Vec<(f64, f64)>,
        mut closed: bool,
        color: (u8, u8, u8),
    ) {
        // A stroke needs at least two distinct points to draw.
        points.retain(|point| point.0.is_finite() && point.1.is_finite());
        if points.len() < 2 || self.budget == 0 {
            if self.budget == 0 && points.len() >= 2 {
                self.truncated = true;
            }
            return;
        }
        // One entity's emission is bounded (the per-stroke segment cap):
        // a 20k-vertex polyline must not buy 20k scene nodes for the
        // price of one budget unit.
        if points.len() > DXF_MAX_SEGMENTS_PER_STROKE + 1 {
            points.truncate(DXF_MAX_SEGMENTS_PER_STROKE + 1);
            // A capped path is an open path: closing it would draw a
            // chord back to the origin from where the cap landed — an
            // edge the drawing does not have.
            closed = false;
            self.truncated = true;
        }
        self.budget -= 1;
        self.strokes.push(DxfStroke {
            points,
            closed,
            color,
        });
    }

    fn push_circle(&mut self, cx: f64, cy: f64, r: f64, color: (u8, u8, u8)) {
        if !cx.is_finite() || !cy.is_finite() || !r.is_finite() || r <= 0.0 {
            return;
        }
        if self.budget == 0 {
            self.truncated = true;
            return;
        }
        self.budget -= 1;
        self.circles.push(DxfCircle { cx, cy, r, color });
    }

    fn push_text(&mut self, text: DxfText) {
        if !text.value.is_empty()
            && text.height.is_finite()
            && text.x.is_finite()
            && text.y.is_finite()
        {
            if self.budget == 0 {
                self.truncated = true;
                return;
            }
            self.budget -= 1;
            self.texts.push(text);
        }
    }

    fn finish(self) -> DxfSheet {
        let bounds = self.bounds();
        let (width, height) = match bounds {
            // A degenerate axis (a flat drawing) still gets a drawable
            // extent so the card's aspect never divides by zero.
            Some((min, max)) => ((max.0 - min.0).max(1.0), (max.1 - min.1).max(1.0)),
            None => (DXF_EMPTY_EXTENT, DXF_EMPTY_EXTENT),
        };
        // The geometry normalizes to the sheet's own origin (the bounds'
        // minimum): the paint maps unit-space coordinates straight into
        // the card's box, whatever drawing space the file lived in.
        let (dx, dy) = match bounds {
            Some((min, _)) => (min.0, min.1),
            None => (0.0, 0.0),
        };
        let mut strokes = self.strokes;
        for stroke in &mut strokes {
            for point in &mut stroke.points {
                point.0 -= dx;
                point.1 -= dy;
            }
        }
        let mut circles = self.circles;
        for circle in &mut circles {
            circle.cx -= dx;
            circle.cy -= dy;
        }
        let mut texts = self.texts;
        for text in &mut texts {
            text.x -= dx;
            text.y -= dy;
        }
        DxfSheet {
            name: self.name,
            width,
            height,
            strokes,
            circles,
            texts,
            truncated: self.truncated || self.budget == 0,
        }
    }

    /// The sheet's geometry bounds `(min, max)` in drawing units, or
    /// `None` when nothing finite spans it (an empty sheet).
    fn bounds(&self) -> Option<((f64, f64), (f64, f64))> {
        let mut min = (f64::INFINITY, f64::INFINITY);
        let mut max = (f64::NEG_INFINITY, f64::NEG_INFINITY);
        let mut span = |x: f64, y: f64| {
            if x.is_finite() && y.is_finite() {
                min.0 = min.0.min(x);
                min.1 = min.1.min(y);
                max.0 = max.0.max(x);
                max.1 = max.1.max(y);
            }
        };
        for stroke in &self.strokes {
            for (x, y) in &stroke.points {
                span(*x, *y);
            }
        }
        for circle in &self.circles {
            span(circle.cx - circle.r, circle.cy - circle.r);
            span(circle.cx + circle.r, circle.cy + circle.r);
        }
        for text in &self.texts {
            span(text.x, text.y);
        }
        if min.0 > max.0 || min.1 > max.1 {
            None
        } else {
            Some((min, max))
        }
    }
}

/// The drawing sheet's painted ink: the geometry mapped into the sheet
/// card's box (Y flipped — the drawing's up is the card's up), with the
/// established stroke convention (the scene graph's path-node gap:
/// strokes chain thin rects). A drawing's ink is a constant hairline on
/// the card — the CAD convention — while the MARKUP over the sheet
/// scales with the page like a pdf annotation. `max_segments` bounds the
/// emission (the thumbnails' minis pass a small one).
pub(crate) fn sheet_nodes(
    sheet: &DxfSheet,
    box_rect: (f64, f64, f64, f64),
    z: i64,
    font_family: &str,
    max_segments: usize,
) -> Vec<SceneNode> {
    let (bx, by, bw, bh) = box_rect;
    let scale = (bw / sheet.width).min(bh / sheet.height);
    if !(scale.is_finite() && scale > 0.0) {
        return Vec::new();
    }
    let map = |x: f64, y: f64| (bx + x * scale, by + (sheet.height - y) * scale);
    let mut nodes: Vec<SceneNode> = Vec::new();
    let mut segments = 0usize;
    'stroke_loop: for stroke in &sheet.strokes {
        let rgba = Rgba(stroke.color.0, stroke.color.1, stroke.color.2, 255);
        let pts: Vec<(f64, f64)> = stroke.points.iter().map(|(x, y)| map(*x, *y)).collect();
        let mut pairs: Vec<((f64, f64), (f64, f64))> =
            pts.windows(2).map(|pair| (pair[0], pair[1])).collect();
        if stroke.closed {
            if let (Some(first), Some(last)) = (pts.first(), pts.last()) {
                if (first.0 - last.0).abs() > f64::EPSILON
                    || (first.1 - last.1).abs() > f64::EPSILON
                {
                    pairs.push((*last, *first));
                }
            }
        }
        for ((x1, y1), (x2, y2)) in pairs {
            if segments >= max_segments {
                break 'stroke_loop;
            }
            segments += 1;
            nodes.push(SceneNode::Rect {
                x: x1.min(x2),
                y: y1.min(y2),
                width: (x2 - x1).abs().max(DXF_INK_PX),
                height: (y2 - y1).abs().max(DXF_INK_PX),
                color_rgba: rgba,
                z_index: z,
            });
        }
    }
    for circle in &sheet.circles {
        let (cx, cy) = map(circle.cx, circle.cy);
        nodes.push(SceneNode::Circle {
            cx,
            cy,
            radius: circle.r * scale,
            fill_rgba: Rgba::TRANSPARENT,
            stroke_rgba: Rgba(circle.color.0, circle.color.1, circle.color.2, 255),
            stroke_width: DXF_INK_PX,
            stroke_align: StrokeAlign::Inside,
            z_index: z,
        });
    }
    for text in &sheet.texts {
        let (x, y) = map(text.x, text.y);
        nodes.push(SceneNode::Text {
            text: text.value.clone(),
            x,
            y,
            font_family: font_family.to_string(),
            font_size_px: text.height * scale,
            color_rgba: Rgba(text.color.0, text.color.1, text.color.2, 255),
            z_index: z,
            max_width_px: None,
            // The drawing's CCW rotation negates through the Y flip.
            rotation_deg: -text.rotation_deg,
            cache_key: None,
            line_height_px: None,
            letter_spacing_px: 0.0,
            font_weight: 400,
            align_horizontal: AlignHorizontal::Left,
            align_vertical: AlignVertical::Top,
            box_width_px: None,
            box_height_px: None,
        });
    }
    nodes
}

/// The flattened arc's sampled points from `center` between the two
/// angles (degrees, CCW positive sweep).
fn arc_points(cx: f64, cy: f64, r: f64, start_deg: f64, sweep_deg: f64) -> Vec<(f64, f64)> {
    let sweep = sweep_deg.abs();
    if !(r.is_finite() && r > 0.0 && sweep.is_finite()) || sweep <= f64::EPSILON {
        return Vec::new();
    }
    let segments =
        ((sweep / 11.25).ceil() as usize).clamp(DXF_MIN_ARC_SEGMENTS, DXF_MAX_ARC_SEGMENTS);
    let start = start_deg.to_radians();
    let step = sweep_deg.to_radians() / segments as f64;
    (0..=segments)
        .map(|index| {
            let angle = start + step * index as f64;
            (cx + r * angle.cos(), cy + r * angle.sin())
        })
        .collect()
}

/// A bulged LWPOLYLINE segment's arc points (the DXF bulge is the
/// tangent of a quarter of the signed included angle; positive runs
/// counterclockwise from the start point to the endpoint).
fn bulge_points(p1: (f64, f64), p2: (f64, f64), bulge: f64) -> Vec<(f64, f64)> {
    if bulge == 0.0 || !bulge.is_finite() {
        return Vec::new();
    }
    let dx = p2.0 - p1.0;
    let dy = p2.1 - p1.1;
    let d = (dx * dx + dy * dy).sqrt();
    if !(d.is_finite() && d > f64::EPSILON) {
        return Vec::new();
    }
    let theta = 4.0 * bulge.atan(); // signed included angle, |theta| < π
    let half = (theta.abs() / 2.0).sin();
    if half <= f64::EPSILON {
        return Vec::new();
    }
    let r = d / (2.0 * half);
    let height = d / (2.0 * (theta.abs() / 2.0).tan());
    let (ux, uy) = (dx / d, dy / d);
    let (lx, ly) = (-uy, ux); // the left normal (Y up)
    let sign = if theta > 0.0 { 1.0 } else { -1.0 };
    let (cx, cy) = (
        (p1.0 + p2.0) / 2.0 + lx * height * sign,
        (p1.1 + p2.1) / 2.0 + ly * height * sign,
    );
    let start = (p1.1 - cy).atan2(p1.0 - cx);
    let sweep = theta.to_degrees();
    let mut points = arc_points(cx, cy, r, start.to_degrees(), sweep);
    if let Some(last) = points.last_mut() {
        *last = p2;
    }
    points
}

/// MText's common format codes stripped to plain text (the V1 render
/// draws the characters; stacked fractions and inline styles flatten).
fn strip_mtext_codes(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        match ch {
            '\\' => strip_mtext_escape(&mut chars, &mut out),
            '{' | '}' => {}
            '%' => strip_mtext_percent(&mut chars, &mut out),
            other => out.push(other),
        }
    }
    out
}

/// One backslash escape: a paragraph/space break becomes a space, the
/// inline style codes (`\f`, `\H`, `\A`, `\C`, …) drop with their
/// trailing `;`, and anything else keeps its backslash.
fn strip_mtext_escape(chars: &mut std::iter::Peekable<std::str::Chars<'_>>, out: &mut String) {
    let Some(escaped) = chars.next() else {
        out.push('\\');
        return;
    };
    match escaped {
        'P' | '~' => out.push(' '),
        '\\' | '{' | '}' => {
            out.push('\\');
            out.push(escaped);
        }
        _ => {
            let mut trailer = String::new();
            for follow in chars.by_ref() {
                trailer.push(follow);
                if follow == ';' || trailer.len() > 32 {
                    break;
                }
            }
            if !trailer.ends_with(';') {
                out.push('\\');
                out.push(escaped);
                out.push_str(&trailer);
            }
        }
    }
}

/// The `%%d`/`%%p`/`%%c` legacy specials read as their glyphs; any other
/// `%%` pair and a lone `%` stay literal.
fn strip_mtext_percent(chars: &mut std::iter::Peekable<std::str::Chars<'_>>, out: &mut String) {
    if chars.peek() != Some(&'%') {
        out.push('%');
        return;
    }
    chars.next();
    match chars.next() {
        Some('d') => out.push('°'),
        Some('p') => out.push('±'),
        Some('c') => out.push('⌀'),
        Some(other) => {
            out.push_str("%%");
            out.push(other);
        }
        None => out.push_str("%%"),
    }
}

/// The block lookup's name key (the crate's anonymous blocks aside, the
/// plain name match covers the V1 set).
struct GeometryPass<'a> {
    blocks: HashMap<String, Vec<Entity>>,
    layers: HashMap<String, (u8, u8, u8)>,
    model: &'a mut SheetBuilder,
    layout: Option<&'a mut SheetBuilder>,
}

impl GeometryPass<'_> {
    fn color_for(
        &self,
        color: &dxf::Color,
        layer: &str,
        block_color: Option<(u8, u8, u8)>,
    ) -> (u8, u8, u8) {
        entity_color(color, layer, &self.layers, block_color)
    }

    /// Whether the sheet the entity would land on has spent its element
    /// budget (the insert expansion's early exit).
    fn sheet_spent(&self, paper_space: bool) -> bool {
        match (paper_space, self.layout.as_deref()) {
            (true, Some(layout)) => layout.spent(),
            _ => self.model.spent(),
        }
    }

    fn push_entity(
        &mut self,
        entity: &Entity,
        paper_space: bool,
        block_color: Option<(u8, u8, u8)>,
        depth: usize,
    ) {
        let color = self.color_for(&entity.common.color, &entity.common.layer, block_color);
        match &entity.specific {
            EntityType::Line(line) => {
                let points = vec![(line.p1.x, line.p1.y), (line.p2.x, line.p2.y)];
                self.emit_stroke(points, false, color, paper_space);
            }
            EntityType::LwPolyline(poly) => {
                let closed = poly.flags & 1 != 0;
                let mut points: Vec<(f64, f64)> = Vec::with_capacity(poly.vertices.len() + 1);
                let count = poly.vertices.len();
                for (index, vertex) in poly.vertices.iter().enumerate() {
                    let current = (vertex.x, vertex.y);
                    points.push(current);
                    if vertex.bulge != 0.0 {
                        let next = if index + 1 < count {
                            (poly.vertices[index + 1].x, poly.vertices[index + 1].y)
                        } else if closed && count > 1 {
                            (poly.vertices[0].x, poly.vertices[0].y)
                        } else {
                            continue;
                        };
                        points.extend(bulge_points(current, next, vertex.bulge));
                    }
                }
                self.emit_stroke(points, closed, color, paper_space);
            }
            EntityType::Polyline(poly) => {
                let closed = poly.flags & 1 != 0;
                let points: Vec<(f64, f64)> = poly
                    .vertices()
                    .map(|vertex| (vertex.location.x, vertex.location.y))
                    .collect();
                self.emit_stroke(points, closed, color, paper_space);
            }
            EntityType::Circle(circle) => {
                self.emit_circle(
                    circle.center.x,
                    circle.center.y,
                    circle.radius,
                    color,
                    paper_space,
                );
            }
            EntityType::Arc(arc) => {
                let sweep = arc.end_angle - arc.start_angle;
                let sweep = if sweep <= 0.0 { sweep + 360.0 } else { sweep };
                let points = arc_points(
                    arc.center.x,
                    arc.center.y,
                    arc.radius,
                    arc.start_angle,
                    sweep,
                );
                self.emit_stroke(points, false, color, paper_space);
            }
            EntityType::Ellipse(ellipse) => {
                let major = &ellipse.major_axis;
                let ratio = ellipse.minor_axis_ratio;
                if !(ratio.is_finite() && ratio > 0.0) {
                    return;
                }
                let a = (major.x * major.x + major.y * major.y).sqrt();
                if !(a.is_finite() && a > f64::EPSILON) {
                    return;
                }
                let b = a * ratio;
                let (ux, uy) = (major.x / a, major.y / a);
                let (nx, ny) = (-uy, ux);
                let start = ellipse.start_parameter;
                let end = ellipse.end_parameter;
                let sweep = (end - start).abs();
                let sweep = if sweep <= f64::EPSILON {
                    2.0 * std::f64::consts::PI
                } else {
                    sweep
                };
                let segments =
                    ((sweep / (2.0 * std::f64::consts::PI) * 64.0).ceil() as usize).clamp(8, 96);
                let mut points = Vec::with_capacity(segments + 1);
                for index in 0..=segments {
                    let t = start + (end - start) * index as f64 / segments as f64;
                    let (ct, st) = t.sin_cos();
                    points.push((
                        ellipse.center.x + ux * a * ct + nx * b * st,
                        ellipse.center.y + uy * a * ct + ny * b * st,
                    ));
                }
                self.emit_stroke(points, false, color, paper_space);
            }
            EntityType::Spline(spline) => {
                let points: Vec<(f64, f64)> = spline
                    .control_points
                    .iter()
                    .map(|point| (point.x, point.y))
                    .collect();
                self.emit_stroke(points, spline.flags & 1 != 0, color, paper_space);
            }
            EntityType::Solid(solid) => {
                // The filled quad's outline (the DXF corner order's
                // bowtie: 1, 2, 4, 3 walks the perimeter).
                let points = vec![
                    (solid.first_corner.x, solid.first_corner.y),
                    (solid.second_corner.x, solid.second_corner.y),
                    (solid.fourth_corner.x, solid.fourth_corner.y),
                    (solid.third_corner.x, solid.third_corner.y),
                ];
                self.emit_stroke(points, true, color, paper_space);
            }
            EntityType::Text(text) => {
                self.emit_text(
                    DxfText {
                        x: text.location.x,
                        y: text.location.y,
                        height: text.text_height,
                        rotation_deg: text.rotation,
                        value: strip_mtext_codes(&text.value),
                        color,
                    },
                    paper_space,
                );
            }
            EntityType::MText(mtext) => {
                self.emit_text(
                    DxfText {
                        x: mtext.insertion_point.x,
                        y: mtext.insertion_point.y,
                        height: mtext.initial_text_height,
                        rotation_deg: mtext.rotation_angle,
                        value: strip_mtext_codes(&mtext.text),
                        color,
                    },
                    paper_space,
                );
            }
            EntityType::Insert(insert) => {
                self.expand_insert(insert, paper_space, color, depth);
            }
            _ => {}
        }
    }

    /// Expand one block reference: the insert transform applied per block
    /// entity, with the sheet's element budget as an EARLY exit — once the
    /// budget is spent there is nothing left to paint, so the expansion
    /// stops before it clones the remainder of the block.
    fn expand_insert(
        &mut self,
        insert: &dxf::entities::Insert,
        paper_space: bool,
        color: (u8, u8, u8),
        depth: usize,
    ) {
        if depth >= DXF_MAX_INSERT_DEPTH {
            return;
        }
        if self.sheet_spent(paper_space) {
            return;
        }
        let Some(block_len) = self.blocks.get(&insert.name).map(Vec::len) else {
            return;
        };
        let scale = |factor: f64| {
            if factor.is_finite() && factor != 0.0 {
                factor
            } else {
                1.0
            }
        };
        let (scale_x, scale_y) = (scale(insert.x_scale_factor), scale(insert.y_scale_factor));
        // p' = location + R(θ)·S(scale)·p. The V1 expansion treats the
        // block's own base point as the common (0, 0).
        for index in 0..block_len {
            if self.sheet_spent(paper_space) {
                return;
            }
            let mut transformed = match self.blocks.get(&insert.name) {
                Some(block) => block[index].clone(),
                None => return,
            };
            transform_entity(
                &mut transformed,
                scale_x,
                scale_y,
                insert.rotation,
                insert.location.x,
                insert.location.y,
            );
            self.push_entity(&transformed, paper_space, Some(color), depth + 1);
        }
    }

    fn emit_stroke(
        &mut self,
        points: Vec<(f64, f64)>,
        closed: bool,
        color: (u8, u8, u8),
        paper_space: bool,
    ) {
        if paper_space {
            if let Some(layout) = self.layout.as_deref_mut() {
                layout.push_stroke(points, closed, color);
            }
        } else {
            self.model.push_stroke(points, closed, color);
        }
    }

    fn emit_circle(&mut self, cx: f64, cy: f64, r: f64, color: (u8, u8, u8), paper_space: bool) {
        if paper_space {
            if let Some(layout) = self.layout.as_deref_mut() {
                layout.push_circle(cx, cy, r, color);
            }
        } else {
            self.model.push_circle(cx, cy, r, color);
        }
    }

    fn emit_text(&mut self, text: DxfText, paper_space: bool) {
        if paper_space {
            if let Some(layout) = self.layout.as_deref_mut() {
                layout.push_text(text);
            }
        } else {
            self.model.push_text(text);
        }
    }
}

/// Apply the insert's translate/scale/rotate to one cloned entity's
/// geometry in place (the V1 set's shapes only; others drop through).
fn transform_entity(
    entity: &mut Entity,
    scale_x: f64,
    scale_y: f64,
    rotation_deg: f64,
    tx: f64,
    ty: f64,
) {
    let (cos, sin) = rotation_deg.to_radians().sin_cos();
    let map = |x: f64, y: f64| -> (f64, f64) {
        let (sx, sy) = (x * scale_x, y * scale_y);
        (tx + sx * cos - sy * sin, ty + sx * sin + sy * cos)
    };
    match &mut entity.specific {
        EntityType::Line(line) => {
            let (x1, y1) = map(line.p1.x, line.p1.y);
            let (x2, y2) = map(line.p2.x, line.p2.y);
            line.p1 = dxf::Point::new(x1, y1, 0.0);
            line.p2 = dxf::Point::new(x2, y2, 0.0);
        }
        EntityType::LwPolyline(poly) => {
            for vertex in poly.vertices.iter_mut() {
                let (x, y) = map(vertex.x, vertex.y);
                vertex.x = x;
                vertex.y = y;
            }
        }
        EntityType::Circle(circle) => {
            let (x, y) = map(circle.center.x, circle.center.y);
            circle.center = dxf::Point::new(x, y, 0.0);
            circle.radius *= scale_x;
        }
        EntityType::Arc(arc) => {
            let (x, y) = map(arc.center.x, arc.center.y);
            arc.center = dxf::Point::new(x, y, 0.0);
            arc.radius *= scale_x;
            arc.start_angle += rotation_deg;
            arc.end_angle += rotation_deg;
        }
        EntityType::Ellipse(ellipse) => {
            let (cx, cy) = map(ellipse.center.x, ellipse.center.y);
            let (ex, ey) = map(
                ellipse.center.x + ellipse.major_axis.x,
                ellipse.center.y + ellipse.major_axis.y,
            );
            ellipse.center = dxf::Point::new(cx, cy, 0.0);
            ellipse.major_axis = dxf::Vector::new(ex - cx, ey - cy, 0.0);
        }
        EntityType::Text(text) => {
            let (x, y) = map(text.location.x, text.location.y);
            text.location = dxf::Point::new(x, y, 0.0);
            text.text_height *= scale_y.abs();
            text.rotation += rotation_deg;
        }
        EntityType::MText(mtext) => {
            let (x, y) = map(mtext.insertion_point.x, mtext.insertion_point.y);
            mtext.insertion_point = dxf::Point::new(x, y, 0.0);
            mtext.initial_text_height *= scale_y.abs();
            mtext.rotation_angle += rotation_deg;
        }
        EntityType::Solid(solid) => {
            for corner in [
                &mut solid.first_corner,
                &mut solid.second_corner,
                &mut solid.third_corner,
                &mut solid.fourth_corner,
            ] {
                let (x, y) = map(corner.x, corner.y);
                *corner = dxf::Point::new(x, y, 0.0);
            }
        }
        _ => {}
    }
}

/// Parse a DXF drawing's bytes into the 2D viewer's sheets. Errors carry
/// the crate's own message (the pane's failed state reads it).
pub(crate) fn parse_dxf_sheets(bytes: &[u8]) -> Result<ParsedDxf, String> {
    if bytes.is_empty() {
        return Err("the drawing carries no bytes".to_string());
    }
    let mut reader = Cursor::new(bytes);
    let drawing =
        Drawing::load(&mut reader).map_err(|err| format!("the drawing did not parse: {err}"))?;

    let layers: HashMap<String, (u8, u8, u8)> = drawing
        .layers()
        .filter_map(|layer| {
            layer
                .color
                .index()
                .map(|index| (layer.name.clone(), aci_color(index)))
        })
        .collect();
    let blocks: HashMap<String, Vec<Entity>> = drawing
        .blocks()
        .map(|block| (block.name.clone(), block.entities.clone()))
        .collect();

    let has_paper_space = drawing
        .entities()
        .any(|entity| entity.common.is_in_paper_space);
    let mut model = SheetBuilder::new("Model");
    let mut layout = has_paper_space.then(|| SheetBuilder::new("Layout"));
    {
        let mut pass = GeometryPass {
            blocks,
            layers,
            model: &mut model,
            layout: layout.as_mut(),
        };
        let entities: Vec<Entity> = drawing.entities().cloned().collect();
        for entity in &entities {
            let paper_space = entity.common.is_in_paper_space;
            pass.push_entity(entity, paper_space, None, 0);
        }
    }
    let mut sheets = vec![model.finish()];
    if let Some(layout) = layout {
        sheets.push(layout.finish());
    }
    Ok(ParsedDxf { sheets })
}
