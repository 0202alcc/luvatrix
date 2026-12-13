"""Headless-Chrome numeric gate for the wasm32 Luvatrix runtime (RUST-12).

A wasm32 build of the Rust runtime (``rust/shells/web``, wasm-bindgen
``--target web``) renders scene v0 frames inside a real headless Chrome
on the D6 fallback lanes (WebGPU first, then WebGL2 — the existing
Canvas2D JS renderer stays as the browser-side last resort and is never
a parity lane), and the rendered frame gates numerically against the CPU
rasterizer through the #411 ``compare_frames`` metric — one metric
implementation, imported from ``tools/figma_parity_gate.py``.

Gate contract (ledger row RUST-12, stage A):

- the pairwise differential (wasm lane vs CPU rasterizer) carries the
  band on the in-repo AA+shadow fixture — the CI-enforceable gate. The
  frozen golden bundles stay store-based (Alec's Dec 10 call, recorded
  in RUST-09): ``--goldens-dir``/``LUVATRIX_PARITY_GOLDENS_DIR`` floors
  run wherever the bundle lives, CI keeps gate machinery + the
  differential band on in-repo fixtures;
- fail-closed per requested backend: a lane that cannot run reports
  itself (nonzero exit, actionable text naming the D6 fallback); the
  gate never vacuously passes;
- the page runs live negative probes for the stage F fetch guards:
  cross-origin resources are refused before any request, and payloads
  over the byte caps are refused mid-stream;
- fonts ride the FFL boundary: font bytes come from explicit
  ``LUVATRIX_FONT_DIRS`` (served same-origin, registered by file name —
  the same policy the native bridge uses); nothing is repo-vendored.

Usage (differential on an in-repo fixture)::

    uv run python tools/web_scene_gate.py \\
        --document path/to/document.json --frame-id 2:1 \\
        --backend webgl2 [--max-mae 1.75]

Evidence is numeric/text only — no images.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import time as _time_module

time_sleep = _time_module.sleep

ROOT = Path(__file__).resolve().parents[1]

# The wasm-vs-CPU differential band on the in-repo AA+shadow fixture —
# the same band RUST-09's rust-vs-cpu differential pins (the wasm build is
# the same wgpu renderer; the band absorbs SDF edge antialiasing).
GATE_WASM_DIFFERENTIAL_MAE_MAX = 1.75

WASM_BACKENDS = ("webgpu", "webgl2")

# Fetch bounding the glue enforces (mirrored so the gate page input and
# the glue can never disagree).
SCENE_MAX_BYTES = 8 * 1024 * 1024
ASSET_MAX_BYTES = 32 * 1024 * 1024

RESULT_MARKER = "luvatrix-web-gate-result"
ERROR_MARKER = "luvatrix-web-gate-error"


class WebSceneGateError(RuntimeError):
    """The gate failed for a reason the caller can act on."""


def _load_parity_metric() -> Callable[..., dict[str, float | int]]:
    """Import ``compare_frames`` from the #411 parity gate by path — one
    metric implementation, never a JS-side re-derivation."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "figma_parity_gate_for_web", ROOT / "tools" / "figma_parity_gate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.compare_frames


