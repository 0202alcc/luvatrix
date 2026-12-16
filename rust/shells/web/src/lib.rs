//! `luvatrix-web` — the wasm-bindgen shell for the Luvatrix runtime
//! (RUST-12, milestone M4).
//!
// The ui_state literal is one flat json! object whose key chain grows
// with the shell's published surface; serde_json's macro recurses per
// key, so the crate carries the headroom explicitly.
#![recursion_limit = "1024"]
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
//!
//! Three portable+wasm surfaces: the wasm-only renderer module (D6 lanes,
//! fonts, assets, presents — native builds skip it), the
//! [`PrototypeShell`] prototype-replay surface, and the app-native
//! [`app_interactions::AppInteractions`] interaction layer (Alec's Dec 13
//! port commission) — the latter two compiled on every target so native
//! tests exercise them.

pub mod app_interactions;
pub mod dxf;
pub mod shell;

#[cfg(target_arch = "wasm32")]
pub mod renderer;

#[cfg(target_arch = "wasm32")]
pub use renderer::{detect_backend, SceneRuntime};

pub use shell::{DispatchSummary, FrameInfo, PrototypeShell};

/// D6 fallback lane 1: WebGPU.
pub const BACKEND_WEBGPU: &str = "webgpu";
/// D6 fallback lane 2: WebGL2.
pub const BACKEND_WEBGL2: &str = "webgl2";
/// D6 last resort: the existing Canvas2D JS renderer (never this shell).
pub const BACKEND_CANVAS2D: &str = "canvas2d";
