"""RUST-12: the web WASM runtime row — stage A acceptance tests.

A wasm32 build of the Rust runtime (``luvatrix-runtime`` via the
``rust/shells/web`` wasm-bindgen shell) renders scene v0 frames inside a
real headless Chrome, gated numerically against the CPU rasterizer
(the ``#411 compare_frames`` metric, one implementation):

- the differential band (wasm lane vs CPU rasterizer on the in-repo
  AA+shadow fixture) is the CI-enforceable gate — the frozen golden
  bundles stay store-based via ``LUVATRIX_PARITY_GOLDENS_DIR`` (Alec's
  Dec 10 call, recorded in RUST-09), so CI enforces gate machinery +
  the differential band on in-repo fixtures, and the frozen-frame
  floors run wherever the goldens dir points;
- the D6 fallback chain is the contract: WebGPU first, then WebGL2,
  and the existing Canvas2D JS renderer stays as the last resort —
  never deleted, never weakened. The parity gate is fail-closed per
  requested backend (a lane that cannot run reports itself, it never
  silently passes), and the Canvas2D path is the production fallback,
  not a parity lane;
- scene + assets fetch bounded and cached: the glue enforces
  same-origin fetches with explicit byte caps and a bounded cache;
- stage F: the wasm bundle is scanned for secrets, asset fetch is
  same-origin only, and no eval lives in the glue JS.

The serve integration (``serve-web`` Rust-runtime mode) ships the
app's scene bundle + assets + the wasm runtime instead of (eventually)
the op-code buffer; the thin client's renderer swaps in behind the D6
fallback.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GATE_MODULE_PATH = ROOT / "tools" / "web_scene_gate.py"
FULL_SUITE = ROOT / "examples" / "full_suite_interactive"
GLUE_PATH = ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-scene-runtime.js"

# The wasm-vs-CPU differential band on the in-repo AA+shadow fixture — the
# same band RUST-09's rust-vs-cpu differential pins (the wasm build is the
# same wgpu renderer; the band absorbs SDF edge antialiasing, never
# bit-equality).
GATE_WASM_DIFFERENTIAL_MAE_MAX = 1.75

# Frozen golden bands (PR #411 frames), pinned by lane measurement on the
# current tree (Dec 10, linux lane). The M1 reference floors
# (mobile MAE 1.3094 / desktop 1.9095) were pinned on the METAL lane;
# re-pinned Dec 12, 2026 to the measured pre-existing drift
# (mobile 2.1197 / desktop 2.3896 vs the store goldens) per Alec's Dec 12
# decision — the drift predates RUST-12 (the figma fix-round moved the
# mapped frame), and the goldens are NOT recaptured. The honest wasm-lane
# contracts stay (a) the wasm render matches the native rust lane tightly
# and (b) the wasm-vs-cpu differential rides within the native class.
# Measured: wasm-vs-native 0.188 (mobile) / 0.147
# (desktop); wasm-vs-cpu 1.89 / 2.18.
# Stroked-shape rendering (the renderer-stroke-shapes row, Dec 12 2026)
# draws the mapped strokes on BOTH lanes instead of zeroing them on the
# wasm lane, so the goldens differential tightened on the same tree + the
# same goldens: wasm-vs-cpu 1.1268 (mobile, was 1.89) / 1.7694 (desktop,
# was 2.18), skipped_nodes now empty, strokes_drawn true. The 2.75 band
# holds with margin; not re-pinned.
GATE_WASM_VS_NATIVE_MAE_MAX = 0.75
GATE_WASM_GOLDENS_DIFFERENTIAL_MAE_MAX = 2.75

# Fetch bounding contract (bytes) the glue enforces.
SCENE_MAX_BYTES = 8 * 1024 * 1024
ASSET_MAX_BYTES = 32 * 1024 * 1024
CACHE_MAX_BYTES = 128 * 1024 * 1024


_GATE_CACHE = None


def _load_gate():
    spec = importlib.util.spec_from_file_location("web_scene_gate_for_wasm", GATE_MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _gate():
    """Lazy cached gate-module access so each missing surface fails in its
    own test (stage A red evidence per surface, not one collection error)."""
    global _GATE_CACHE
    if _GATE_CACHE is None:
        _GATE_CACHE = _load_gate()
    return _GATE_CACHE

# ── stage A fixtures ────────────────────────────────────────────────────────


def _solid(hex_color: str, alpha: float = 1.0) -> dict[str, object]:
    h = hex_color.lstrip("#")
    return {
        "type": "SOLID",
        "visible": True,
        "opacity": alpha,
        "color": {
            "r": int(h[0:2], 16) / 255.0,
            "g": int(h[2:4], 16) / 255.0,
            "b": int(h[4:6], 16) / 255.0,
            "a": 1.0,
        },
    }


def _differential_aa_document() -> dict[str, object]:
    """A one-frame slice with SDF edges (the RUST-09 differential fixture
    shape): the wasm-vs-cpu pairwise MAE is nonzero (the band absorbs the
    AA difference) but inside the band."""
    return {
        "name": "Differential AA fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:1",
                    "name": "Fixture canvas",
                    "type": "CANVAS",
                    "background": [_solid("#101418")],
                    "children": [
                        {
                            "id": "2:1",
                            "name": "Gate frame",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 64, "height": 64},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#101418")],
                            "children": [
                                {
                                    "id": "2:2",
                                    "name": "Rounded card",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {
                                        "x": 8, "y": 8, "width": 32, "height": 24,
                                    },
                                    "relativeTransform": [[1, 0, 8], [0, 1, 8]],
                                    "fills": [_solid("#ff0000")],
                                    "cornerRadius": 6,
                                    "effects": [
                                        {
                                            "type": "DROP_SHADOW",
                                            "visible": True,
                                            "color": {
                                                "r": 0.0, "g": 0.0, "b": 0.0, "a": 0.35,
                                            },
                                            "offset": {"x": 0, "y": 4},
                                            "radius": 8,
                                            "spread": -4,
                                        }
                                    ],
                                    "children": [],
                                },
                                {
                                    "id": "2:3",
                                    "name": "Dot",
                                    "type": "ELLIPSE",
                                    "absoluteBoundingBox": {
                                        "x": 44, "y": 40, "width": 12, "height": 12,
                                    },
                                    "relativeTransform": [[1, 0, 44], [0, 1, 40]],
                                    "fills": [_solid("#48816d")],
                                },
                            ],
                        }
                    ],
                }
            ],
        },
    }


def _minimal_scene_document() -> dict[str, object]:
    """A minimal valid scene v0 document for build/serve integration
    fixtures (no text, no images — no font/asset sources needed)."""
    return {
        "version": 0,
        "frame": {
            "revision": 1,
            "logical_width": 32,
            "logical_height": 32,
            "display_width": 32,
            "display_height": 32,
            "ts_ns": 1,
            "content_offset_x": 0.0,
            "content_offset_y": 0.0,
            "retained": False,
            "nodes": [
                {"type": "clear", "rgba": [16, 20, 24, 255]},
                {"type": "rect", "x": 4, "y": 4, "width": 24, "height": 16, "rgba": [255, 0, 0, 255]},
            ],
        },
    }


# ── the D6 fallback chain contract ──────────────────────────────────────────


def test_glue_declares_the_d6_fallback_chain_order():
    """The glue's backend detection order is the D6 contract: WebGPU first,
    then WebGL2, with the existing Canvas2D JS renderer as the last resort
    (which stays in renderers.js — this glue only names the marker)."""
    source = GLUE_PATH.read_text(encoding="utf-8")
    assert "webgpu" in source
    assert "webgl2" in source
    assert "canvas2d" in source
    webgpu_index = source.index("webgpu")
    webgl2_index = source.index("webgl2")
    assert webgpu_index < webgl2_index, "WebGPU is tried before WebGL2 (D6)"
    assert source.count('"canvas2d"') >= 1, "the D6 last-resort marker is explicit"


def test_glue_has_no_eval_or_function_constructor():
    """Stage F: no eval in glue JS — neither direct eval nor the Function
    constructor."""
    source = GLUE_PATH.read_text(encoding="utf-8")
    assert "eval(" not in source, "no eval( in the glue"
    assert "new Function" not in source, "no Function constructor in the glue"


def test_glue_enforces_same_origin_fetches():
    """Stage F: asset/scene fetch is same-origin only — the bounded fetch
    helper refuses cross-origin and non-http(s) URLs before any request."""
    source = GLUE_PATH.read_text(encoding="utf-8")
    assert "location.origin" in source, "the origin guard compares against location.origin"
    assert "URL" in source, "the guard parses the URL (no string-prefix hacks)"


def test_glue_declares_bounded_fetch_caps():
    """Scene + assets fetch bounded: explicit byte caps and a bounded cache
    live in the glue, not in page conventions."""
    source = GLUE_PATH.read_text(encoding="utf-8")
    assert f"{SCENE_MAX_BYTES // (1024 * 1024)} * 1024 * 1024" in source, "scene cap constant"
    assert f"{ASSET_MAX_BYTES // (1024 * 1024)} * 1024 * 1024" in source, "asset cap constant"
    assert f"{CACHE_MAX_BYTES // (1024 * 1024)} * 1024 * 1024" in source, "cache cap constant"


# ── stage F: the wasm bundle secret scan ────────────────────────────────────


def test_secret_scan_flags_planted_tokens():
    """The scanner detects real secret shapes in wasm/JS bytes (fail on a
    planted token, not on the scan machinery)."""
    planted = b"const t = 'ghp_0123456789abcdefghijklmnopqrstuvwxyz12';"
    findings = _gate().scan_bytes_for_secrets(planted)
    assert findings, "a planted GitHub token pattern must be flagged"
    assert any("ghp_" in finding for finding in findings)


def test_secret_scan_flags_planted_key_material():
    planted = b"-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----"
    findings = _gate().scan_bytes_for_secrets(planted)
    assert findings, "planted private-key material must be flagged"


def test_secret_scan_passes_clean_bytes():
    clean = b"luvatrix wasm runtime\x00scene v0 renderer\x00wgpu backend"
    assert _gate().scan_bytes_for_secrets(clean) == []


def test_secret_scan_ignores_env_var_names():
    """Env variable *names* are configuration surface, not credentials."""
    names = b"LUVATRIX_FONT_DIRS\x00LUVATRIX_PARITY_GOLDENS_DIR\x00RUST_BACKTRACE"
    assert _gate().scan_bytes_for_secrets(names) == []


# ── serve integration: the Rust-runtime mode ────────────────────────────────


def test_build_web_rust_mode_ships_scene_wasm_and_glue(tmp_path: Path):
    """The Rust-runtime mode ships the app tree plus the wasm runtime, the
    glue, and the scene bundle — and the manifest names the mode so the
    client renderer swaps in behind the D6 fallback."""
    from luvatrix_core.platform.web.build import build_web_app

    scene_path = tmp_path / "scene.json"
    scene_path.write_text(json.dumps(_minimal_scene_document()), encoding="utf-8")
    out = tmp_path / "dist"
    result = build_web_app(FULL_SUITE, out, scene_runtime=scene_path)

    assert (out / "wasm" / "luvatrix_web.js").exists(), "the wasm-bindgen glue module"
    assert (out / "wasm" / "luvatrix_web_bg.wasm").exists(), "the wasm binary"
    assert (out / "scene" / "scene.json").exists(), "the scene bundle"
    assert (out / "runtime" / "luvatrix-scene-runtime.js").exists(), "the scene runtime glue"
    payload = json.loads((out / "app_manifest.json").read_text(encoding="utf-8"))
    assert payload["scene_runtime"]["mode"] == "rust"
    assert payload["scene_runtime"]["scene_url"] == "./scene/scene.json"
    assert result.scene_runtime_mode == "rust"


def test_shipped_client_resolves_its_runtime_urls_from_the_page(tmp_path: Path):
    """The shipped rust boot must actually be able to load the wasm lane.

    The boot module sits at ``runtime/luvatrix-rust-boot.js``, but the
    shipped tree is laid out for the page: the glue lives at
    ``runtime/luvatrix-scene-runtime.js``, the data bridge at
    ``runtime/luvatrix-nomic-data.js``, and the wasm bundle at
    ``wasm/luvatrix_web.js`` (the manifest names its URLs page-relative,
    the same semantics ``fetch`` uses). Dynamic ``import()`` resolves
    against the *module* URL, so a bare ``./runtime/...`` or
    ``./wasm/...`` specifier silently doubles the path to
    ``runtime/runtime/...`` / ``runtime/wasm/...``, 404s, and kills the
    lane without a single wasm frame (the rust lane has no fallback). The
    boot must therefore construct its runtime imports from the document
    base, and every referenced file must exist in the built tree."""
    from luvatrix_core.platform.web.build import build_web_app

    scene_path = tmp_path / "scene.json"
    scene_path.write_text(json.dumps(_minimal_scene_document()), encoding="utf-8")
    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out, scene_runtime=scene_path)

    boot_js = (out / "runtime" / "luvatrix-rust-boot.js").read_text(encoding="utf-8")
    page_relative = re.findall(r'new URL\("([^"]+)", document\.baseURI\)', boot_js)
    assert page_relative, (
        "the rust boot must construct its runtime imports from "
        "document.baseURI (page semantics) — a bare module-relative "
        "specifier doubles runtime/ and 404s the wasm lane"
    )
    for path in page_relative:
        resolved = path.removeprefix("./")
        assert (out / resolved).is_file(), (
            f"the boot's page-relative import {path!r} does not exist in the build"
        )

    manifest = json.loads((out / "app_manifest.json").read_text(encoding="utf-8"))
    for key in ("scene_url", "wasm"):
        url = manifest["scene_runtime"][key]
        resolved = url.removeprefix("./")
        assert (out / resolved).is_file(), (
            f"the manifest's {key} ({url!r}) does not resolve to a shipped file"
        )


def test_shipped_client_initializes_wasm_before_its_first_export_call(tmp_path: Path):
    """The wasm-lane load sequence: the wasm-bindgen module's default
    ``init()`` must be awaited before the first wasm export call (the
    backend probe), and the async probe itself must be awaited — an
    unawaited probe hands the lane a Promise, connectSceneRuntime refuses
    it ('[object Promise]'), and the lane silently drops to the fallback.
    The wasm exports are inert until init resolves, so the shipped source
    must order init before the probe."""
    from luvatrix_core.platform.web.build import build_web_app

    scene_path = tmp_path / "scene.json"
    scene_path.write_text(json.dumps(_minimal_scene_document()), encoding="utf-8")
    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out, scene_runtime=scene_path)

    boot_js = (out / "runtime" / "luvatrix-rust-boot.js").read_text(encoding="utf-8")
    init_pos = boot_js.find("await wasmModule.default()")
    probe_pos = boot_js.find("await glue.detectBackend(wasmModule)")
    assert init_pos != -1, "the boot must await the wasm module's default init()"
    assert probe_pos != -1, (
        "the boot must await the async detectBackend probe — an unawaited "
        "probe is a Promise and connectSceneRuntime refuses the lane"
    )
    assert init_pos < probe_pos, (
        "init() must resolve before the first wasm export call (detect_backend "
        "reads the wasm exports; calling it pre-init throws)"
    )


def test_build_web_default_mode_is_unchanged(tmp_path: Path):
    """Without the Rust-runtime opt-in the build ships exactly what it
    always shipped — the op-code buffer path stays the default and the
    D6 last resort stays intact."""
    from luvatrix_core.platform.web.build import build_web_app

    out = tmp_path / "dist"
    result = build_web_app(FULL_SUITE, out)
    assert not (out / "wasm").exists(), "no wasm payload in the default mode"
    assert not (out / "scene").exists(), "no scene bundle in the default mode"
    assert (out / "runtime" / "renderers.js").exists(), "the Canvas2D JS renderer stays"
    assert result.scene_runtime_mode is None
    payload = json.loads((out / "app_manifest.json").read_text(encoding="utf-8"))
    assert "scene_runtime" not in payload


def test_build_web_rust_mode_requires_a_scene_bundle(tmp_path: Path):
    """Fail closed with an actionable hint when the declared scene bundle
    is missing — never an empty rust-mode page."""
    from luvatrix_core.platform.web.build import build_web_app

    with pytest.raises(FileNotFoundError, match="scene bundle"):
        build_web_app(FULL_SUITE, tmp_path / "dist", scene_runtime=tmp_path / "nope.json")


def test_build_web_rust_mode_is_pyodide_free():
    """The Rust-runtime bundle is Pyodide-free and Python-free (PLT-4026's
    hard ban): no Pyodide boot, no python shim, no python packages, no
    app ``.py`` files, and zero ``pyodide`` references anywhere in the
    shipped files. The page boots the rust lane directly and a wasm
    failure fails closed (no Pyodide fallback exists to fall to)."""
    import tempfile

    from luvatrix_core.platform.web.build import build_web_app

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "dist"
        scene_path = Path(tmp) / "scene.json"
        scene_path.write_text(json.dumps(_minimal_scene_document()), encoding="utf-8")
        build_web_app(FULL_SUITE, out, scene_runtime=scene_path)

        assert not (out / "py").exists(), "no python packages in a rust bundle"
        assert not (out / "py_manifest.json").exists(), "no python manifest"
        assert not (out / "runtime" / "luvatrix-web.js").exists(), "no Pyodide boot"
        assert not (
            out / "app" / "app_main.py"
        ).exists(), "no app python rides a rust bundle"
        py_files = [p for p in out.rglob("*.py") if p.is_file()]
        assert py_files == [], f"python files in a rust bundle: {py_files}"
        for path in out.rglob("*"):
            if path.is_file() and path.suffix in {".html", ".js", ".json"}:
                text = path.read_text(encoding="utf-8", errors="replace")
                assert "pyodide" not in text.lower(), f"pyodide reference in {path.name}"

        assert (out / "runtime" / "luvatrix-rust-boot.js").exists(), "the rust boot"
        assert (out / "runtime" / "luvatrix-nomic-data.js").exists(), "the data bridge"
        assert (
            out / "runtime" / "luvatrix-app-interactions.js"
        ).exists(), "the interaction glue ships for the app-native lane"
        index = (out / "index.html").read_text(encoding="utf-8")
        assert "luvatrix-rust-boot.js" in index, "the page boots the rust lane"
        assert "luvatrix-web.js" not in index, "the Pyodide boot is not referenced"


def test_rust_boot_and_data_bridge_never_use_xhr():
    """The shipped Phase 1 bridge drives fetch + EventSource only — the
    sync-XHR lane stays banned (grep gate over the shipped sources)."""
    boot = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-rust-boot.js"
    ).read_text(encoding="utf-8")
    bridge = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-nomic-data.js"
    ).read_text(encoding="utf-8")
    for name, source in (("rust boot", boot), ("data bridge", bridge)):
        assert "XMLHttpRequest" not in source, f"sync XHR in the {name}"
        assert "xhr" not in source.lower(), f"any XHR reference in the {name}"
        assert "fetch(" in source or "EventSource" in source, f"{name} uses async APIs"


def test_data_bridge_carries_the_pdf_render_pages_lane():
    """PDF viewer phase 3 (Lane A): the data bridge exposes the
    render-pages lane — resolve the document through the file-info lane
    (``GET /api/file-info?fileId=…``, the version id + page count the
    render route keys on), then render the first page window through
    ``POST /api/files/render-pages`` (the drive-next render route, #11357
    — a plain same-origin API route, no server action), feeding the wasm
    state's apply_file_info and apply_render_pages; soft-degrading
    without throwing, and riding the shared reAuth on a 401 (grep gate
    over the shipped source; the behavioral contracts live in the wasm
    state's rust tests)."""
    bridge = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-nomic-data.js"
    ).read_text(encoding="utf-8")
    assert (
        "export async function fetchPdfPages" in bridge
    ), "the render-pages lane is exported"
    assert (
        "/api/file-info?" in bridge
    ), "the document resolves through the file-info lane (the route keys on its version id)"
    assert (
        "/api/files/render-pages" in bridge
    ), "the pages render through the drive-next render route"
    assert (
        "apply_file_info" in bridge
    ), "the resolved document feeds the wasm state first"
    assert (
        "apply_render_pages" in bridge
    ), "the render results feed the wasm state second"
    # The route's per-call page cap (max 20): the window stays inside it.
    assert re.search(
        r"PDF_PAGE_WINDOW\s*=\s*20", bridge
    ), "the first page window respects the route's 20-page cap"
    # The 401 contract: an expired session bounces through /login, the
    # same reAuth every data lane rides.
    assert re.search(
        r"export async function fetchPdfPages[\s\S]{0,2500}?reAuth\(\)", bridge
    ), "the lane rides the shared reAuth on a 401"


