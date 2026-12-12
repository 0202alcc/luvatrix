// Image quad shader: one textured quad per instance. Rotation and the
// CPU-rasterizer paste anchor are baked into the destination corners by
// transform::Rotation at batch build, so the vertex stage is a plain
// corner mapper; content offset applies here as the frame transform.
//
// Group 0: the shared frame uniform (logical size + content offset).
// Group 1: the quad's texture and linear sampler.
// Instance layout (48 bytes): p0.xy p1.xy | p2.xy p3.xy | opacity pad pad pad.
// Corner order follows the source rect: p0 top-left, p1 top-right,
// p2 bottom-right, p3 bottom-left; the strip visits them in the order
// p0, p1, p3, p2 with matching uv.

struct FrameUniform {
    logical: vec2<f32>,
    content_offset: vec2<f32>,
}

@group(0) @binding(0) var<uniform> frame: FrameUniform;
@group(1) @binding(0) var tex: texture_2d<f32>;
@group(1) @binding(1) var samp: sampler;

struct ImageVertexOut {
    @builtin(position) position: vec4<f32>,
    @location(0) uv: vec2<f32>,
    @location(1) opacity: f32,
}

@vertex
fn image_vs_main(
    @builtin(vertex_index) vertex_index: u32,
    @location(0) corners01: vec4<f32>,
    @location(1) corners23: vec4<f32>,
    @location(2) attrs: vec4<f32>,
) -> ImageVertexOut {
    var points = array<vec2<f32>, 4>(
        corners01.xy,
        corners01.zw,
        corners23.zw,
        corners23.xy,
    );
    var uvs = array<vec2<f32>, 4>(
        vec2<f32>(0.0, 0.0),
        vec2<f32>(1.0, 0.0),
        vec2<f32>(0.0, 1.0),
        vec2<f32>(1.0, 1.0),
    );
    let px = points[vertex_index] - frame.content_offset;
    let ndc = vec2<f32>(
        px.x / frame.logical.x * 2.0 - 1.0,
        1.0 - px.y / frame.logical.y * 2.0,
    );
    var out: ImageVertexOut;
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.uv = uvs[vertex_index];
    out.opacity = attrs.x;
    return out;
}

@fragment
fn image_fs_main(in: ImageVertexOut) -> @location(0) vec4<f32> {
    let texel = textureSample(tex, samp, in.uv);
    // Straight-alpha payload over the backdrop: premultiply for the
    // One / OneMinusSrcAlpha blend, opacity multiplying the sampled alpha.
    let alpha = texel.a * in.opacity;
    return vec4<f32>(texel.rgb * alpha, alpha);
}
