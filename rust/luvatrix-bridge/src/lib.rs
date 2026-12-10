//! `luvatrix_core._runtime_bridge` — the PyO3 transition bridge (RUST-07).
//!
//! Exposes the Rust runtime (`luvatrix-runtime`) to Python behind the
//! opt-in `--render rust` path, mirroring how `luvatrix-matrix` builds and
//! loads (`setuptools-rust` under `LUVATRIX_BUILD_RUST`, loaded lazily by
//! the scene target). Every Python-passed buffer is validated (bounds,
//! contiguity — the same rules as `luvatrix-matrix`); no GIL-unsound
//! sharing; scene v0 documents arrive as canonical JSON text emitted by
//! `luvatrix_core.core.scene_format`.
//!
//! Red stage: every method is a stub that raises `NotImplementedError`
//! so the stage A tests fail for the expected reason (RUST-07 test-first).

use pyo3::exceptions::PyNotImplementedError;
use pyo3::prelude::*;

const STUB_MESSAGE: &str = "luvatrix-bridge stub (RUST-07 red; implementation lands in the green commit)";

fn stub_error<T>() -> PyResult<T> {
    Err(PyNotImplementedError::new_err(STUB_MESSAGE))
}

/// Headless scene renderer: scene v0 JSON in, RGBA frames out.
#[pyclass(module = "luvatrix_core._runtime_bridge")]
struct SceneRenderer {
    _private: (),
}

#[pymethods]
impl SceneRenderer {
    #[new]
    #[pyo3(signature = (width, height))]
    fn new(width: u32, height: u32) -> PyResult<SceneRenderer> {
        let _ = (width, height);
        stub_error()
    }

    /// Present a canonical scene v0 JSON document (render + retain).
    #[pyo3(signature = (document_json))]
    fn present_document(&mut self, document_json: &str) -> PyResult<()> {
        let _ = document_json;
        stub_error()
    }

    /// Transform-only revision: re-render the retained batch under a new
    /// content offset without rebuilding geometry.
    #[pyo3(signature = (x, y))]
    fn set_content_offset(&mut self, x: f64, y: f64) -> PyResult<()> {
        let _ = (x, y);
        stub_error()
    }

    /// Read the presented frame back as tight RGBA bytes.
    fn frame_rgba<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, pyo3::types::PyBytes>> {
        let _ = py;
        stub_error()
    }

    /// Read the presented frame into a caller-owned writable C-contiguous
    /// u8 buffer of exactly width * height * 4 bytes.
    fn frame_rgba_into(&mut self, destination: &Bound<'_, pyo3::types::PyAny>) -> PyResult<()> {
        let _ = destination;
        stub_error()
    }

    /// FNV-1a 64 checksum of the presented frame.
    fn checksum(&mut self) -> PyResult<u64> {
        stub_error()
    }

    /// The retained batch's geometry digest; equal across transform-only
    /// revisions.
    fn geometry_digest(&mut self) -> PyResult<u64> {
        stub_error()
    }

    /// The adapter this renderer runs on.
    fn adapter_name(&mut self) -> PyResult<String> {
        stub_error()
    }

    /// Insert or replace one asset payload under `image_id` (opaque id,
    /// FNV-1a content hash computed on insert).
    #[pyo3(signature = (image_id, width, height, rgba))]
    fn set_asset(
        &mut self,
        image_id: &str,
        width: u32,
        height: u32,
        rgba: &Bound<'_, pyo3::types::PyAny>,
    ) -> PyResult<()> {
        let _ = (image_id, width, height, rgba);
        stub_error()
    }

    /// Configure the font library from `LUVATRIX_FONT_DIRS` (the
    /// `font_fallback.py` policy path).
    fn configure_fonts_from_env(&mut self) -> PyResult<()> {
        stub_error()
    }

    /// Register one app-embedded font by bytes (the FFL boundary path).
    #[pyo3(signature = (name, bytes))]
    fn add_font_bytes(&mut self, name: &str, bytes: &Bound<'_, pyo3::types::PyAny>) -> PyResult<()> {
        let _ = (name, bytes);
        stub_error()
    }
}

#[pymodule(gil_used = false)]
fn _runtime_bridge(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SceneRenderer>()?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
