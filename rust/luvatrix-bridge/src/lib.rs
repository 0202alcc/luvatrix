//! `luvatrix_core._runtime_bridge` — the PyO3 transition bridge (RUST-07).
//!
//! Exposes the Rust runtime (`luvatrix-runtime`) to Python behind the
//! opt-in `--render rust` path, mirroring how `luvatrix-matrix` builds and
//! loads (`setuptools-rust` under `LUVATRIX_BUILD_RUST`, loaded lazily by
//! the scene target). Scene v0 documents arrive as canonical JSON text
//! emitted by `luvatrix_core.core.scene_format`; frames come back either
//! as fresh bytes (`frame_rgba`) or written into a caller-owned buffer
//! (`frame_rgba_into`) — both validated for bounds and contiguity with the
//! same rules `luvatrix-matrix` applies.
//!
//! Security posture (stage F): every Python-passed buffer is checked
//! (writable/C-contiguous for destinations, C-contiguous for sources,
//! exact byte counts for both) before any unsafe slice is taken; asset ids
//! go through the runtime's fail-closed validation (no path separators,
//! no `..`, no traversal into the filesystem — bytes live in the table);
//! no GIL-unsound sharing (all shared state lives in `#[pyclass]` whose
//! methods take `&mut self`); no networking, no filesystem access beyond
//! the explicitly configured font directories (the FFL boundary).

use pyo3::buffer::PyBuffer;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyModule};
use std::path::PathBuf;

use luvatrix_runtime::error::RenderError;
use luvatrix_runtime::headless::HeadlessRenderer;
use luvatrix_runtime::images::AssetTable;
use luvatrix_runtime::text::FontLibrary;
use luvatrix_scene::error::SceneError;
use luvatrix_scene::SceneDocument;

/// Scene-level failures (bad JSON, unsupported nodes, missing assets,
/// payload bound violations) are caller errors: `ValueError`.
fn scene_error(err: RenderError) -> PyErr {
    match err {
        RenderError::NoAdapter(_) | RenderError::Wgpu(_) => {
            PyRuntimeError::new_err(err.to_string())
        }
        _ => PyValueError::new_err(err.to_string()),
    }
}

fn parse_error(err: SceneError) -> PyErr {
    PyValueError::new_err(err.to_string())
}

/// A readable, C-contiguous u8 buffer (any length).
fn readable_u8(obj: &Bound<'_, PyAny>, label: &str) -> PyResult<(PyBuffer<u8>, usize)> {
    let buf = PyBuffer::<u8>::get(obj)
        .map_err(|_| PyValueError::new_err(format!("{label} must expose the buffer protocol")))?;
    if !buf.is_c_contiguous() {
        return Err(PyValueError::new_err(format!(
            "{label} must be C-contiguous"
        )));
    }
    let len = buf.item_count();
    Ok((buf, len))
}

/// A readable, C-contiguous u8 buffer (any length), copied out.
fn readable_any_u8(obj: &Bound<'_, PyAny>, label: &str) -> PyResult<Vec<u8>> {
    let (buf, len) = readable_u8(obj, label)?;
    let ptr = buf.buf_ptr() as *const u8;
    // SAFETY: `buf` (the PyBuffer guard) is alive for this whole scope, the
    // buffer is C-contiguous, and `len` is its verified item count.
    let slice = unsafe { std::slice::from_raw_parts(ptr, len) };
    Ok(slice.to_vec())
}

/// A readable, C-contiguous u8 buffer of exactly `expected` bytes.
fn readable_exact_u8(obj: &Bound<'_, PyAny>, expected: usize, label: &str) -> PyResult<Vec<u8>> {
    let (_, len) = readable_u8(obj, label)?;
    if len != expected {
        return Err(PyValueError::new_err(format!(
            "{label} length mismatch: {len} != {expected}"
        )));
    }
    readable_any_u8(obj, label)
}

/// Headless scene renderer: scene v0 JSON in, RGBA frames out.
#[pyclass(module = "luvatrix_core._runtime_bridge")]
struct SceneRenderer {
    renderer: HeadlessRenderer,
    width: u32,
    height: u32,
    font_dirs: Vec<PathBuf>,
    embedded_fonts: Vec<(String, Vec<u8>)>,
}

impl SceneRenderer {
    /// Rebuild the font library from the registered sources and hand it
    /// to the renderer (font config changes are rare; the atlas reset on
    /// `set_font_library` is the accepted cost).
    fn apply_fonts(&mut self) {
        let mut library = FontLibrary::from_dirs(&self.font_dirs);
        for (name, bytes) in &self.embedded_fonts {
            library.add_font_bytes(name, bytes.clone());
        }
        self.renderer.set_font_library(library);
    }
}

#[pymethods]
impl SceneRenderer {
    #[new]
    #[pyo3(signature = (width, height))]
    fn new(width: u32, height: u32) -> PyResult<SceneRenderer> {
        if width == 0 || height == 0 {
            return Err(PyValueError::new_err(
                "renderer width and height must be > 0",
            ));
        }
        let renderer = HeadlessRenderer::new(width, height).map_err(scene_error)?;
        Ok(SceneRenderer {
            renderer,
            width,
            height,
            font_dirs: Vec::new(),
            embedded_fonts: Vec::new(),
        })
    }

