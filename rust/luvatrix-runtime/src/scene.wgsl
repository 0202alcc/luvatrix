// Scene v0 shape shader: one instanced quad batch per present.
//
// Instance attributes: pixel-space rect (x, y, w, h), shape kind
// (0 = rect, 1 = rounded, 2 = circle), radius, fill RGBA, stroke RGBA,
// stroke width, stroke alignment (0 = INSIDE, 1 = CENTER, 2 = OUTSIDE —
// Figma's strokeAlign). Frame uniform: logical pixel size + content offset
// (scroll applies as a transform here — geometry is never rebuilt for
// offset-only revisions).
//
// Coverage is a signed-distance field with fwidth-based antialiasing; rect
// is the rounded SDF with radius 0. Strokes are a second SDF annulus around
// the boundary (INSIDE [-w, 0], CENTER [-w/2, w/2], OUTSIDE [0, w])
// composited over the fill in premultiplied space — one pass, one blend.
// Unstroked shapes (width 0) gate the stroke contribution to exactly zero,
// so the fill-only output stays byte-identical to the pre-stroke shader
// (the RUST-03 shape checksum goldens hold). Output is premultiplied alpha,
// blended One / OneMinusSrcAlpha over the pass clear color.

struct FrameUniform {
    logical: vec2<f32>,
    content_offset: vec2<f32>,
}

@group(0) @binding(0) var<uniform> frame: FrameUniform;

struct VertexOut {
    @builtin(position) position: vec4<f32>,
    @location(0) px: vec2<f32>,
    @location(1) center: vec2<f32>,
    @location(2) half_size: vec2<f32>,
    @location(3) shape: vec2<f32>,
    @location(4) color: vec4<f32>,
    @location(5) stroke_color: vec4<f32>,
    @location(6) stroke_params: vec3<f32>,
}

// How far the stroke band reaches outside the fill bounds: the quad
// geometry expands by this so CENTER/OUTSIDE strokes are never clipped.
fn stroke_pad(align: u32, width: f32) -> f32 {
    if (width <= 0.0) {
        return 0.0;
    }
    if (align == 2u) {
        return width; // OUTSIDE
    }
    if (align == 1u) {
        return width * 0.5; // CENTER
    }
    return 0.0; // INSIDE
}

@vertex
fn vs_main(
    @builtin(vertex_index) vertex_index: u32,
    @location(0) rect: vec4<f32>,
    @location(1) kind: u32,
    @location(2) radius: f32,
    @location(3) color: vec4<f32>,
    @location(4) stroke_color: vec4<f32>,
    @location(5) stroke_width: f32,
    @location(6) stroke_align: u32,
) -> VertexOut {
    var corners = array<vec2<f32>, 4>(
        vec2<f32>(0.0, 0.0),
        vec2<f32>(1.0, 0.0),
        vec2<f32>(0.0, 1.0),
        vec2<f32>(1.0, 1.0),
    );
    let corner = corners[vertex_index];
    let half = vec2<f32>(rect.z, rect.w) * 0.5;
    // The quad expands outward by the stroke's outside extent; the SDF
    // center/half-size stay the ORIGINAL shape's so the fill and the band
    // anchor to the true boundary.
    let pad = vec2<f32>(stroke_pad(stroke_align, stroke_width));
    let outward = (corner * 2.0 - vec2<f32>(1.0)) * pad;
    // Screen-space geometry with the content-offset transform applied.
    let center = vec2<f32>(rect.x + rect.z * 0.5, rect.y + rect.w * 0.5) - frame.content_offset;
    let px = vec2<f32>(rect.x + corner.x * rect.z, rect.y + corner.y * rect.w) + outward - frame.content_offset;
    let ndc = vec2<f32>(px.x / frame.logical.x * 2.0 - 1.0, 1.0 - px.y / frame.logical.y * 2.0);
    var out: VertexOut;
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.px = px;
    out.center = center;
    out.half_size = half;
    out.shape = vec2<f32>(f32(kind), radius);
    out.color = color;
    out.stroke_color = stroke_color;
    out.stroke_params = vec3<f32>(stroke_width, f32(stroke_align), 0.0);
    return out;
}

fn rounded_rect_sdf(offset: vec2<f32>, half_size: vec2<f32>, radius: f32) -> f32 {
    let clamped_radius = clamp(radius, 0.0, min(half_size.x, half_size.y));
    // Exact rounded-box SDF: the Minkowski sum of the inner box
    // (half-extents half_size - r) with a disk of radius r, so the inner-box
    // SDF (outside + inside) subtracts r. Without the -r term the shape
    // collapses to the inner box: square corners, extent inset by r.
    let q = abs(offset) - (half_size - vec2<f32>(clamped_radius, clamped_radius));
    let outside = length(max(q, vec2<f32>(0.0, 0.0)));
    let inside = min(max(q.x, q.y), 0.0);
    return outside + inside - clamped_radius;
}

@fragment
fn fs_main(in: VertexOut) -> @location(0) vec4<f32> {
    let kind = u32(in.shape.x);
    var distance_px = 0.0;
    if (kind == 2u) {
        let radius = min(in.half_size.x, in.half_size.y);
        distance_px = length(in.px - in.center) - radius;
    } else {
        distance_px = rounded_rect_sdf(in.px - in.center, in.half_size, in.shape.y);
    }
    let width = fwidth(distance_px) + 0.000001;
    let coverage = clamp(0.5 - distance_px / width, 0.0, 1.0);

    // The stroke band: an SDF annulus around the boundary, per Figma's
    // strokeAlign. band <= 0 inside the band; fwidth antialiases both
    // band edges. Everything is computed unconditionally and gated by a
    // multiply so unstroked shapes keep their exact fill-only bytes.
    let stroke_width = in.stroke_params.x;
    let stroke_align = u32(in.stroke_params.y);
    var lo = -stroke_width;
    var hi = 0.0;
    if (stroke_align == 1u) {
        lo = -stroke_width * 0.5;
        hi = stroke_width * 0.5;
    } else if (stroke_align == 2u) {
        lo = 0.0;
        hi = stroke_width;
    }
    let band_distance = max(lo - distance_px, distance_px - hi);
    let band_aa = fwidth(band_distance) + 0.000001;
    let band_coverage = clamp(0.5 - band_distance / band_aa, 0.0, 1.0);
    let stroke_on = select(0.0, 1.0, stroke_width > 0.0 && in.stroke_color.a > 0.0);
    let stroke_coverage = band_coverage * stroke_on;

    // Premultiplied fill, then the stroke composited OVER it (Figma draws
    // the stroke band above the fill): out = S + F * (1 - S.a). With a
    // zero stroke contribution this is exactly the fill bytes.
    let fill = vec4<f32>(in.color.rgb * coverage, in.color.a * coverage);
    let stroke = vec4<f32>(in.stroke_color.rgb * stroke_coverage, in.stroke_color.a * stroke_coverage);
    let out = stroke + fill * (1.0 - stroke.a);
    if (out.a <= 0.0) {
        discard;
    }
    return out;
}