# ── stage F: secret scanning ────────────────────────────────────────────────

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("github token", re.compile(rb"gh[pousr]_[A-Za-z0-9]{16,}")),
    ("aws access key id", re.compile(rb"AKIA[0-9A-Z]{16}")),
    ("figma token", re.compile(rb"figd_[A-Za-z0-9_-]{20,}")),
    ("stripe secret key", re.compile(rb"[ps]k_(live|test)_[A-Za-z0-9]{16,}")),
    ("slack token", re.compile(rb"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private key", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)


def scan_bytes_for_secrets(data: bytes) -> list[str]:
    """Scan wasm/JS bytes for credential shapes. Env variable *names* and
    ordinary strings are configuration surface, not credentials — only
    token-shaped material is flagged."""
    findings: list[str] = []
    for label, pattern in _SECRET_PATTERNS:
        match = pattern.search(data)
        if match:
            findings.append(f"{label}: {match.group(0)[:24].decode('ascii', 'replace')}...")
    return findings


def scan_wasm_bundle_for_secrets(bundle_dir: str | Path) -> list[str]:
    """Stage F on the real artifact: the wasm binary and its glue JS must
    carry no credential shapes."""
    findings: list[str] = []
    bundle = Path(bundle_dir)
    for candidate in bundle.iterdir():
        if candidate.suffix not in {".wasm", ".js"} or not candidate.is_file():
            continue
        bundle_findings = scan_bytes_for_secrets(candidate.read_bytes())
        findings.extend(f"{candidate.name}: {finding}" for finding in bundle_findings)
    return findings


# ── the wasm bundle build ──────────────────────────────────────────────────


def build_wasm_bundle(out_dir: str | Path, *, release: bool = True, force: bool = False) -> Path:
    """Build the wasm-bindgen ``--target web`` bundle into ``out_dir``:
    ``luvatrix_web.js`` + ``luvatrix_web_bg.wasm`` + the committed glue
    ``luvatrix-scene-runtime.js``. Idempotent: an existing complete
    bundle is reused unless ``force`` (or ``LUVATRIX_WASM_REBUILD=1``).

    Requires the wasm32-unknown-unknown target on the 1.95 toolchain and
    ``wasm-bindgen-cli`` 0.2.130 (the crate's pinned wasm-bindgen
    version) on PATH; fails closed with an actionable hint otherwise.
    """
    out_path = Path(out_dir)
    complete = (
        out_path / "luvatrix_web.js",
        out_path / "luvatrix_web_bg.wasm",
        out_path / "luvatrix-scene-runtime.js",
    )
    if not force and os.environ.get("LUVATRIX_WASM_REBUILD", "") != "1":
        if all(part.exists() for part in complete):
            return out_path

    rust_dir = ROOT / "rust"
    profile = "release" if release else "debug"
    cargo = shutil.which("cargo")
    if cargo is None:
        raise WebSceneGateError(
            "the wasm gate needs cargo on PATH (install the 1.95 toolchain: "
            "rustup toolchain install 1.95.0 && rustup target add "
            "wasm32-unknown-unknown --toolchain 1.95.0)"
        )
    bindgen = shutil.which("wasm-bindgen")
    if bindgen is None:
        raise WebSceneGateError(
            "the wasm gate needs wasm-bindgen-cli 0.2.130 on PATH: "
            "cargo +1.95.0 install wasm-bindgen-cli --version 0.2.130 --locked"
        )
    build = subprocess.run(
        [
            "cargo",
            "+1.95.0",
            "build",
            "-p",
            "luvatrix-web",
            "--target",
            "wasm32-unknown-unknown",
            "--features",
            "webgl",
            "--profile",
            profile,
        ],
        cwd=rust_dir,
        check=False,
        capture_output=True,
        text=True,
    )
    if build.returncode != 0:
        raise WebSceneGateError(
            f"the wasm32 build of the runtime failed (the wasm lane cannot run):\n"
            f"{build.stderr[-2000:]}"
        )
    out_path.mkdir(parents=True, exist_ok=True)
    bindgen_run = subprocess.run(
        [
            bindgen,
            "--target",
            "web",
            "--out-dir",
            str(out_path),
            str(rust_dir / "target" / "wasm32-unknown-unknown" / profile / "luvatrix_web.wasm"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if bindgen_run.returncode != 0:
        raise WebSceneGateError(
            f"wasm-bindgen failed (version must match the crate pin 0.2.130):\n"
            f"{bindgen_run.stderr[-2000:]}"
        )
    shutil.copy2(
        rust_dir / "shells" / "web" / "js" / "luvatrix-scene-runtime.js",
        out_path / "luvatrix-scene-runtime.js",
    )
    return out_path


# ── gate input preparation ──────────────────────────────────────────────────


@dataclass(frozen=True)
class GateInput:
    backend: str
    width: int
    height: int
    scene_document_json: str
    assets: tuple[dict[str, Any], ...] = ()
    fonts: tuple[dict[str, str], ...] = ()
    asset_payloads: tuple[tuple[str, int, int, bytes], ...] = ()
    font_payloads: tuple[tuple[str, bytes], ...] = ()
    scene_max_bytes: int = SCENE_MAX_BYTES
    asset_max_bytes: int = ASSET_MAX_BYTES
    frame: Any = None
    skipped_nodes: tuple[str, ...] = ()
    strokes_drawn: bool = False


# The wasm export a stroke-capable runtime advertises (`supports_strokes`
# in rust/shells/web). The Python probe scans the built bundle's wasm
# binary for the symbol: wasm export names ride the binary as plain
# strings, so absence is proof an older bundle cannot draw strokes.
_STROKE_CAPABILITY_EXPORT = b"supports_strokes"


def wasm_bundle_draws_strokes(bundle_dir: str | Path | None) -> bool:
    """Probe the built wasm bundle for the stroke capability export.

    Fail-closed: no bundle, no wasm binary, or no export means stroke
    capability cannot be proven, so the caller keeps the zeroing
    substitution with skipped evidence.
    """
    if bundle_dir is None:
        return False
    wasm = Path(bundle_dir) / "luvatrix_web_bg.wasm"
    if not wasm.is_file():
        return False
    return _STROKE_CAPABILITY_EXPORT in wasm.read_bytes()


def _map_document_frame(
    document: Mapping[str, Any],
    frame_id: str,
    *,
    assets: Mapping[str, str] | None = None,
    asset_loader: Callable[[str], Any] | None = None,
) -> tuple[Any, Any]:
    """Map a Figma REST document to the scene frame the way the rust and
    cpu lanes do (the same mapping the #411 gate uses)."""
    from dataclasses import replace

    from luvatrix_core.core.figma_document import parse_figma_document
    from luvatrix_core.core.figma_scene import map_figma_frame_to_scene
    from luvatrix_core.core.scene_graph import ImageNode

    parsed = parse_figma_document(document)
    root = parsed.find_by_id(frame_id)
    if root is None:
        raise WebSceneGateError(f"frame `{frame_id}` not found in document")
    mapping = map_figma_frame_to_scene(root, assets=assets)
    frame = mapping.frame
    if asset_loader is not None:
        loaded: list[Any] = []
        changed = False
        for node in frame.nodes:
            if isinstance(node, ImageNode) and node.rgba is None:
                loaded.append(replace(node, rgba=asset_loader(node.image_id)))
                changed = True
            else:
                loaded.append(node)
        if changed:
            frame = replace(frame, nodes=tuple(loaded))
    return frame, mapping


def prepare_gate_input(
    document: Mapping[str, Any],
    frame_id: str,
    *,
    backend: str = "webgl2",
    assets: Mapping[str, str] | None = None,
    asset_loader: Callable[[str], Any] | None = None,
    font_dirs: Sequence[str | Path] = (),
    wasm_bundle_dir: str | Path | None = None,
) -> GateInput:
    """Prepare everything the gate page needs: the mapped scene v0 JSON
    (byte-identical source for both lanes), the asset payload manifest
    (bytes travel in .bin files, never inline), and the font wire (FFL
    boundary: bytes from explicit dirs only).

    Strokes are conditional on the wasm bundle's advertised capability:
    when ``wasm_bundle_dir`` names a bundle whose wasm exports
    ``supports_strokes``, the strokes stay on the wire (weight AND
    alignment) so the gate compares drawn strokes; without proof of the
    capability (no bundle, no export) the fail-closed zeroing
    substitution applies and the skipped strokes are recorded as
    evidence. ``wasm_bundle_dir`` defaults to the canonical built-bundle
    path when the bundle exists; callers that run the browser lane build
    the bundle first (``run_web_scene_gate`` does) so the probe sees the
    real runtime.
    """
    if backend not in WASM_BACKENDS:
        raise ValueError(
            f"unknown wasm lane `{backend}`: expected one of {WASM_BACKENDS}; "
            "'canvas2d' means staying on the existing Canvas2D JS renderer "
            "(the D6 last resort, not a parity lane)"
        )
    import numpy as np

    from luvatrix_core.core.scene_format import dumps_document
    from luvatrix_core.core.scene_graph import ImageNode

    if wasm_bundle_dir is None:
        canonical = ROOT / "rust" / "target" / "wasm-bundle"
        wasm_bundle_dir = canonical if (canonical / "luvatrix_web_bg.wasm").is_file() else None
    strokes_drawn = wasm_bundle_draws_strokes(wasm_bundle_dir)

    frame, _mapping = _map_document_frame(
        document, frame_id, assets=assets, asset_loader=asset_loader
    )

    # The wasm runtime's stroke capability is conditional (the native
    # gate's twin contract): a stroke-capable bundle draws them, so the
    # wire keeps the strokes and the gate compares them; a fill-only
    # bundle (or none at all — capability unprovable) gets each node's
    # fill with the stroke zeroed and the skipped strokes recorded as
    # evidence. The CPU reference keeps the strokes either way (the thin
    # lines ride inside the band, exactly like the native gate's
    # rust-vs-cpu differential).
    from dataclasses import replace as _replace

    from luvatrix_core.core.scene_graph import CircleNode as _CircleNode
    from luvatrix_core.core.scene_graph import RoundedRectNode as _RoundedRectNode

    skipped_nodes: list[str] = []
    wire_nodes: list[Any] = []
    for node in frame.nodes:
        if (
            not strokes_drawn
            and isinstance(node, (_RoundedRectNode, _CircleNode))
            and float(node.stroke_width) > 0.0
        ):
            skipped_nodes.append(f"{type(node).__name__}(stroke)")
            wire_nodes.append(_replace(node, stroke_width=0.0))
        else:
            wire_nodes.append(node)
    wire_frame = _replace(frame, nodes=tuple(wire_nodes))
    scene_payload = json.loads(dumps_document(wire_frame))

    # Payload-backed image nodes become opaque synthetic keys in the wire
    # scene: the runtime's asset table rejects path-bearing ids (the
    # bridge's fail-closed opaque-key contract, mirrored here — and
    # payload-less image nodes drop from the wire the same way the bridge
    # drops them). Payload bytes travel in .bin files, never inline.
    asset_entries: list[dict[str, Any]] = []
    payloads: list[tuple[str, int, int, bytes]] = []
    payload_keys: dict[int, str] = {}
    for position, node in enumerate(frame.nodes):
        if isinstance(node, ImageNode) and node.rgba is not None:
            rgba_array = np.asarray(node.rgba, dtype=np.uint8)
            height, width = rgba_array.shape[0], rgba_array.shape[1]
            synthetic = f"wasm-asset-{position:04d}"
            payload_keys[position] = synthetic
            safe = f"asset-{position:04d}.bin"
            asset_entries.append(
                {
                    "id": synthetic,
                    "width": width,
                    "height": height,
                    "bin": f"assets/{safe}",
                }
            )
            payloads.append((safe, width, height, rgba_array.tobytes()))
    surviving_nodes = []
    # One loop, one position scale: the wire nodes serialize from the
    # same node list (stroke substitution preserves order and count), so
    # each wire node pairs with its own frame node — payload-backed
    # images keep the synthetic id carrying THEIR payload, payload-less
    # image nodes drop (the bridge contract), and the two scales can
    # never diverge (the RUST-12 Bugbot HIGH finding: keying payloads by
    # global node index while counting image ordinals silently dropped
    # and cross-wired assets).
    for global_index, (wire_node, source_node) in enumerate(
        zip(scene_payload["frame"]["nodes"], frame.nodes, strict=True)
    ):
        if isinstance(source_node, ImageNode):
            synthetic = payload_keys.get(global_index)
            if synthetic is not None:
                wire_node["image_id"] = synthetic
                surviving_nodes.append(wire_node)
        else:
            surviving_nodes.append(wire_node)
    scene_payload["frame"]["nodes"] = surviving_nodes
    scene_json = json.dumps(scene_payload, indent=2, ensure_ascii=False, allow_nan=False)

    fonts: list[dict[str, str]] = []
    font_payloads: list[tuple[str, bytes]] = []
    for font_dir in font_dirs:
        font_path = Path(font_dir)
        if not font_path.is_dir():
            continue
        for font_file in sorted(font_path.iterdir()):
            if font_file.suffix.lower() not in {".ttf", ".otf"}:
                continue
            fonts.append({"name": font_file.name, "url": f"fonts/{font_file.name}"})
            font_payloads.append((font_file.name, font_file.read_bytes()))

    return GateInput(
        backend=backend,
        width=int(frame.logical_width),
        height=int(frame.logical_height),
        scene_document_json=scene_json,
        assets=tuple(asset_entries),
        fonts=tuple(fonts),
        asset_payloads=tuple(payloads),
        font_payloads=tuple(font_payloads),
        frame=frame,
        skipped_nodes=tuple(skipped_nodes),
        strokes_drawn=strokes_drawn,
    )


def load_asset_rgba(path: str | Path) -> Any:
    """Decode an image asset into an HxWx4 uint8 array (shared with the
    #411 gate's loader contract)."""
    import numpy as np
    from PIL import Image

    return np.asarray(Image.open(path).convert("RGBA"), dtype=np.uint8)


# ── the gate page ───────────────────────────────────────────────────────────

_GATE_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>luvatrix web scene gate</title>
</head>
<body>
<pre id="{result_marker}"></pre>
<pre id="{error_marker}"></pre>
<script type="module">
import init from "./wasm/luvatrix_web.js";
import {{ SceneRuntime }} from "./wasm/luvatrix_web.js";
import {{
  assertSameOrigin, fetchBounded, SCENE_MAX_BYTES,
}} from "./runtime/luvatrix-scene-runtime.js";

const resultNode = document.getElementById({result_id});
const errorNode = document.getElementById({error_id});
const stage = (message) => {{ errorNode.textContent = "stage: " + message; }};

// The driver awaits this promise over the DevTools protocol
// (Runtime.evaluate + awaitPromise); the DOM markers are the debugging
// fallback for a plain --dump-dom run.
globalThis.__luvatrixGateOutcome = (async () => {{
  const input = await (await fetch("./gate-input.json", {{ cache: "no-store" }})).json();
  stage("input-fetched");
  await init();
  stage("wasm-ready");
  const runtime = await SceneRuntime.connect(input.backend, input.width, input.height);
  stage(`connected backend=${{runtime.backend()}} adapter=${{runtime.adapter_name()}}`);

  const probes = {{}};
  // Negative probe: a cross-origin URL is refused before any request.
  const crossOriginUrl = `${{location.protocol}}//${{location.hostname}}:9/scene.json`;
  try {{
    assertSameOrigin(crossOriginUrl);
    probes.cross_origin_refused = false;
  }} catch (error) {{
    probes.cross_origin_refused = true;
  }}
  // Negative probe: a payload over the byte cap is refused.
  try {{
    await fetchBounded("./probe-oversize.bin", SCENE_MAX_BYTES);
    probes.oversize_refused = false;
  }} catch (error) {{
    probes.oversize_refused = true;
  }}

  const sceneBytes = await fetchBounded(input.scene_url, input.scene_max_bytes);
  const sceneJson = new TextDecoder().decode(sceneBytes);

  // Fonts and asset payloads install before the first present: text
  // nodes need font sources and image nodes need table payloads, and the
  // runtime fails closed without them.
  for (const font of input.fonts) {{
    const bytes = await fetchBounded(font.url, input.asset_max_bytes);
    await runtime.add_font_bytes(font.name, bytes);
  }}
  stage("fonts-installed");
  for (const entry of input.assets) {{
    const bytes = await fetchBounded(entry.bin, input.asset_max_bytes);
    await runtime.insert_asset(entry.id, entry.width, entry.height, bytes);
  }}
  stage("assets-installed");

  await runtime.present_scene(sceneJson);
  stage("presented");
  const rgba = await runtime.read_rgba();
  stage("read");
  let binary = "";
  const chunk = 0x8000;
  for (let offset = 0; offset < rgba.length; offset += chunk) {{
    binary += String.fromCharCode.apply(null, rgba.subarray(offset, offset + chunk));
  }}
  const outcome = {{
    status: "ok",
    backend: runtime.backend(),
    adapter: runtime.adapter_name(),
    checksum: SceneRuntime.fnv1a64Bytes(rgba),
    rgba_base64: btoa(binary),
    probes,
  }};
  resultNode.textContent = JSON.stringify(outcome);
  return outcome;
}})().catch((error) => ({{
  status: "error",
  message: String(error && error.stack || error),
}}));
</script>
</body>
</html>
"""


def _write_gate_dir(serve_dir: Path, gate_input: GateInput) -> None:
    serve_dir.mkdir(parents=True, exist_ok=True)
    bundle = build_wasm_bundle(ROOT / "rust" / "target" / "wasm-bundle")
    wasm_dir = serve_dir / "wasm"
    wasm_dir.mkdir(exist_ok=True)
    for name in ("luvatrix_web.js", "luvatrix_web_bg.wasm"):
        shutil.copy2(bundle / name, wasm_dir / name)
    runtime_dir = serve_dir / "runtime"
    runtime_dir.mkdir(exist_ok=True)
    shutil.copy2(
        bundle / "luvatrix-scene-runtime.js",
        runtime_dir / "luvatrix-scene-runtime.js",
    )
    (serve_dir / "scene.json").write_text(gate_input.scene_document_json, encoding="utf-8")
    assets_dir = serve_dir / "assets"
    assets_dir.mkdir(exist_ok=True)
    for safe_name, width, height, rgba in gate_input.asset_payloads:
        (assets_dir / safe_name).write_bytes(rgba)
        _ = (width, height)
    fonts_dir = serve_dir / "fonts"
    if gate_input.font_payloads:
        fonts_dir.mkdir(exist_ok=True)
        for name, payload in gate_input.font_payloads:
            (fonts_dir / name).write_bytes(payload)
    # The oversize probe payload: one byte over the scene cap.
    probe = serve_dir / "probe-oversize.bin"
    probe.write_bytes(b"0" * (SCENE_MAX_BYTES + 1))
    input_payload = {
        "backend": gate_input.backend,
        "width": gate_input.width,
        "height": gate_input.height,
        "scene_url": "./scene.json",
        "scene_max_bytes": gate_input.scene_max_bytes,
        "asset_max_bytes": gate_input.asset_max_bytes,
        "assets": list(gate_input.assets),
        "fonts": list(gate_input.fonts),
    }
    (serve_dir / "gate-input.json").write_text(json.dumps(input_payload), encoding="utf-8")
    page = _GATE_PAGE.format(
        result_marker=RESULT_MARKER,
        error_marker=ERROR_MARKER,
        result_id=json.dumps(RESULT_MARKER),
        error_id=json.dumps(ERROR_MARKER),
    )
    (serve_dir / "gate.html").write_text(page, encoding="utf-8")


# ── the Chrome driver (DevTools protocol via Node's native WebSocket) ───────


def _chrome_binary() -> str:
    for candidate in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    raise WebSceneGateError(
        "the wasm gate needs headless Chrome on PATH (google-chrome / chromium)"
    )


def _node_binary() -> str:
    resolved = shutil.which("node")
    if resolved is None:
        raise WebSceneGateError(
            "the wasm gate drives headless Chrome over the DevTools protocol with "
            "Node's native WebSocket (Node >= 21); install Node on PATH"
        )
    return resolved


def _chrome_flags(backend: str, *, disable_gpu_backend: bool = False) -> list[str]:
    flags = [
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu-sandbox",
        "--remote-debugging-port=0",
        "--window-size=800,600",
    ]
    if disable_gpu_backend:
        return flags + [
            "--disable-webgl",
            "--disable-features=WebGPU,Vulkan",
        ]
    # SwiftShader software GPU for both wasm lanes.
    flags += [
        "--enable-unsafe-swiftshader",
        "--use-angle=swiftshader",
        "--ignore-gpu-blocklist",
    ]
    if backend == "webgpu":
        flags += [
            "--enable-unsafe-webgpu",
            "--enable-features=Vulkan,DefaultDeviceLostWebGPU",
        ]
    return flags


def _run_chrome_gate(
    url: str, backend: str, *, disable_gpu_backend: bool = False, timeout_seconds: int = 300
) -> dict[str, Any]:
    """Launch headless Chrome on the lane's flags, drive the gate page over
    the DevTools protocol (a fresh ``--user-data-dir`` profile: a reused
    profile can leave tab navigation wedged), return the page's outcome
    JSON. Fail closed on any driver problem — the gate never passes on a
    broken driver."""
    profile_dir = Path(tempfile.mkdtemp(prefix="luvatrix_web_chrome_"))
    try:
        chrome = subprocess.Popen(
            [
                _chrome_binary(),
                *_chrome_flags(backend, disable_gpu_backend=disable_gpu_backend),
                f"--user-data-dir={profile_dir}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            devtools_port: int | None = None
            import time

            deadline = time.monotonic() + 30.0
            assert chrome.stderr is not None
            while time.monotonic() < deadline and devtools_port is None:
                line = chrome.stderr.readline()
                if not line:
                    if chrome.poll() is not None:
                        break
                    continue
                match = re.search(r"ws://127\.0\.0\.1:(\d+)/devtools/browser/", line)
                if match:
                    devtools_port = int(match.group(1))
            if devtools_port is None:
                raise WebSceneGateError(
                    f"headless Chrome did not expose a DevTools endpoint for the "
                    f"{backend} lane (chrome exit: {chrome.poll()})"
                )
            driver = subprocess.run(
                [
                    _node_binary(),
                    str(ROOT / "tools" / "web_scene_gate_driver.mjs"),
                    f"http://127.0.0.1:{devtools_port}",
                    url,
                    str(timeout_seconds),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout_seconds + 60,
            )
        finally:
            chrome.terminate()
            try:
                chrome.wait(timeout=10)
            except subprocess.TimeoutExpired:
                chrome.kill()
                chrome.wait()
        if driver.returncode != 0:
            message = (driver.stdout + driver.stderr).strip()
            raise WebSceneGateError(
                f"the wasm {backend} lane could not run inside headless Chrome: "
                f"{message[:800] or 'the driver exited nonzero'} "
                "(fall back per D6: the existing Canvas2D JS renderer stays the "
                "browser-side last resort; the parity gate is fail-closed, a lane "
                "that cannot run never passes)"
            )
        try:
            return json.loads(driver.stdout)
        except json.JSONDecodeError as error:
            raise WebSceneGateError(
                f"the gate driver returned malformed output for the {backend} lane: "
                f"{driver.stdout[:400]!r} ({error})"
            )
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)


# ── the gate ───────────────────────────────────────────────────────────────


def run_web_scene_gate(
    document: Mapping[str, Any],
    frame_id: str,
    *,
    backend: str = "webgl2",
    assets: Mapping[str, str] | None = None,
    asset_loader: Callable[[str], Any] | None = None,
    font_dirs: Sequence[str | Path] = (),
    max_mae: float = GATE_WASM_DIFFERENTIAL_MAE_MAX,
    force_backend_unavailable: bool = False,
) -> dict[str, Any]:
    """Render one mapped frame through the wasm lane inside headless
    Chrome and gate it numerically against the CPU rasterizer.

    Fails closed (``WebSceneGateError``) when the requested lane cannot
    run — the error names the lane and the D6 fallback; a lane that did
    not run never passes. ``force_backend_unavailable`` launches Chrome
    with the lane hard-disabled, for exercising the fail-closed contract.
    """
    if backend not in WASM_BACKENDS:
        raise ValueError(
            f"unknown wasm lane `{backend}`: expected one of {WASM_BACKENDS}"
        )
    import numpy as np

    # Build the wasm bundle BEFORE preparing the input: the stroke
    # capability probe reads the bundle's wasm exports, so the substitution
    # decision must see the real runtime the browser lane will run.
    build_wasm_bundle(ROOT / "rust" / "target" / "wasm-bundle")

    gate_input = prepare_gate_input(
        document,
        frame_id,
        backend=backend,
        assets=assets,
        asset_loader=asset_loader,
        font_dirs=font_dirs,
    )

    from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame

    reference = rasterize_scene_frame(gate_input.frame)

    with tempfile.TemporaryDirectory(prefix="luvatrix_web_gate_") as tmp:
        serve_dir = Path(tmp) / "gate"
        _write_gate_dir(serve_dir, gate_input)

        # Headless-Chrome tab navigation proved flaky against a
        # ThreadingHTTPServer in this environment; the gate serves the
        # same tree with a stock `python -m http.server` subprocess on a
        # reserved port (same-origin, loopback-only).
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = int(reserve.getsockname()[1])
        server = subprocess.Popen(
            [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
             "--directory", str(serve_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            import urllib.request

            for _ in range(50):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/gate.html", timeout=1):
                        break
                except OSError:
                    time_sleep(0.1)
            else:
                raise WebSceneGateError("the gate's static server did not come up")
            url = f"http://127.0.0.1:{port}/gate.html"
            outcome = _run_chrome_gate(url, backend, disable_gpu_backend=force_backend_unavailable)
        finally:
            server.terminate()
            server.wait(timeout=10)

    if outcome.get("status") == "error":
        raise WebSceneGateError(
            f"the wasm {backend} lane could not run: {outcome.get('message', '')[:800]} "
            "(fall back per D6: the existing Canvas2D JS renderer stays the "
            "browser-side last resort; the parity gate is fail-closed, a lane "
            "that cannot run never passes)"
        )
    if outcome.get("status") != "ok":
        raise WebSceneGateError(
            f"the wasm {backend} lane reported failure: {json.dumps(outcome)[:500]}"
        )
    if outcome.get("backend") != backend:
        raise WebSceneGateError(
            f"the requested {backend} lane did not run: the page connected "
            f"{outcome.get('backend')!r} instead — the gate is fail-closed per "
            "requested backend (D6 order is applied by the caller, never "
            "silently substituted)"
        )
    if force_backend_unavailable:
        raise WebSceneGateError(
            f"the wasm {backend} lane ran although it was requested disabled — "
            "the fail-closed probe is broken"
        )

    rgba = np.frombuffer(base64.b64decode(outcome["rgba_base64"]), dtype=np.uint8)
    render = rgba.reshape(gate_input.height, gate_input.width, 4)

    compare_frames = _load_parity_metric()
    metrics = compare_frames(render, reference, text_boxes=[], tolerance=8)
    if max_mae is not None and float(metrics["mae"]) > max_mae:
        raise WebSceneGateError(
            f"the wasm {backend} lane exceeded the differential band: "
            f"mae={metrics['mae']:.4f} > {max_mae} ({json.dumps(metrics)})"
        )

    return {
        "differential": True,
        "engines": [f"wasm-{backend}", "cpu"],
        "backend": backend,
        "metrics": metrics,
        "per_engine": {
            f"wasm-{backend}": {
                "engine": f"wasm-{backend}",
                "backend": outcome["backend"],
                "adapter": outcome["adapter"],
                "checksum": int(outcome["checksum"], 16),
                "skipped_nodes": list(gate_input.skipped_nodes),
                "strokes_drawn": gate_input.strokes_drawn,
            },
            "cpu": {"engine": "cpu"},
        },
        "probes": outcome["probes"],
        "scene_stats": {"width": gate_input.width, "height": gate_input.height},
        "reference_mae": compare_frames(render, reference, text_boxes=[], tolerance=8)["mae"],
        "_rgba_base64": outcome["rgba_base64"],
        "_frame_dims": (gate_input.width, gate_input.height),
    }


# ── CLI ─────────────────────────────────────────────────────────────────────


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Headless-Chrome numeric gate for the wasm32 Luvatrix runtime: "
            "the wasm lane (webgpu or webgl2, the D6 fallback chain) renders "
            "a mapped frame and gates the pairwise MAE against the CPU "
            "rasterizer."
        )
    )
    parser.add_argument("--document", required=True, help="Path to the Figma REST document JSON")
    parser.add_argument("--frame-id", required=True, help="The frame id to map and render")
    parser.add_argument(
        "--backend",
        required=True,
        choices=WASM_BACKENDS,
        help=(
            "The D6 lane to gate: webgpu first, then webgl2. 'canvas2d' (the "
            "existing Canvas2D JS renderer) is the browser-side last resort, "
            "not a parity lane."
        ),
    )
    parser.add_argument(
        "--max-mae",
        type=float,
        default=GATE_WASM_DIFFERENTIAL_MAE_MAX,
        help="The pairwise MAE band the gate enforces (default 1.75).",
    )
    args = parser.parse_args(argv)

    document = json.loads(Path(args.document).read_text(encoding="utf-8"))
    font_dirs = [
        Path(part)
        for part in os.environ.get("LUVATRIX_FONT_DIRS", "").split(os.pathsep)
        if part
    ]
    try:
        result = run_web_scene_gate(
            document,
            args.frame_id,
            backend=args.backend,
            font_dirs=font_dirs,
            max_mae=args.max_mae,
        )
    except (WebSceneGateError, ValueError) as error:
        print(json.dumps({"gate": "failed", "error": str(error)[:1000]}, indent=2))
        return 1
    print(
        json.dumps(
            {
                "gate": "passed",
                "backend": result["backend"],
                "engines": result["engines"],
                "metrics": result["metrics"],
                "per_engine": result["per_engine"],
                "probes": result["probes"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())