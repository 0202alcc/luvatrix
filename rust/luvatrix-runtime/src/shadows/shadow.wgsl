// Shadow shaders: silhouette SDF, separable gaussian blur, and the final
// tinted draw. All three target an R8Unorm silhouette texture except the
// draw pass, which targets the frame's output format.
//
// The gaussian matches scene_rasterizer.py's _gaussian_blur_mask: a
// discrete kernel exp(-i^2 / (2 sigma^2)) spanning ceil(3 * sigma) taps per
// side, normalized over the FULL kernel, with zero-padding at the patch
// edges reproduced by skipping out-of-bounds taps (np.convolve "same").

// ---------------------------------------------------------------------------
// Silhouette pass: the spread-grown rounded box as signed-distance coverage.
// ---------------------------------------------------------------------------

struct SilhouetteOut {
    @builtin(position) position: vec4<f32>,
    @location(0) px: vec2<f32>,
    @location(1) center: vec2<f32>,
    @location(2) half_size: vec2<f32>,
    @location(3) radius: f32,
}

@vertex
fn silhouette_vs_main(
    @builtin(vertex_index) vertex_index: u32,
    @location(0) rect: vec4<f32>,
    @location(1) size: vec4<f32>,
) -> SilhouetteOut {
    var corners = array<vec2<f32>, 4>(
        vec2<f32>(0.0, 0.0),
        vec2<f32>(1.0, 0.0),
        vec2<f32>(0.0, 1.0),
        vec2<f32>(1.0, 1.0),
    );
    let corner = corners[vertex_index];
    let px = rect.xy + corner * rect.zw;
    let ndc = vec2<f32>(
        px.x / size.y * 2.0 - 1.0,
        1.0 - px.y / size.z * 2.0,
    );
    var out: SilhouetteOut;
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.px = px;
    out.center = rect.xy + rect.zw * 0.5;
    out.half_size = rect.zw * 0.5;
    out.radius = size.x;
    return out;
}

fn rounded_rect_sdf(offset: vec2<f32>, half_size: vec2<f32>, radius: f32) -> f32 {
    let clamped_radius = clamp(radius, 0.0, min(half_size.x, half_size.y));
    // The exact rounded-box SDF (Inigo Quilez): distance to the box with
    // rounded corners at full size, negative inside. (Note: dropping the
    // `- r` term silently renders the rect inset by the radius with square
    // corners instead.)
    let q = abs(offset) - half_size + clamped_radius;
    let outside = length(max(q, vec2<f32>(0.0, 0.0)));
    let inside = min(max(q.x, q.y), 0.0);
    return outside + inside - clamped_radius;
}

@fragment
fn silhouette_fs_main(in: SilhouetteOut) -> @location(0) vec4<f32> {
    let distance_px = rounded_rect_sdf(in.px - in.center, in.half_size, in.radius);
    let width = fwidth(distance_px) + 0.000001;
    let coverage = clamp(0.5 - distance_px / width, 0.0, 1.0);
    return vec4<f32>(coverage, 0.0, 0.0, 0.0);
}

// ---------------------------------------------------------------------------
// Blur pass: fullscreen quad, separable gaussian over the R8 field.
// ---------------------------------------------------------------------------

struct BlurParams {
    sigma: f32,
    taps: f32,
    dir: vec2<f32>,
    texel: vec2<f32>,
    // 16-byte alignment padding: the GL/WebGL2 lane requires uniform
    // binding sizes to be a multiple of 16 (24 -> 32). Field offsets and
    // the blur math are unchanged.
    padding: vec2<f32>,
}

@group(0) @binding(0) var blur_src: texture_2d<f32>;
@group(0) @binding(1) var blur_samp: sampler;
@group(0) @binding(2) var<uniform> params: BlurParams;

struct BlurOut {
    @builtin(position) position: vec4<f32>,
    @location(0) uv: vec2<f32>,
}

@vertex
fn blur_vs_main(@builtin(vertex_index) vertex_index: u32) -> BlurOut {
    var corners = array<vec2<f32>, 4>(
        vec2<f32>(0.0, 0.0),
        vec2<f32>(1.0, 0.0),
        vec2<f32>(0.0, 1.0),
        vec2<f32>(1.0, 1.0),
    );
    let uv = corners[vertex_index];
    var out: BlurOut;
    out.position = vec4<f32>(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0, 0.0, 1.0);
    out.uv = uv;
    return out;
}

@fragment
fn blur_fs_main(in: BlurOut) -> @location(0) vec4<f32> {
    let radius = i32(params.taps);
    let two_sigma_sq = 2.0 * params.sigma * params.sigma;
    var total = 0.0;
    var sum = 0.0;
    for (var i = -radius; i <= radius; i = i + 1) {
        let weight = exp(-f32(i * i) / two_sigma_sq);
        total += weight;
        let uv = in.uv + params.dir * params.texel * f32(i);
        // Zero-padding beyond the patch edges, like np.convolve "same".
        // Uniform control flow only: WebGPU validation rejects
        // textureSample inside data-dependent branches, so the sample is
        // unconditional and out-of-bounds taps are zeroed arithmetically
        // (identical output to the guarded form — the address mode clamps
        // the sample, the select discards it).
        let inside = uv.x >= 0.0 && uv.x < 1.0 && uv.y >= 0.0 && uv.y < 1.0;
        let sample = textureSample(blur_src, blur_samp, uv).r;
        sum += select(0.0, sample, inside) * weight;
    }
    return vec4<f32>(sum / total, 0.0, 0.0, 0.0);
}

// ---------------------------------------------------------------------------
// Draw pass: the blurred silhouette tinted with the shadow color, blended
// premultiplied over the frame.
// ---------------------------------------------------------------------------

struct FrameUniform {
    logical: vec2<f32>,
    content_offset: vec2<f32>,
}

@group(0) @binding(0) var<uniform> frame: FrameUniform;
@group(1) @binding(0) var shadow_tex: texture_2d<f32>;
@group(1) @binding(1) var shadow_samp: sampler;

struct ShadowOut {
    @builtin(position) position: vec4<f32>,
    @location(0) uv: vec2<f32>,
    @location(1) color: vec4<f32>,
}

@vertex
fn shadow_vs_main(
    @builtin(vertex_index) vertex_index: u32,
    @location(0) rect: vec4<f32>,
    @location(1) tint: vec4<f32>,
) -> ShadowOut {
    var corners = array<vec2<f32>, 4>(
        vec2<f32>(0.0, 0.0),
        vec2<f32>(1.0, 0.0),
        vec2<f32>(0.0, 1.0),
        vec2<f32>(1.0, 1.0),
    );
    let corner = corners[vertex_index];
    let px = rect.xy + corner * rect.zw - frame.content_offset;
    let ndc = vec2<f32>(
        px.x / frame.logical.x * 2.0 - 1.0,
        1.0 - px.y / frame.logical.y * 2.0,
    );
    var out: ShadowOut;
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.uv = corner;
    out.color = tint;
    return out;
}

@fragment
fn shadow_fs_main(in: ShadowOut) -> @location(0) vec4<f32> {
    let field = textureSample(shadow_tex, shadow_samp, in.uv).r;
    let alpha = field * in.color.a;
    return vec4<f32>(in.color.rgb * alpha, alpha);
}