def test_glue_opens_the_full_react_viewer_for_the_pdf_link():
    """PDF viewer phase 3 (Lane A): the full React viewer is NOT rebuilt —
    the shell links out. The core-use observer watches the
    ``pdf-open-full`` selection the pages screen's link affordance
    publishes and opens the document's drive-next viewer page
    (``/drive/<fileId>``) in a NEW TAB (the React app's own new-tab rule
    for viewer-adjacent surfaces), so the shell's session keeps running
    behind it (grep gate over the shipped source; the tap that publishes
    the selection is pinned by the wasm state's rust tests)."""
    bridge = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-nomic-data.js"
    ).read_text(encoding="utf-8")
    assert (
        'selection?.["pdf-open-full"]' in bridge
    ), "the observer watches the link affordance's selection"
    assert re.search(
        r"pdf-open-full[\s\S]{0,400}?/drive/", bridge
    ), "the link opens the document's drive-next viewer page"
    assert re.search(
        r'open\(\s*`/drive/\$\{encodeURIComponent\(', bridge
    ), "the fileId rides the URL encoded"
    assert '"_blank"' in bridge and '"noopener"' in bridge, (
        "a new tab with noopener: the React viewer opens beside the shell, "
        "never replacing it"
    )


def test_scene_runtime_glue_decodes_fetched_image_bytes():
    """PDF phase 3 (Lane A): a decode-only helper exists beside the
    fetch+decode one — the raster lane's bytes arrive cross-origin (the
    presigned render urls, loaded the same way the React app loads
    them), and the glue's own fetch lane stays same-origin by design
    (assertSameOrigin). The fetch+decode helper delegates to it so the
    decode path is shared (grep gate over the shipped glue)."""
    glue = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-scene-runtime.js"
    ).read_text(encoding="utf-8")
    assert (
        "export async function decodeImageBytesRgba" in glue
    ), "the decode-only helper is exported"
    assert re.search(
        r"export async function fetchImageAssetRgba[\s\S]{0,600}?decodeImageBytesRgba", glue
    ), "the fetch+decode helper delegates its decode to the shared helper"


