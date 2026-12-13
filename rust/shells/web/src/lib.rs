//! `luvatrix-web` — the wasm-bindgen shell for the Luvatrix runtime
//! (RUST-12, milestone M4).
//!
//! The same `luvatrix-runtime` headless renderer that draws on Metal and
//! lavapipe compiles for `wasm32-unknown-unknown` and renders inside the
//! browser: scene v0 JSON in, RGBA frames out. The D6 fallback chain
//! picks the backend — WebGPU first (`wgpu::Backends::BROWSER_WEBGPU`),
//! then WebGL2 (`wgpu::Backends::GL`, which needs a canvas-backed surface
//! to create the webgl2 context the adapter enumerates against). The
//! existing Canvas2D JS renderer stays as the browser-side last resort
//! — this shell never implements that lane; it only names it
//! (`BACKEND_CANVAS2D`) so the glue can fall back honestly.
//!
//! Bounded by construction: scene documents parse through the same
//! validated serde schema as every other target, and asset payloads
//! enter through `HeadlessRenderer::insert_asset` — the runtime's
//! bounded (64 MiB) asset table, the same bound the PyO3 bridge
//! enforces. No network access from here (fetch is the glue's job,
//! same-origin and byte-capped), no unsafe code, no secrets.

use luvatrix_runtime::{fnv1a64, text::FontLibrary, HeadlessRenderer};
use luvatrix_scene::SceneDocument;
use wasm_bindgen::prelude::*;

/// D6 fallback lane 1: WebGPU.
pub const BACKEND_WEBGPU: &str = "webgpu";
/// D6 fallback lane 2: WebGL2.
pub const BACKEND_WEBGL2: &str = "webgl2";
/// D6 last resort: the existing Canvas2D JS renderer (never this shell).
pub const BACKEND_CANVAS2D: &str = "canvas2d";

fn new_instance(backends: wgpu::Backends) -> wgpu::Instance {
    let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
    descriptor.backends = backends;
    // wgpu#4589: WebGL2's GL fences never signal (clientWaitSync is not
    // available there), so pending submissions never retire and map
    // callbacks never fire — the documented WebGL option short-circuits
    // fences to auto-finish. Honest for the GL lane: its submissions
    // execute synchronously at submit time, so the data is already there.
    if backends == wgpu::Backends::GL {
        descriptor.backend_options.gl.fence_behavior = wgpu::GlFenceBehavior::AutoFinish;
    }
    wgpu::Instance::new(descriptor)
}

fn document_canvas() -> Option<web_sys::HtmlCanvasElement> {
    let window = web_sys::window()?;
    let document = window.document()?;
    let element: web_sys::Element = document.create_element("canvas").ok()?;
    element.dyn_into::<web_sys::HtmlCanvasElement>().ok()
}

fn canvas_supports_webgl2() -> bool {
    let Some(canvas) = document_canvas() else {
        return false;
    };
    canvas
        .get_context("webgl2")
        .map(|context| context.is_some())
        .unwrap_or(false)
}

fn browser_has_webgpu() -> bool {
    let Some(window) = web_sys::window() else {
        return false;
    };
    let navigator: wasm_bindgen::JsValue = window.navigator().into();
    js_sys::Reflect::has(&navigator, &wasm_bindgen::JsValue::from_str("gpu")).unwrap_or(false)
}

/// Report the best backend this browser can give the wasm runtime:
/// `"webgpu"` when `navigator.gpu` exists, `"webgl2"` when a probe canvas
/// gets a `webgl2` context, `"canvas2d"` when neither — the signal for
/// the glue to stay on the existing JS renderer.
#[wasm_bindgen]
pub fn detect_backend() -> String {
    if browser_has_webgpu() {
        return BACKEND_WEBGPU.to_string();
    }
    if canvas_supports_webgl2() {
        return BACKEND_WEBGL2.to_string();
    }
    BACKEND_CANVAS2D.to_string()
}

/// Whether this wasm runtime build draws Figma strokes on shape nodes.
/// The Python gate probes the built bundle's wasm exports for this
/// symbol to decide between comparing drawn strokes and the fail-closed
/// zeroing substitution against older bundles (export absent = no
/// support).
#[wasm_bindgen]
pub fn supports_strokes() -> bool {
    luvatrix_runtime::STROKE_SHAPES_SUPPORTED
}

/// A connected wasm scene runtime on one D6 lane.
///
/// The renderer is sized at construction (the same fixed-size contract
/// as every `HeadlessRenderer` consumer); the WebGL2 lane keeps its
/// canvas + surface alive for as long as the runtime, because the wgpu
/// GL adapter enumerates against that surface's context.
#[wasm_bindgen]
pub struct SceneRuntime {
    renderer: HeadlessRenderer,
    backend: String,
    fonts: Vec<(String, Vec<u8>)>,
    #[allow(dead_code)]
    surface: Option<wgpu::Surface<'static>>,
    #[allow(dead_code)]
    canvas: Option<web_sys::HtmlCanvasElement>,
}

