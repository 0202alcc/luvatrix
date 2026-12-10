// Scene v0 shape shader: one instanced quad batch per present.
//
// Instance attributes: pixel-space rect (x, y, w, h), shape kind
// (0 = rect, 1 = rounded, 2 = circle), radius, RGBA color.
// Frame uniform: logical pixel size + content offset (scroll applies as a
// transform here — geometry is never rebuilt for offset-only revisions).
//
// Coverage is a signed-distance field with fwidth-based antialiasing; rect
// is the rounded SDF with radius 0. Output is premultiplied alpha, blended
// One / OneMinusSrcAlpha over the pass clear color.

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
}

@vertex
fn vs_main(
    @builtin(vertex_index) vertex_index: u32,
    @location(0) rect: vec4<f32>,
    @location(1) kind: u32,
    @location(2) radius: f32,
    @location(3) color: vec4<f32>,
) -> VertexOut {
    var corners = array<vec2<f32>, 4>(
        vec2<f32>(0.0, 0.0),
        vec2<f32>(1.0, 0.0),
        vec2<f32>(0.0, 1.0),
        vec2<f32>(1.0, 1.0),
    );
    let corner = corners[vertex_index];
    let half = vec2<f32>(rect.z, rect.w) * 0.5;
    // Screen-space geometry with the content-offset transform applied.
    let center = vec2<f32>(rect.x + rect.z * 0.5, rect.y + rect.w * 0.5) - frame.content_offset;
    let px = vec2<f32>(rect.x + corner.x * rect.z, rect.y + corner.y * rect.w) - frame.content_offset;
    let ndc = vec2<f32>(px.x / frame.logical.x * 2.0 - 1.0, 1.0 - px.y / frame.logical.y * 2.0);
    var out: VertexOut;
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.px = px;
    out.center = center;
    out.half_size = half;
    out.shape = vec2<f32>(f32(kind), radius);
    out.color = color;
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
    if (coverage <= 0.0) {
        discard;
    }
    return vec4<f32>(in.color.rgb * coverage, in.color.a * coverage);
}