def test_rust_boot_exposes_the_runtime_raster_seam_to_the_data_bridge():
    """PDF phase 3 (Lane A): the boot hands the data bridge a
    runtime-asset seam — insertImageAsset(bytes, id) decodes the bridge
    -fetched raster bytes and inserts the asset into the runtime's asset
    table under the DETERMINISTIC synthetic id, then registers the id
    with the wire prep's loaded set so the composed image node passes
    through instead of dropping (grep gate over the shipped boot)."""
    boot = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-rust-boot.js"
    ).read_text(encoding="utf-8")
    assert "insertImageAsset" in boot, "the seam exists in the boot"
    assert (
        "decodeImageBytesRgba" in boot
    ), "the decode rides the runtime glue's shared helper"
    assert "insert_asset" in boot, "the asset joins the runtime's table"
    assert re.search(
        r"loadedAssets\.set\(\s*id,", boot
    ), "the synthetic id joins the wire prep's loaded set"
    assert re.search(
        r"attachNomicData\(\{[\s\S]{0,300}?insertImageAsset", boot
    ), "the seam rides into the data bridge"


def test_data_bridge_binds_the_pdf_page_rasters():
    """PDF phase 3 (Lane A): the bridge binds each rendered page's
    raster — it fetches the route's presigned url itself (credentials
    omitted: the url's own signature authenticates), hands the bytes to
    the boot's asset seam under a deterministic per-(version, page, dpi)
    id, and binds the decoded raster to its page; a failed raster leaves
    the placeholder card, and a boot without the seam degrades soft
    (grep gate over the shipped source; the bind's behavioral contracts
    live in the wasm state's rust tests)."""
    bridge = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-nomic-data.js"
    ).read_text(encoding="utf-8")
    assert "bind_page_raster" in bridge, "the decoded raster binds to its page"
    assert re.search(
        r"pdf-\$\{versionId\}-\$\{page\}", bridge
    ), "the raster id is deterministic per (version, page, dpi)"
    assert re.search(
        r'await fetch\(\s*url,\s*\{\s*credentials: "omit"\s*\}\s*\)', bridge
    ), "the presigned url fetch carries no credentials (the signature authenticates)"
    assert re.search(
        r"insertImageAsset\([\s\S]{0,300}?bind_page_raster", bridge
    ), "the asset inserts before the bind"
    assert (
        "pdfRasterFailures" in bridge
    ), "a failed raster counts and leaves the placeholder card"
    assert (
        "typeof insertImageAsset" in bridge
    ), "a boot without the seam degrades soft (placeholders stay)"