#[wasm_bindgen]
impl SceneRuntime {
    /// Connect on the named D6 lane. Fails closed with an actionable
    /// message when the lane cannot run — the caller (the glue) decides
    /// whether to try the next lane or fall back to the Canvas2D JS
    /// renderer.
    pub async fn connect(
        backend: String,
        width: u32,
        height: u32,
    ) -> Result<SceneRuntime, JsValue> {
        let backends = match backend.as_str() {
            BACKEND_WEBGPU => wgpu::Backends::BROWSER_WEBGPU,
            BACKEND_WEBGL2 => {
                if !canvas_supports_webgl2() {
                    return Err(JsValue::from_str(
                        "webgl2 is unavailable; fall back per D6 (the existing Canvas2D JS \
                         renderer stays the last resort)",
                    ));
                }
                wgpu::Backends::GL
            }
            other => {
                return Err(JsValue::from_str(&format!(
                    "unknown backend `{other}`: expected '{BACKEND_WEBGPU}', \
                     '{BACKEND_WEBGL2}', or '{BACKEND_CANVAS2D}' (the last-resort JS lane)"
                )));
            }
        };

        let instance = new_instance(backends);
        let (surface, canvas) = if backends == wgpu::Backends::GL {
            let surface_canvas = document_canvas().ok_or_else(|| {
                JsValue::from_str("the webgl2 lane needs a canvas-capable document")
            })?;
            let created = instance
                .create_surface(wgpu::SurfaceTarget::Canvas(surface_canvas.clone()))
                .map_err(|err| JsValue::from_str(&format!("webgl2 surface: {err}")))?;
            (Some(created), Some(surface_canvas))
        } else {
            (None, None)
        };
        let renderer = HeadlessRenderer::connect_wasm(width, height, &instance, surface.as_ref())
            .await
            .map_err(|err| JsValue::from_str(&format!("wasm renderer connect: {err}")))?;
        if let Some(recorded) = luvatrix_runtime::take_wasm_uncaptured_error() {
            return Err(JsValue::from_str(&format!(
                "wgpu device error during connect: {recorded}"
            )));
        }
        Ok(SceneRuntime {
            renderer,
            backend,
            fonts: Vec::new(),
            surface,
            canvas,
        })
    }

    /// The connected D6 lane (`"webgpu"` / `"webgl2"`).
    pub fn backend(&self) -> String {
        self.backend.clone()
    }

    /// The adapter name, for gate evidence. The WebGPU backend does not
    /// always name its browser adapter — the lane itself substitutes a
    /// truthful marker so evidence never comes back empty.
    pub fn adapter_name(&self) -> String {
        let name = self.renderer.adapter_name().to_string();
        if name.is_empty() {
            format!("{} (browser adapter unnamed)", self.backend)
        } else {
            name
        }
    }

    /// Register one app-embedded font by bytes (name keyed by the same
    /// policy as font file names — the FFL boundary: nothing is scanned
    /// implicitly, there is no system font fallback in the browser).
    ///
    /// Fonts ACCUMULATE like the bridge's font sources: every call
    /// rebuilds the library from all registered sources, because the
    /// fallback chain policy needs the full set to pick per family and
    /// weight — replacing the library per registration would leave only
    /// the last font resolvable.
    pub fn add_font_bytes(&mut self, name: String, bytes: Vec<u8>) -> Result<(), JsValue> {
        if name.is_empty() {
            return Err(JsValue::from_str("font name must be non-empty"));
        }
        self.fonts.retain(|(registered, _)| registered != &name);
        self.fonts.push((name, bytes));
        self.apply_fonts();
        Ok(())
    }

    /// Rebuild the font library from every registered source and hand it
    /// to the renderer (the bridge's `apply_fonts` contract; the atlas
    /// reset on `set_font_library` is the accepted rare-change cost).
    fn apply_fonts(&mut self) {
        let mut library = FontLibrary::empty();
        for (name, bytes) in &self.fonts {
            library.add_font_bytes(name, bytes.clone());
        }
        self.renderer.set_font_library(library);
    }

    /// Insert or replace one asset payload (RGBA bytes) — the bounded
    /// per-frame path the PyO3 bridge uses. Fails closed when the 64 MiB
    /// table bound is exceeded. Returns the FNV-1a content hash as 16
    /// hex chars (the id -> hash -> bytes contract).
    pub fn insert_asset(
        &mut self,
        image_id: String,
        width: u32,
        height: u32,
        rgba: Vec<u8>,
    ) -> Result<String, JsValue> {
        let hash = self
            .renderer
            .insert_asset(&image_id, width, height, rgba)
            .map_err(|err| JsValue::from_str(&format!("asset insert: {err}")))?;
        Ok(format!("{hash:016x}"))
    }

    /// Present a scene v0 document (canonical JSON, the same text the
    /// Python emitters produce). Fails closed with actionable text on
    /// schema violations — the same validated serde path as every other
    /// target.
    pub async fn present_scene(&mut self, document_json: String) -> Result<(), JsValue> {
        let document: SceneDocument = serde_json::from_str(&document_json)
            .map_err(|err| JsValue::from_str(&format!("invalid scene document: {err}")))?;
        self.renderer
            .present(&document)
            .map_err(|err| JsValue::from_str(&format!("scene present: {err}")))?;
        if let Some(recorded) = luvatrix_runtime::take_wasm_uncaptured_error() {
            return Err(JsValue::from_str(&format!(
                "wgpu device error during present: {recorded}"
            )));
        }
        Ok(())
    }

    /// Read the presented frame back as tight RGBA bytes. Drives the
    /// browser event loop (the wasm readback twin of `frame_rgba`).
    pub async fn read_rgba(&mut self) -> Result<Vec<u8>, JsValue> {
        let rgba = self
            .renderer
            .frame_rgba_wasm()
            .await
            .map_err(|err| JsValue::from_str(&format!("frame readback: {err}")))?;
        if let Some(recorded) = luvatrix_runtime::take_wasm_uncaptured_error() {
            return Err(JsValue::from_str(&format!(
                "wgpu device error during readback: {recorded}"
            )));
        }
        Ok(rgba)
    }

    /// FNV-1a checksum of a rendered frame's bytes (the stage A golden
    /// gate metric), as 16 hex chars.
    #[wasm_bindgen(js_name = fnv1a64Bytes)]
    pub fn fnv1a64_bytes(bytes: Vec<u8>) -> String {
        format!("{:016x}", fnv1a64(&bytes))
    }
}
