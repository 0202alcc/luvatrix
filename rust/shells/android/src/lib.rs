//! `luvatrix-android` — the Luvatrix Android + Linux Vulkan shell (RUST-11).
//!
//! One runtime, two lanes, one backend contract:
//!
//! - **Android (M3):** cargo-ndk builds this crate for
//!   `aarch64-linux-android` into `libluvatrix_runtime.so`; the Kotlin
//!   shell (`LuvatrixRuntimeLib`/`LuvatrixRuntimeView`) binds it over the
//!   minimal JNI surface in [`jni`]. The Python scene target
//!   (`luvatrix_core/platform/android/scene_target.py`) routes the FULL
//!   scene v0 document to it as binary encoding v1 (resolved D7) instead
//!   of the lossy 5-primitive JSON/LVXS packet — rounded rects, images,
//!   and shadows render on Android for the first time, and text renders
//!   through cosmic-text with app-embedded font bytes (the 5×7 bitmap
//!   font is gone on this path).
//! - **Desktop Linux:** the same runtime over Vulkan — `--render rust`
//!   on Linux drives the same wgpu/Vulkan stack, and this crate's
//!   conformance suite is the headless lane that proves it on lavapipe
//!   (the CI software-Vulkan lane the RUST-03..08 goldens are pinned on).
//!
//! The renderer forces the **Vulkan backend** (Android's GPU API; the
//! Linux lane's asserted backend on lavapipe) — adapter selection never
//! silently falls back to another API on these lanes.
//!
//! The 8,004-line C++ renderer and both legacy encoders (JSON packet +
//! LVXS) are untouched: they retire in this row's follow-up removal PR,
//! never here. Presenters without the new document API keep the legacy
//! packet path byte-identically.
//!
//! Security posture (stage F): the public API takes validated,
//! caller-owned buffers only — exact byte counts for `frame_rgba_into`,
//! opaque asset ids through the runtime's fail-closed table, fonts only
//! via explicit app-embedded bytes (the FFL boundary), no networking, no
//! filesystem access. The JNI layer keeps a handle registry so a stale
//! or double-destroyed handle can never become a dangling-pointer write,
//! and every failure surfaces through `nativeLastError` instead of a
//! silent skip.

pub mod jni;

// The runtime's text module, re-exported: the shell's consumers (and the
// path-included RUST-04 probe-font test module) resolve
// `luvatrix_runtime::text::...` through the shell crate, whose lib target
// owns that name.
pub use luvatrix_rt::text;

use std::sync::Mutex;

use luvatrix_rt::error::RenderError;
use luvatrix_rt::headless::HeadlessRenderer;
use luvatrix_rt::text::{FontLibrary, PresentTextStats};
use luvatrix_scene::error::SceneError;

/// Shell-level failures: scene decoding (caller error) and render-path
/// failures (environment error), both reported to JNI as actionable
/// `nativeLastError` strings.
#[derive(Debug)]
pub enum ShellError {
    Scene(SceneError),
    Render(RenderError),
}

impl std::fmt::Display for ShellError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ShellError::Scene(err) => write!(f, "scene: {err}"),
            ShellError::Render(err) => write!(f, "render: {err}"),
        }
    }
}

impl std::error::Error for ShellError {}

impl From<SceneError> for ShellError {
    fn from(err: SceneError) -> ShellError {
        ShellError::Scene(err)
    }
}

impl From<RenderError> for ShellError {
    fn from(err: RenderError) -> ShellError {
        ShellError::Render(err)
    }
}

struct Inner {
    renderer: HeadlessRenderer,
    fonts: Vec<(String, Vec<u8>)>,
}

/// The Android/Linux Vulkan runtime handle: headless wgpu/Vulkan
/// presentation of binary-encoded scene v0 documents with checksum
/// readback (the M1 parity evidence machinery).
///
/// All methods take `&self` and lock internally: JNI callers may arrive
/// from more than one thread (the Python presenter thread and the
/// Android UI thread), and the lock keeps the surface race-free.
pub struct AndroidRuntime {
    inner: Mutex<Inner>,
    width: u32,
    height: u32,
}

impl AndroidRuntime {
    /// Create a runtime for a fixed pixel size, Vulkan backend only.
    pub fn new(width: u32, height: u32) -> Result<AndroidRuntime, ShellError> {
        let renderer = HeadlessRenderer::new_for_backends(width, height, VULKAN_BACKENDS)?;
        Ok(AndroidRuntime {
            inner: Mutex::new(Inner {
                renderer,
                fonts: Vec::new(),
            }),
            width,
            height,
        })
    }