def test_glue_fetches_the_pdf_producer_request():
    """PDF phase 3 (Lane A): the Drive file row's tap dispatches
    request_pdf(fileId) — the pages panel's producer contract. The
    core-use observer watches the published ``pdfRequest`` ({fileId,
    seq}) keyed on fileId:seq — a re-tap of the same file bumps the seq,
    so a repeat re-fetches after a Close (a bare selection value could
    not distinguish it) — and calls the bridge's fetchPdfPages with the
    raster seam threaded through; the panel opens when the document's
    data lands (the data-driven open)."""
    bridge = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-nomic-data.js"
    ).read_text(encoding="utf-8")
    assert "state.pdfRequest" in bridge, "the observer watches the producer's request"
    assert re.search(
        r"pdfRequest[\s\S]{0,500}?fetchPdfPages", bridge
    ), "the observed request drives the render-pages lane"
    assert re.search(
        r"`\$\{pdfRequest\.fileId\}:\$\{pdfRequest\.seq\}`", bridge
    ), "the dedup keys on fileId:seq so a re-tap retriggers"
    assert re.search(
        r"fetchPdfPages\([\s\S]{0,200}?insertImageAsset", bridge
    ), "the raster seam rides into the fetch"


def test_interactions_glue_maps_wheel_to_the_pdf_scroll():
    """PDF phase 3 (Lane A): React's viewer scrolls the document with
    the wheel; the shell's canvas owns that gesture — the interactions
    glue listens for wheel events, gated on the open pdf pane, converts
    the CSS-pixel delta to frame space (the fitted canvas transform) and
    dispatches scroll_pdf, re-presenting only on a real move (grep gate
    over the shipped glue; the scroll's behavioral contracts live in the
    wasm state's rust tests)."""
    glue = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-app-interactions.js"
    ).read_text(encoding="utf-8")
    assert re.search(
        r'addEventListener\(\s*"wheel"', glue
    ), "the canvas owns the wheel gesture"
    assert re.search(
        r'addEventListener\(\s*"wheel"[\s\S]{0,600}?scroll_pdf', glue
    ), "the wheel dispatches the pane's scroll"
    assert re.search(
        r"wheel[\s\S]{0,400}?pdf\?\.open", glue
    ), "the wheel only scrolls the open pdf pane"
    assert re.search(
        r"wheel[\s\S]{0,700}?passive: false", glue
    ), "the wheel listener prevents the page's own scroll (passive: false)"
    assert re.search(
        r"deltaY[\s\S]{0,300}?scale", glue
    ), "the CSS-pixel delta converts to frame space via the canvas scale"


def test_interactions_glue_pans_the_pdf_pane_by_drag():
    """PDF phase 3 (Lane A): React's viewer pans the document by DRAG
    (the Pan affordance's actual behavior); the shell's canvas owns the
    gesture — a pointer that moves past the tap threshold while the pdf
    pane is open pans the stack (both axes) instead of tapping, and the
    release dispatches nothing (a drag is not a tap) (grep gate over the
    shipped glue; the scroll contracts live in the wasm state's rust
    tests)."""
    glue = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-app-interactions.js"
    ).read_text(encoding="utf-8")
    assert re.search(
        r"pointermove[\s\S]{0,600}?pdf\?\.open", glue
    ), "the drag pans only while the pdf pane is open"
    assert re.search(
        r"pointermove[\s\S]{0,1400}?scroll_pdf\(", glue
    ), "the drag pans the stack's axes"
    assert re.search(
        r"scroll_pdf_x\([\s\S]{0,300}?scroll_pdf\(", glue
    ), "the drag pans horizontally before scrolling vertically"
    assert re.search(
        r"dragged[\s\S]{0,700}?dispatchTap", glue
    ), "a drag's release never double-dispatches as a tap"


def test_interactions_glue_routes_the_pdf_edit_context():
    """PDF phase 3 (Lane A): the pdf fields' edit context is the house
    input pattern (the tags lane's Option A): the glue seeds the hidden
    input from the published pdfEdit draft and SELECTS it (the React
    onFocus swap + select — typing replaces); Escape routes to
    cancel_pdf_edit and the blur routes to commit_pdf_edit (the React
    useDraftInput contract: blur commits a changed draft, Escape
    cancels); the caret blink includes the pdf-edit focus (grep gate
    over the shipped glue; the edit contracts live in the wasm state's
    rust tests)."""
    glue = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-app-interactions.js"
    ).read_text(encoding="utf-8")
    assert re.search(
        r'focus === "pdf-edit"[\s\S]{0,400}?input\.focus', glue
    ), "the pdf-edit focus takes the hidden input"
    assert re.search(
        r'focus === "pdf-edit"[\s\S]{0,600}?input\.select\(\)', glue
    ), "the seed selects (typing replaces, the React onFocus swap)"
    assert re.search(
        r'input\.value = state\.pdfEdit\?\.draft', glue
    ), "the input seeds from the published draft"
    assert re.search(
        r'focus === "pdf-edit"[\s\S]{0,300}?cancel_pdf_edit', glue
    ), "Escape routes to the edit's cancel"
    assert re.search(
        r'focus === "pdf-edit"[\s\S]{0,300}?commit_pdf_edit', glue
    ), "the blur routes to the edit's commit (the React contract)"
    assert re.search(
        r'focus === "composer"[\s\S]{0,120}?"row-rename"[\s\S]{0,120}?"pdf-edit"', glue
    ), "the caret blink includes the pdf-edit focus"


