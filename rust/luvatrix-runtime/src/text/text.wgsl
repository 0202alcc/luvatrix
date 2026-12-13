// Glyph pass shader: instanced quads sampling the R8 atlas.
//
// Instance attributes: logical-px rect (x, y, w, h) — glyph rasters are
// produced at device resolution but placed in logical units — normalized
// atlas UV rect (u0, v0, u1, v1), RGBA color (unorm8x4 -> f32 0..1).
// Frame uniform: the scene's logical dims plus the logical content
// offset, the same transform the shape pass uses.
//
// Output is premultiplied alpha over the pass contents, blended
// One / OneMinusSrcAlpha like the shape pass.

struct FrameUniform {
    logical: vec2<f32>,
    content_offset: vec2<f32>,
}

@group(0) @binding(0) var<uniform> frame: FrameUniform;
@group(0) @binding(1) var atlas: texture_2d<f32>;
@group(0) @binding(2) var atlas_sampler: sampler;

struct VertexOut {
    @builtin(position) position: vec4<f32>,
    @location(0) uv: vec2<f32>,
    @location(1) color: vec4<f32>,
};

@vertex
fn vs_main(
    @builtin(vertex_index) vertex_index: u32,
    @location(0) rect: vec4<f32>,
    @location(1) uv_rect: vec4<f32>,
    @location(2) color: vec4<f32>,
) -> VertexOut {
    var corners = array<vec2<f32>, 4>(
        vec2<f32>(0.0, 0.0),
        vec2<f32>(1.0, 0.0),
        vec2<f32>(0.0, 1.0),
        vec2<f32>(1.0, 1.0),
    );
    let corner = corners[vertex_index];
    let px = vec2<f32>(rect.x + corner.x * rect.z, rect.y + corner.y * rect.w)
        - frame.content_offset;
    let ndc = vec2<f32>(px.x / frame.logical.x * 2.0 - 1.0, 1.0 - px.y / frame.logical.y * 2.0);
    var out: VertexOut;
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.uv = vec2<f32>(
        uv_rect.x + corner.x * (uv_rect.z - uv_rect.x),
        uv_rect.y + corner.y * (uv_rect.w - uv_rect.y),
    );
    out.color = color;
    return out;
}

@fragment
fn fs_main(in: VertexOut) -> @location(0) vec4<f32> {
    let coverage = textureSample(atlas, atlas_sampler, in.uv).r;
    if (coverage <= 0.0) {
        discard;
    }
    return vec4<f32>(in.color.rgb * coverage, in.color.a * coverage);
}