    /// Present a binary scene encoding v1 payload (the Android wire
    /// format; strict decode + the same semantic validation as JSON).
    pub fn present_document_binary(&self, payload: &[u8]) -> Result<(), ShellError> {
        let document = luvatrix_scene::binary::decode_document(payload)?;
        let mut inner = self.lock();
        inner.renderer.present(&document)?;
        Ok(())
    }

    /// Transform-only revision (retained scroll): re-render the retained
    /// batch under a new content offset without rebuilding geometry.
    pub fn set_content_offset(&self, x: f64, y: f64) -> Result<(), ShellError> {
        self.lock().renderer.set_content_offset(x, y)?;
        Ok(())
    }

    /// Insert or replace one asset payload under `image_id` (the same
    /// fail-closed opaque-id contract as the bridge).
    pub fn insert_asset(
        &self,
        image_id: &str,
        width: u32,
        height: u32,
        rgba: Vec<u8>,
    ) -> Result<(), ShellError> {
        self.lock()
            .renderer
            .insert_asset(image_id, width, height, rgba)?;
        Ok(())
    }

    /// Register one app-embedded font by bytes (the FFL boundary path —
    /// Android hands the runtime bytes from its own assets, never paths).
    pub fn add_font_bytes(&self, name: &str, bytes: Vec<u8>) -> Result<(), ShellError> {
        let mut inner = self.lock();
        inner.fonts.push((name.to_string(), bytes));
        apply_fonts(&mut inner);
        Ok(())
    }

    /// FNV-1a 64 checksum of the presented frame — the parity evidence.
    pub fn checksum(&self) -> Result<u64, ShellError> {
        Ok(self.lock().renderer.checksum()?)
    }

    /// Read the presented frame into a caller-owned buffer of exactly
    /// `width * height * 4` bytes (bounds are validated, never trusted).
    pub fn frame_rgba_into(&self, out: &mut [u8]) -> Result<(), ShellError> {
        let expected = (self.width as usize) * (self.height as usize) * 4;
        if out.len() != expected {
            return Err(ShellError::Render(RenderError::Wgpu(format!(
                "frame readback length mismatch: {} != {expected}",
                out.len()
            ))));
        }
        let frame = self.lock().renderer.frame_rgba()?;
        out.copy_from_slice(&frame);
        Ok(())
    }

    /// The retained batch's geometry digest; equal across transform-only
    /// revisions.
    pub fn geometry_digest(&self) -> Result<u64, ShellError> {
        Ok(self.lock().renderer.geometry_digest()?)
    }

    /// The adapter this runtime runs on (reported for gate evidence).
    pub fn adapter_name(&self) -> String {
        self.lock().renderer.adapter_name().to_string()
    }

    /// The backend family as a lowercase name — the conformance lane
    /// asserts `"vulkan"` (lavapipe on the CI lane, a real GPU driver on
    /// a desktop, Vulkan on Android).
    pub fn adapter_backend_name(&self) -> &'static str {
        match self.lock().renderer.adapter_backend() {
            wgpu::Backend::Vulkan => "vulkan",
            wgpu::Backend::Metal => "metal",
            wgpu::Backend::Dx12 => "dx12",
            wgpu::Backend::Gl => "gl",
            _ => "other",
        }
    }

    /// Text-side stats from the last present (the cosmic-text lane's
    /// evidence: glyphs shaped, draw calls, atlas keys).
    pub fn last_text_stats(&self) -> PresentTextStats {
        self.lock().renderer.last_present_stats()
    }

    /// The runtime's pixel size.
    pub fn size(&self) -> (u32, u32) {
        (self.width, self.height)
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        // A poisoned lock means a prior JNI call panicked mid-render; the
        // runtime is no longer trustworthy, so propagate the poisoning
        // instead of rendering on possibly-corrupt GPU state.
        self.inner
            .lock()
            .expect("luvatrix runtime lock must not be poisoned")
    }
}

fn apply_fonts(inner: &mut Inner) {
    let mut library = FontLibrary::from_dirs(&[]);
    for (name, bytes) in &inner.fonts {
        library.add_font_bytes(name, bytes.clone());
    }
    inner.renderer.set_font_library(library);
}

const VULKAN_BACKENDS: wgpu::Backends = wgpu::Backends::VULKAN;