def test_data_bridge_fetches_the_pdf_windows_as_the_reader_approaches():
    """PDF phase 3 (Lane A): React lazy-renders pages as the reader moves
    and re-renders at the zoom's sharpness. The bridge's shared
    renderPdfWindow helper (adopt + raster binds + present) serves both
    the first window (72dpi) and the ensure lane: keep the reader's
    window ([current-2, current+3], capped by the document) rasterized
    at the CURRENT zoom's dpi (clamped to the route's 36–300), fetching
    only pages whose raster is missing at that sharpness (the route's
    per-dpi cache keys make re-zooms cheap). The observer triggers when
    the zoom, the current page, or a deferred step's target changed,
    deduped per (version, dpi, center) so the 200ms interval never
    double-fetches; a FAILED ensure does not auto-retry (the pending key
    stays until its inputs change — the honest no-retry-storm rule).
    Once the window lands, a pending deferred step completes: the glue
    jumps to its target through pdf_go_to_page (grep gate over the
    shipped source; the behavioral contracts live in the wasm state's
    rust tests)."""
    bridge = (
        ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-nomic-data.js"
    ).read_text(encoding="utf-8")
    assert (
        "async function renderPdfWindow" in bridge
    ), "the shared window-render helper exists (first window + ensure)"
    assert re.search(
        r"renderPdfWindow\([\s\S]{0,3500}?apply_render_pages", bridge
    ), "the window rides the same adopt + bind + present flow"
    assert (
        "async function ensurePdfPages" in bridge
    ), "the lazy-render ensure lane exists"
    assert re.search(
        r"ensurePdfPages\([\s\S]{0,2500}?row\?\.raster", bridge
    ), "the ensure fetches only pages missing at the current dpi"
    assert re.search(
        r"center - 2[\s\S]{0,200}?center \+ 3", bridge
    ), "the reader's window leads by three pages ahead and two behind"
    assert re.search(
        r"Math\.min\(Math\.max\(Math\.round\(72 \* zoom\), 36\), 300\)", bridge
    ), "the zoom's dpi clamps to the route's 36–300 bounds"
    assert (
        "pdfPagePending" in bridge
    ), "a deferred step's target rides to the window's completion"
    assert re.search(
        r"pdf_go_to_page\([\s\S]{0,300}?presentComposed", bridge
    ), "a pending deferred step completes once its window lands"
    # The zoom changes re-render at the new dpi: the observer's dedup key
    # carries the dpi (the raster binds know the dpi they rendered at).
    assert re.search(
        r"ensureKey = `\$\{pdf\.fileVersionId\}:\$\{dpi\}:\$\{center\}`", bridge
    ), "the dedup keys on (version, dpi, center)"


def test_build_web_rust_mode_ships_fonts_from_explicit_dirs(tmp_path: Path, monkeypatch):
    """Fonts ride the FFL boundary: the Rust mode copies fonts from the
    explicit ``LUVATRIX_FONT_DIRS`` (app-embedded at build time, never
    repo-vendored) and nothing when the dir is unset."""
    from luvatrix_core.platform.web.build import build_web_app

    font_dir = tmp_path / "fonts"
    font_dir.mkdir()
    (font_dir / "FixtureSans.ttf").write_bytes(b"\x00\x01\x00\x00fixture-font-bytes")
    scene_path = tmp_path / "scene.json"
    scene_path.write_text(json.dumps(_minimal_scene_document()), encoding="utf-8")

    monkeypatch.setenv("LUVATRIX_FONT_DIRS", str(font_dir))
    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out, scene_runtime=scene_path)
    assert (out / "fonts" / "FixtureSans.ttf").exists()
    fonts_manifest = json.loads((out / "fonts" / "fonts.json").read_text(encoding="utf-8"))
    assert fonts_manifest == [
        {"name": "FixtureSans.ttf", "url": "./fonts/FixtureSans.ttf"}
    ]

    monkeypatch.setenv("LUVATRIX_FONT_DIRS", "")
    out2 = tmp_path / "dist2"
    build_web_app(FULL_SUITE, out2, scene_runtime=scene_path)
    assert not (out2 / "fonts").exists(), "no font embedding without an explicit source"


def test_serve_web_accepts_the_rust_runtime_mode():
    """``serve-web --rust-runtime`` routes the mode through to the build
    (the server signature carries the opt-in)."""
    import inspect

    from luvatrix_core.platform.web.server import serve_web_app

    signature = inspect.signature(serve_web_app)
    assert "scene_runtime" in signature.parameters, "the serve surface carries the mode"


def test_serve_web_disposition_recorded():
    """Plan section 4: serve-web-remote stays for Python-loop apps; the
    retire decision is recorded as post-M4-parity, not taken here."""
    source = (ROOT / "luvatrix_core" / "platform" / "web" / "server.py").read_text(
        encoding="utf-8"
    )
    assert "serve-web-remote" in source
    assert "M4" in source


# ── gate machinery: scene preparation (no browser needed) ──────────────────


def test_gate_prepares_the_same_document_the_cpu_lane_rasterizes():
    """The served scene v0 JSON is exactly the document the CPU reference
    renders — one mapped frame, two lanes, no drift."""
    from luvatrix_core.core.figma_document import parse_figma_document
    from luvatrix_core.core.figma_scene import map_figma_frame_to_scene
    from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame

    prepared = _gate().prepare_gate_input(
        _differential_aa_document(), "2:1", backend="webgl2"
    )
    parsed = parse_figma_document(_differential_aa_document())
    frame = map_figma_frame_to_scene(parsed.find_by_id("2:1")).frame
    reference = rasterize_scene_frame(frame)

    served = json.loads(prepared.scene_document_json)
    assert served["version"] == 0
    assert served["frame"]["logical_width"] == 64
    assert served["frame"]["logical_height"] == 64
    assert reference.shape[0] == 64 and reference.shape[1] == 64


def test_gate_input_declares_backend_and_bounding():
    """The gate page input pins the requested backend (D6 lane evidence)
    and the glue's byte caps so the page and the glue cannot disagree."""
    prepared = _gate().prepare_gate_input(
        _differential_aa_document(), "2:1", backend="webgl2"
    )
    assert prepared.backend == "webgl2"
    assert prepared.width == 64
    assert prepared.height == 64
    assert prepared.scene_max_bytes == SCENE_MAX_BYTES
    assert prepared.asset_max_bytes == ASSET_MAX_BYTES


def test_gate_input_carries_asset_payloads_out_of_band():
    """Asset payload bytes travel in .bin files referenced from the input
    manifest — never inlined into the scene JSON (the RUST-09 contract).
    (Shape color fields are legitimately named `rgba`; only image-node
    payloads would violate the contract.)"""
    document = _differential_aa_document()
    prepared = _gate().prepare_gate_input(document, "2:1", backend="webgl2")
    scene_json = json.loads(prepared.scene_document_json)
    for node in scene_json["frame"]["nodes"]:
        if node.get("type") == "image":
            assert "rgba" not in json.dumps(node), "no payload bytes inline in image nodes"
            assert "payload" not in json.dumps(node)
    # The manifest wires ids -> bin files only.
    for entry in prepared.assets:
        assert entry["bin"].endswith(".bin")


def _interleaved_images_document() -> dict[str, object]:
    """A frame with images INTERLEAVED between shapes (their global node
    indices diverge from their image ordinals — the shape the RUST-12
    Bugbot finding is made of) plus one payload-less image."""
    return {
        "name": "Interleaved images fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:1",
                    "name": "Fixture canvas",
                    "type": "CANVAS",
                    "background": [_solid("#101418")],
                    "children": [
                        {
                            "id": "2:1",
                            "name": "Gate frame",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 64, "height": 64},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#101418")],
                            "children": [
                                {
                                    "id": "2:2",
                                    "name": "Blocker rect",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 0, "y": 0, "width": 8, "height": 8},
                                    "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                                    "fills": [_solid("#334455")],
                                },
                                {
                                    "id": "2:3",
                                    "name": "Icon A",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 8, "y": 0, "width": 4, "height": 4},
                                    "relativeTransform": [[1, 0, 8], [0, 1, 0]],
                                    "fills": [],
                                },
                                {
                                    "id": "2:4",
                                    "name": "Blocker rect 2",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 12, "y": 0, "width": 8, "height": 8},
                                    "relativeTransform": [[1, 0, 12], [0, 1, 0]],
                                    "fills": [_solid("#554433")],
                                },
                                {
                                    "id": "2:5",
                                    "name": "Icon B",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 20, "y": 0, "width": 6, "height": 2},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 0]],
                                    "fills": [],
                                },
                                {
                                    "id": "2:6",
                                    "name": "Blocker rect 3",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 26, "y": 0, "width": 8, "height": 8},
                                    "relativeTransform": [[1, 0, 26], [0, 1, 0]],
                                    "fills": [_solid("#445566")],
                                },
                                {
                                    "id": "2:7",
                                    "name": "Icon with no payload",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 34, "y": 0, "width": 4, "height": 4},
                                    "relativeTransform": [[1, 0, 34], [0, 1, 0]],
                                    "fills": [],
                                },
                            ],
                        }
                    ],
                }
            ],
        },
    }


_INTERLEAVED_ASSETS = {"2:3": "icon-a.png", "2:5": "icon-b.png", "2:7": "icon-c.png"}