    /// Present a canonical scene v0 JSON document (render + retain the
    /// batch for transform-only revisions).
    #[pyo3(signature = (document_json))]
    fn present_document(&mut self, document_json: &str) -> PyResult<()> {
        let document = SceneDocument::from_json_str(document_json).map_err(parse_error)?;
        self.renderer.present(&document).map_err(scene_error)
    }

    /// Transform-only revision: re-render the retained batch under a new
    /// content offset without rebuilding any geometry.
    #[pyo3(signature = (x, y))]
    fn set_content_offset(&mut self, x: f64, y: f64) -> PyResult<()> {
        self.renderer.set_content_offset(x, y).map_err(scene_error)
    }

    /// Read the presented frame back as tight RGBA bytes
    /// (`width * height * 4`, rows unpacked from padded copies).
    fn frame_rgba<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let frame = self.renderer.frame_rgba().map_err(scene_error)?;
        Ok(PyBytes::new(py, &frame))
    }

    /// Read the presented frame into a caller-owned writable,
    /// C-contiguous u8 buffer of exactly `width * height * 4` bytes.
    fn frame_rgba_into(&mut self, destination: &Bound<'_, PyAny>) -> PyResult<()> {
        let buf = PyBuffer::<u8>::get(destination)
            .map_err(|_| PyValueError::new_err("destination must expose the buffer protocol"))?;
        if buf.readonly() {
            return Err(PyValueError::new_err("destination buffer must be writable"));
        }
        if !buf.is_c_contiguous() {
            return Err(PyValueError::new_err(
                "destination buffer must be C-contiguous",
            ));
        }
        let expected = (self.width as usize) * (self.height as usize) * 4;
        let len = buf.item_count();
        if len != expected {
            return Err(PyValueError::new_err(format!(
                "destination buffer length mismatch: {len} != {expected}"
            )));
        }
        let frame = self.renderer.frame_rgba().map_err(scene_error)?;
        let ptr = buf.buf_ptr() as *mut u8;
        // SAFETY: `buf` (the PyBuffer guard) is alive for this whole scope,
        // the buffer is writable and C-contiguous, and both spans are the
        // verified byte count.
        let slice = unsafe { std::slice::from_raw_parts_mut(ptr, len) };
        slice.copy_from_slice(&frame);
        Ok(())
    }

    /// FNV-1a 64 checksum of the presented frame.
    fn checksum(&mut self) -> PyResult<u64> {
        self.renderer.checksum().map_err(scene_error)
    }

    /// The retained batch's geometry digest; equal across transform-only
    /// revisions.
    fn geometry_digest(&mut self) -> PyResult<u64> {
        self.renderer.geometry_digest().map_err(scene_error)
    }

    /// The adapter this renderer runs on (reported for gate evidence).
    fn adapter_name(&mut self) -> PyResult<String> {
        Ok(self.renderer.adapter_name().to_string())
    }

    /// Whether this runtime build draws Figma strokes on shape nodes —
    /// the capability the parity gate's conditional stroke substitution
    /// probes (older builds without the method report no support).
    fn supports_stroke_shapes(&mut self) -> PyResult<bool> {
        Ok(luvatrix_runtime::STROKE_SHAPES_SUPPORTED)
    }

    /// Insert or replace one asset payload under `image_id` (opaque id,
    /// FNV-1a content hash computed on insert; bytes never touch the
    /// filesystem).
    #[pyo3(signature = (image_id, width, height, rgba))]
    fn set_asset(
        &mut self,
        image_id: &str,
        width: u32,
        height: u32,
        rgba: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if width == 0 || height == 0 {
            return Err(PyValueError::new_err("asset width and height must be > 0"));
        }
        let expected = (width as usize) * (height as usize) * 4;
        let bytes = readable_exact_u8(rgba, expected, "asset rgba payload")?;
        self.renderer
            .insert_asset(image_id, width, height, bytes)
            .map_err(scene_error)?;
        Ok(())
    }

    /// Drop every asset from the live table (whole-table replacement with
    /// an empty table — the table has no eviction, so the target's churn
    /// path uses this between generations). The GPU texture LRU keys by
    /// content hash, so a re-inserted identical payload stays warm.
    fn clear_assets(&mut self) -> PyResult<()> {
        self.renderer.set_asset_table(AssetTable::new());
        Ok(())
    }

    /// Configure the font library from `LUVATRIX_FONT_DIRS` (the
    /// `font_fallback.py` policy path).
    fn configure_fonts_from_env(&mut self) -> PyResult<()> {
        self.font_dirs = env_font_dirs();
        self.apply_fonts();
        Ok(())
    }

    /// Register one app-embedded font by bytes (the FFL boundary path).
    #[pyo3(signature = (name, bytes))]
    fn add_font_bytes(&mut self, name: &str, bytes: &Bound<'_, PyAny>) -> PyResult<()> {
        if name.is_empty() {
            return Err(PyValueError::new_err("font name must be non-empty"));
        }
        let payload = readable_any_u8(bytes, "font bytes")?;
        self.embedded_fonts.push((name.to_string(), payload));
        self.apply_fonts();
        Ok(())
    }
}

fn env_font_dirs() -> Vec<PathBuf> {
    let raw = std::env::var("LUVATRIX_FONT_DIRS").unwrap_or_default();
    std::env::split_paths(&raw)
        .filter(|dir| !dir.as_os_str().is_empty())
        .collect()
}

#[pymodule(gil_used = false)]
fn _runtime_bridge(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SceneRenderer>()?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