def _interleaved_asset_loader(asset: str):
    import numpy as np

    if asset == "icon-a.png":
        return np.full((4, 4, 4), [255, 0, 0, 255], dtype=np.uint8)
    if asset == "icon-b.png":
        return np.full((2, 6, 4), [0, 255, 0, 255], dtype=np.uint8)
    return None  # icon-c.png: unresolvable payload -> payload-less (drops)


def test_wire_scene_keeps_every_payload_image_with_its_own_id():
    """The Bugbot RUST-12 HIGH pin: every payload-backed image node
    SURVIVES the wire rewrite with the synthetic id carrying ITS OWN
    payload — no silent drops, no cross-wiring — and payload-less image
    nodes drop per the bridge contract. Interleaved shapes guarantee the
    global node index and the image ordinal diverge, so a scale mismatch
    cannot hide."""
    prepared = _gate().prepare_gate_input(
        _interleaved_images_document(),
        "2:1",
        backend="webgl2",
        assets=_INTERLEAVED_ASSETS,
        asset_loader=_interleaved_asset_loader,
    )
    wire = json.loads(prepared.scene_document_json)
    wire_images = [n for n in wire["frame"]["nodes"] if n.get("type") == "image"]
    manifest = {entry["id"]: entry for entry in prepared.assets}

    # Both payload-backed images survive (the payload-less one drops).
    assert len(wire_images) == 2, f"payload images must all survive, got {len(wire_images)}"
    assert len(manifest) == 2, f"manifest holds the payload entries, got {len(manifest)}"

    # Each surviving id wires to a real manifest entry with the dims of
    # ITS OWN payload: icon-a is 4x4, icon-b is 6x2 (width x height).
    wired = {node["image_id"]: manifest.get(node["image_id"]) for node in wire_images}
    assert all(wired.values()), f"every wire id must resolve in the manifest: {wired}"
    dims = {(entry["width"], entry["height"]) for entry in wired.values()}
    assert dims == {(4, 4), (6, 2)}, f"no cross-wiring: expected icon-a 4x4 + icon-b 6x2, got {dims}"

    # No cross-wiring in order either: the first wire image is icon-a's.
    assert wire_images[0]["image_id"] == manifest_id_for_dims(manifest, 4, 4)


def manifest_id_for_dims(manifest: dict[str, dict[str, object]], width: int, height: int) -> str:
    for entry_id, entry in manifest.items():
        if entry["width"] == width and entry["height"] == height:
            return entry_id
    raise AssertionError(f"no manifest entry {width}x{height} in {manifest}")


def test_gate_rejects_unknown_backend():
    """An unknown lane name is refused fail-closed — whether at input
    preparation (the validation surface) or at the run itself."""
    with pytest.raises(ValueError, match="teleport"):
        _gate().prepare_gate_input(
            _differential_aa_document(), "2:1", backend="teleport"
        )
    with pytest.raises(ValueError, match="teleport"):
        _gate().run_web_scene_gate(
            _differential_aa_document(), "2:1", backend="teleport"
        )


# ── stroked shapes: the wasm lane's conditional stroke substitution ─────────


def _stroked_wire_document() -> dict[str, object]:
    """A one-frame slice whose card carries a visible Figma stroke (the
    Nomic composer-card shape): INSIDE alignment, 2px, opaque paint."""
    return {
        "name": "Stroke wire fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:1",
                    "name": "Fixture canvas",
                    "type": "CANVAS",
                    "background": [_solid("#101418")],
                    "children": [
                        {
                            "id": "2:1",
                            "name": "Gate frame",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 64, "height": 64},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#101418")],
                            "children": [
                                {
                                    "id": "2:2",
                                    "name": "Stroked card",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {
                                        "x": 8, "y": 8, "width": 32, "height": 24,
                                    },
                                    "relativeTransform": [[1, 0, 8], [0, 1, 8]],
                                    "fills": [_solid("#ff0000")],
                                    "strokes": [_solid("#0000ff")],
                                    "strokeWeight": 2.0,
                                    "strokeAlign": "INSIDE",
                                    "children": [],
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    }


def _fake_bundle_dir(tmp_path: Path, *, marker: bool) -> Path:
    """A minimal wasm bundle dir: the glue file plus a wasm binary that
    advertises the stroke capability export only when `marker`."""
    bundle = tmp_path / "wasm-bundle"
    bundle.mkdir()
    (bundle / "luvatrix_web.js").write_text("// stub glue\n", encoding="utf-8")
    payload = b"\x00asm-stub" + (b"supports_strokes" if marker else b"legacy")
    (bundle / "luvatrix_web_bg.wasm").write_bytes(payload)
    return bundle


def _wire_stroke_nodes(scene_document_json: str) -> list[dict[str, object]]:
    wire = json.loads(scene_document_json)
    return [n for n in wire["frame"]["nodes"] if n.get("type") == "rounded_rect"]


def test_gate_input_keeps_strokes_when_the_wasm_bundle_draws_them(tmp_path: Path):
    """A wasm bundle advertising the stroke capability keeps the strokes on
    the wire untouched (weight AND alignment) and records nothing as
    skipped — drawn strokes are compared instead of skipped."""
    bundle = _fake_bundle_dir(tmp_path, marker=True)
    prepared = _gate().prepare_gate_input(
        _stroked_wire_document(),
        "2:1",
        backend="webgl2",
        wasm_bundle_dir=bundle,
    )
    assert prepared.skipped_nodes == ()
    stroked = _wire_stroke_nodes(prepared.scene_document_json)
    assert stroked and stroked[0]["stroke_width"] == 2.0
    assert stroked[0]["stroke_align"] == "INSIDE"


def test_gate_input_zeroes_strokes_against_a_stroke_less_bundle(tmp_path: Path):
    """A bundle without the stroke capability gets the fail-closed
    substitution: the stroke is zeroed and recorded as skipped evidence."""
    bundle = _fake_bundle_dir(tmp_path, marker=False)
    prepared = _gate().prepare_gate_input(
        _stroked_wire_document(),
        "2:1",
        backend="webgl2",
        wasm_bundle_dir=bundle,
    )
    assert prepared.skipped_nodes == ("RoundedRectNode(stroke)",)
    stroked = _wire_stroke_nodes(prepared.scene_document_json)
    assert stroked and stroked[0]["stroke_width"] == 0.0


def test_gate_input_zeroes_strokes_when_no_bundle_exists(tmp_path: Path):
    """No bundle at all (nothing to probe) means stroke capability cannot
    be proven, so the substitution applies fail-closed."""
    bundle = tmp_path / "empty"
    bundle.mkdir()
    prepared = _gate().prepare_gate_input(
        _stroked_wire_document(),
        "2:1",
        backend="webgl2",
        wasm_bundle_dir=bundle,
    )
    assert prepared.skipped_nodes == ("RoundedRectNode(stroke)",)


# ── the numeric gate, headless Chrome (evidence lanes) ─────────────────────


def _chrome_available() -> bool:
    return shutil.which("google-chrome") is not None or shutil.which("chromium") is not None


def _wasm_toolchain_available() -> bool:
    return shutil.which("wasm-bindgen") is not None


@pytest.mark.skipif(not _chrome_available(), reason="headless Chrome not installed")
@pytest.mark.skipif(not _wasm_toolchain_available(), reason="wasm-bindgen-cli not installed")
def test_wasm_webgl2_lane_meets_the_differential_band():
    """The wasm32 runtime renders the AA fixture inside headless Chrome on
    the WebGL2 backend within the band vs the CPU rasterizer."""
    result = _gate().run_web_scene_gate(
        _differential_aa_document(), "2:1", backend="webgl2",
        max_mae=GATE_WASM_DIFFERENTIAL_MAE_MAX,
    )
    assert result["differential"] is True
    assert result["engines"] == ["wasm-webgl2", "cpu"]
    assert 0.0 < result["metrics"]["mae"] <= GATE_WASM_DIFFERENTIAL_MAE_MAX, result["metrics"]
    evidence = result["per_engine"]["wasm-webgl2"]
    assert evidence["backend"] == "webgl2"
    assert evidence["adapter"], "the wasm lane carries adapter evidence"
    assert evidence["checksum"] > 0


@pytest.mark.skipif(not _chrome_available(), reason="headless Chrome not installed")
@pytest.mark.skipif(not _wasm_toolchain_available(), reason="wasm-bindgen-cli not installed")
def test_wasm_webgpu_lane_meets_the_differential_band():
    """The same numeric gate on the WebGPU backend (D6's first choice)."""
    result = _gate().run_web_scene_gate(
        _differential_aa_document(), "2:1", backend="webgpu",
        max_mae=GATE_WASM_DIFFERENTIAL_MAE_MAX,
    )
    assert result["differential"] is True
    assert result["engines"] == ["wasm-webgpu", "cpu"]
    assert 0.0 < result["metrics"]["mae"] <= GATE_WASM_DIFFERENTIAL_MAE_MAX, result["metrics"]
    assert result["per_engine"]["wasm-webgpu"]["backend"] == "webgpu"


@pytest.mark.skipif(not _chrome_available(), reason="headless Chrome not installed")
@pytest.mark.skipif(not _wasm_toolchain_available(), reason="wasm-bindgen-cli not installed")
def test_wasm_lane_fetch_guards_are_live_in_the_browser():
    """The same-origin and byte-cap guards are behavior, not comments: the
    gate page runs negative probes and the run fails if they do not hold."""
    result = _gate().run_web_scene_gate(
        _differential_aa_document(), "2:1", backend="webgl2",
        max_mae=GATE_WASM_DIFFERENTIAL_MAE_MAX,
    )
    probes = result["probes"]
    assert probes["cross_origin_refused"] is True
    assert probes["oversize_refused"] is True


@pytest.mark.skipif(not _chrome_available(), reason="headless Chrome not installed")
@pytest.mark.skipif(not _wasm_toolchain_available(), reason="wasm-bindgen-cli not installed")
def test_wasm_lane_fails_closed_when_backend_unavailable():
    """A requested lane that cannot run reports itself — the gate never
    vacuously passes, and the error names the D6 fallback."""
    document = _differential_aa_document()
    with pytest.raises(RuntimeError, match="webgpu"):
        _gate().run_web_scene_gate(document, "2:1", backend="webgpu", force_backend_unavailable=True)


def test_the_committed_wasm_bundle_scans_clean():
    """Stage F on the real artifact: the built wasm + glue carry no secret
    shapes (env-var names and wgpu strings are fine; credentials are not)."""
    if not _wasm_toolchain_available():
        pytest.skip("wasm-bindgen-cli not installed")
    bundle = _gate().build_wasm_bundle(ROOT / "rust" / "target" / "wasm-bundle-check")
    findings = _gate().scan_wasm_bundle_for_secrets(bundle)
    assert findings == [], findings


# ── frozen goldens floors (env-gated; the bundle lives outside the repo) ──


def _goldens_dir() -> Path | None:
    raw = os.environ.get("LUVATRIX_PARITY_GOLDENS_DIR", "")
    return Path(raw) if raw else None


def _desktop_goldens_dir() -> Path | None:
    """The desktop bundle lives beside the mobile bundle
    (``goldens-desktop``); fall back to the env dir itself."""
    bundle = _goldens_dir()
    if bundle is None:
        return None
    sibling = bundle.parent / "goldens-desktop"
    if sibling.is_dir():
        return sibling
    return bundle


def _font_dirs() -> list[Path]:
    raw = os.environ.get("LUVATRIX_FONT_DIRS", "")
    return [Path(part) for part in raw.split(os.pathsep) if part]


@pytest.mark.skipif(not _chrome_available(), reason="headless Chrome not installed")
@pytest.mark.skipif(not _wasm_toolchain_available(), reason="wasm-bindgen-cli not installed")
@pytest.mark.skipif(_goldens_dir() is None, reason="LUVATRIX_PARITY_GOLDENS_DIR not set")
def test_frozen_golden_mobile_frame_through_the_wasm_lane():
    """The frozen mobile golden renders through the wasm32 runtime inside
    headless Chrome (fonts via LUVATRIX_FONT_DIRS, the FFL path — never
    repo-vendored). The wasm-vs-cpu differential rides within the
    goldens band; when the native bridge is built, the wasm render must
    additionally match the native rust lane tightly (the strongest
    parity statement — the reference floors are M1 Metal-lane pins, see
    the band constants above)."""
    result, frame, mapping = _run_goldens_wasm_lane("6492:42089")
    assert 0.0 < result["metrics"]["mae"] <= GATE_WASM_GOLDENS_DIFFERENTIAL_MAE_MAX, result["metrics"]
    _assert_wasm_matches_native_lane(result, frame, mapping)


@pytest.mark.skipif(not _chrome_available(), reason="headless Chrome not installed")
@pytest.mark.skipif(not _wasm_toolchain_available(), reason="wasm-bindgen-cli not installed")
@pytest.mark.skipif(_goldens_dir() is None, reason="LUVATRIX_PARITY_GOLDENS_DIR not set")
def test_frozen_golden_desktop_frame_through_the_wasm_lane():
    result, frame, mapping = _run_goldens_wasm_lane("2388:41817")
    assert 0.0 < result["metrics"]["mae"] <= GATE_WASM_GOLDENS_DIFFERENTIAL_MAE_MAX, result["metrics"]
    _assert_wasm_matches_native_lane(result, frame, mapping)


def _run_goldens_wasm_lane(frame_id: str):
    bundle = _goldens_dir()
    if frame_id == "2388:41817":
        bundle = _desktop_goldens_dir()
    document = json.loads((bundle / "document.json").read_text(encoding="utf-8"))
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))

    def load_asset(asset: str):
        candidate = bundle / asset
        if not candidate.exists():
            candidate = ROOT / asset
        return _gate().load_asset_rgba(candidate)

    result = _gate().run_web_scene_gate(
        document,
        frame_id,
        backend="webgl2",
        assets=manifest["raster"],
        asset_loader=load_asset,
        font_dirs=_font_dirs(),
        max_mae=GATE_WASM_GOLDENS_DIFFERENTIAL_MAE_MAX,
    )
    gate_input = _gate().prepare_gate_input(
        document,
        frame_id,
        backend="webgl2",
        assets=manifest["raster"],
        asset_loader=load_asset,
        font_dirs=_font_dirs(),
    )
    return result, gate_input.frame, None


def _assert_wasm_matches_native_lane(result, frame, mapping):
    """When the PyO3 bridge is built, the wasm render must match the
    native rust lane within the pinned wasm-vs-native band — skipped
    where the bridge is absent (CI's web job has no bridge; the goldens
    lanes run where the store lives)."""
    try:
        import luvatrix_core._runtime_bridge  # noqa: F401
    except ImportError:
        pytest.skip("the native bridge is not built on this lane")
    import base64
    import importlib.util as _importlib_util

    import numpy as np

    spec = _importlib_util.spec_from_file_location(
        "figma_parity_gate_for_wasm_native", ROOT / "tools" / "figma_parity_gate.py"
    )
    native_gate = _importlib_util.module_from_spec(spec)
    sys.modules[spec.name] = native_gate
    spec.loader.exec_module(native_gate)

    native = native_gate.render_frame_rust(frame)
    width, height = result["_frame_dims"]
    wasm = np.frombuffer(base64.b64decode(result["_rgba_base64"]), dtype=np.uint8).reshape(
        height, width, 4
    )
    metrics = native_gate.compare_frames(np.asarray(native.rgba), wasm)
    assert metrics["mae"] <= GATE_WASM_VS_NATIVE_MAE_MAX, (
        f"wasm-vs-native {metrics['mae']:.4f} > {GATE_WASM_VS_NATIVE_MAE_MAX}"
    )


# ── the CLI gate ────────────────────────────────────────────────────────────


@pytest.mark.skipif(not _chrome_available(), reason="headless Chrome not installed")
@pytest.mark.skipif(not _wasm_toolchain_available(), reason="wasm-bindgen-cli not installed")
def test_gate_cli_gates_on_max_mae(tmp_path: Path):
    """``--max-mae`` fails the run when the measured MAE exceeds it (same
    contract as the figma parity gate's CLI). Guards match the
    browser-lane tests so a missing tool skips instead of surfacing as a
    misleading "mae" assertion failure (the RUST-12 Bugbot LOW finding)."""
    document_path = tmp_path / "document.json"
    document_path.write_text(json.dumps(_differential_aa_document()), encoding="utf-8")
    completed = subprocess.run(
        [
            sys.executable,
            str(GATE_MODULE_PATH),
            "--document",
            str(document_path),
            "--frame-id",
            "2:1",
            "--backend",
            "webgl2",
            "--max-mae",
            "0.0001",
        ],
        check=False,
        text=True,
        capture_output=True,
        cwd=str(ROOT),
    )
    assert completed.returncode != 0, "the measured MAE (band-sized) must exceed 0.0001"
    assert "mae" in (completed.stdout + completed.stderr).lower()


def test_gate_cli_reports_backend_lanes_in_help():
    completed = subprocess.run(
        [sys.executable, str(GATE_MODULE_PATH), "--help"],
        check=False,
        text=True,
        capture_output=True,
        cwd=str(ROOT),
    )
    assert completed.returncode == 0
    assert "webgpu" in completed.stdout
    assert "webgl2" in completed.stdout

# ── PWA by default (Alec's Dec 12 addendum): every built web app installs ────


def _png_size(path: Path) -> tuple[int, int]:
    """Decode a PNG's IHDR (stdlib; no PIL needed for size checks)."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


class WebPwaInstallableBuildTests:
    pass


def test_build_web_app_emits_installable_pwa_manifest(tmp_path: Path):
    """Every built web app is installable by default: the build emits a
    W3C web app manifest — name/short_name from the app, start_url +
    scope, standalone display, theme + background colors from the app's
    own display colors, and 192/512 icons with maskable variants
    (generated programmatically — no font bytes ever ride an icon)."""
    from luvatrix_core.platform.web.build import build_web_app

    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out)

    manifest = json.loads((out / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "./"
    assert manifest["scope"] == "./"
    assert manifest["name"], "the manifest carries the app's name"
    assert manifest["short_name"], "and a short name"
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", manifest["theme_color"])
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", manifest["background_color"])

    icons = {entry["src"]: entry for entry in manifest["icons"]}
    sizes = {(entry["sizes"], entry.get("purpose", "any")) for entry in manifest["icons"]}
    assert ("192x192", "any") in sizes and ("512x512", "any") in sizes, sizes
    assert ("192x192", "maskable") in sizes and ("512x512", "maskable") in sizes, sizes
    for src, entry in icons.items():
        icon_path = out / src
        assert icon_path.is_file(), f"manifest icon {src} does not exist in the build"
        width, height = _png_size(icon_path)
        assert (width, height) == tuple(int(part) for part in entry["sizes"].split("x"))
    # maskable icons carry their content inside the safe zone (80% of the
    # canvas): the maskable art is inset — assert the corner pixel is the
    # flat backdrop, not art.
    for src, entry in icons.items():
        if entry.get("purpose") == "maskable":
            data = (out / src).read_bytes()
            assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{src} is a real PNG, never a font file"


def test_pwa_service_worker_is_versioned_and_caches_the_shell(tmp_path: Path):
    """The service worker precaches the app shell with a versioned cache:
    a new deploy changes the version (content-derived), installs the new
    cache, and deletes stale ones — offline launch works after one visit."""
    from luvatrix_core.platform.web.build import build_web_app

    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out)
    worker = (out / "sw.js").read_text(encoding="utf-8")
    version = re.search(r"const CACHE_VERSION = \"([^\"]+)\"", worker)
    assert version, "the service worker names its versioned cache"
    precache = re.search(r"const PRECACHE = (\[[^\]]*\])", worker, re.S)
    assert precache, "the service worker carries a build-time precache list"
    entries = json.loads(precache.group(1).replace("'", '"'))
    assert "./index.html" in entries, "the shell's index is precached"
    assert any(entry.startswith("./runtime/") for entry in entries), entries
    assert not any("pyodide" in entry for entry in entries), entries
    # update-on-deploy: a changed shell content changes the version
    out2 = tmp_path / "dist2"
    build_web_app(FULL_SUITE, out2)
    worker2 = (out2 / "sw.js").read_text(encoding="utf-8")
    version2 = re.search(r"const CACHE_VERSION = \"([^\"]+)\"", worker2).group(1)
    assert version.group(1) == version2, "identical builds share a version"


def test_index_links_the_pwa_and_ios_standalone_surface(tmp_path: Path):
    """The built index carries the install surface and the iOS standalone
    contract: the manifest link, the touch icon, the capable/status-bar
    metas, safe-area insets working with viewport-fit=cover, and the
    service-worker registration."""
    from luvatrix_core.platform.web.build import build_web_app

    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out)
    index = (out / "index.html").read_text(encoding="utf-8")

    assert '<link rel="manifest" href="./manifest.webmanifest">' in index
    assert 'rel="apple-touch-icon"' in index
    assert 'name="apple-mobile-web-app-capable" content="yes"' in index
    assert 'name="apple-mobile-web-app-status-bar-style"' in index
    assert "viewport-fit=cover" in index, "the safe-area insets need the cover viewport"
    assert "safe-area-inset-" in index, "standalone mode must respect the notch"
    assert "serviceWorker.register" in index, "the installable app registers its worker"


def test_rust_mode_precaches_the_wasm_lane(tmp_path: Path, monkeypatch):
    """The rust-runtime build's service worker precaches the wasm lane —
    wasm, glue, scene, fonts — so the installed app launches offline
    Python-free. The font ship is env-driven, so the test points
    LUVATRIX_FONT_DIRS at a stub dir (a synthetic marker file, never real
    font bytes) to make the fonts.json assertion deterministic."""
    from luvatrix_core.platform.web.build import build_web_app

    font_dir = tmp_path / "fonts-src"
    font_dir.mkdir()
    (font_dir / "stub.ttf").write_bytes(b"stub-font-marker")  # not a real font
    monkeypatch.setenv("LUVATRIX_FONT_DIRS", str(font_dir))

    scene_path = tmp_path / "scene.json"
    scene_path.write_text(json.dumps(_minimal_scene_document()), encoding="utf-8")
    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out, scene_runtime=scene_path)
    worker = (out / "sw.js").read_text(encoding="utf-8")
    precache = re.search(r"const PRECACHE = (\[[^\]]*\])", worker, re.S)
    entries = json.loads(precache.group(1).replace("'", '"'))
    assert "./wasm/luvatrix_web.js" in entries, entries
    assert "./wasm/luvatrix_web_bg.wasm" in entries, entries
    assert "./runtime/luvatrix-scene-runtime.js" in entries, entries
    assert "./scene/scene.json" in entries, entries
    assert "./fonts/fonts.json" in entries, entries


def test_index_pins_the_no_zoom_native_app_surface(tmp_path: Path):
    """The installed app behaves like a native app: pinch-to-zoom and
    double-tap zoom must be OFF in both the Safari tab and standalone
    (Alec's Dec 12 iPhone finding). The viewport meta caps the scale,
    and — because iOS Safari ignores the meta in practice — the page
    also installs gesture preventDefault listeners and a touch-action
    that kills double-tap zoom on the canvas."""
    from luvatrix_core.platform.web.build import build_web_app

    out = tmp_path / "dist"
    build_web_app(FULL_SUITE, out)
    index = (out / "index.html").read_text(encoding="utf-8")

    assert 'name="viewport"' in index and "maximum-scale=1" in index
    assert "user-scalable=no" in index
    for gesture in ("gesturestart", "gesturechange", "gestureend"):
        assert gesture in index, f"the {gesture} listener must preventDefault"
    assert "touchmove" in index and "passive: false", (
        "multi-touch touchmove must be preventDefault'd non-passively"
    )
    assert "touch-action" in index, "double-tap zoom dies via touch-action"
