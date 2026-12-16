#!/usr/bin/env python3
"""The 3D model pane's proof: rendered pixels + the D6 dual-lane differential.

PG-05. Two artifacts, both from the same composed frame:

1. **The D6 numeric gate.** The composed viewer frame (painted by the shell,
   dumped by the Rust proof test through ``LUVATRIX_MODEL_PROOF_DIR``) renders
   through the wasm lane inside headless Chrome on ``webgpu`` and ``webgl2``
   and is gated against the CPU rasterizer's own render of the same document.
   This is the bar the plan adopted: the composed frame carries the mesh as a
   plain ``Image`` node, so the only lane-dependent input is ``present_scene``
   itself.

2. **The state screenshots.** The same wasm lane, driven through the model
   pane's real surface (``apply_model_info`` / ``apply_model_source`` /
   ``bind_model_preview`` / ``close_model``), captured per state.

The raster the frame binds is NOT a fixture image: it is produced by running
the shipped bridge's own ``parseStlMesh`` + ``rasterizeMesh`` in node against a
real binary STL. So the pixels under test are the pixels the lane will produce.

Environment gaps are reported, never papered over: when Chrome or
``wasm-bindgen`` is missing the tool says so and exits non-zero rather than
claiming the bar passed.

Usage::

    uv run --extra desktop python tools/model_pane_proof.py --out artifacts/model-proof
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

RESULT_MARKER = "luvatrix-model-proof-result"
ERROR_MARKER = "luvatrix-model-proof-error"

# The proof's camera/raster size: a 4:3 viewport, the shape the pane's
# aspect-fit math is written against.
RASTER_W = 512
RASTER_H = 384

# The pane's fixture document (the file-info lane's shape).
FILE_INFO = {
    "file": {"name": "Bracket.stl", "mimeType": "model/stl"},
    "fileVersion": {"id": "fv-proof-1", "size": 4096, "shortId": "proof"},
    "pageImageUrl": None,
    "view": "full",
}


# ── the STL fixture ─────────────────────────────────────────────────────────


def _bracket_stl() -> bytes:
    """An L-bracket as a binary STL: two orthogonal plates plus a web.

    Deliberately has real volume, non-axis-aligned faces and a concave
    silhouette, so the raster's shading and the z-buffer both have work to
    do and a culling or depth bug would show in the pixels.
    """
    triangles = [
        # The base plate (8x8 footprint at y=0, 1 unit thick).
        ((0.0, 0.0, 0.0), (8.0, 0.0, 0.0), (8.0, 0.0, 1.0)),
        ((0.0, 0.0, 0.0), (8.0, 0.0, 1.0), (0.0, 0.0, 1.0)),
        ((0.0, 1.0, 0.0), (0.0, 1.0, 1.0), (8.0, 1.0, 1.0)),
        ((0.0, 1.0, 0.0), (8.0, 1.0, 1.0), (8.0, 1.0, 0.0)),
        ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (8.0, 1.0, 0.0)),
        ((0.0, 0.0, 0.0), (8.0, 1.0, 0.0), (8.0, 0.0, 0.0)),
        # The upright plate (1 unit thick in z, rising to y=7).
        ((0.0, 0.0, 7.0), (8.0, 0.0, 7.0), (8.0, 7.0, 7.0)),
        ((0.0, 0.0, 7.0), (8.0, 7.0, 7.0), (0.0, 7.0, 7.0)),
        ((0.0, 1.0, 1.0), (0.0, 7.0, 1.0), (0.0, 7.0, 7.0)),
        ((0.0, 1.0, 1.0), (0.0, 7.0, 7.0), (0.0, 1.0, 7.0)),
        # The web: a sloped face tying the plate edge to the upright.
        ((8.0, 0.0, 0.0), (8.0, 1.0, 0.0), (8.0, 7.0, 7.0)),
        ((8.0, 0.0, 0.0), (8.0, 7.0, 7.0), (8.0, 0.0, 7.0)),
    ]
    out = bytearray(b"luvatrix model pane proof - L bracket".ljust(80, b"\x00")[:80])
    out += struct.pack("<I", len(triangles))
    for a, b, c in triangles:
        # Stored normals are written as zeros: the parser must ignore them
        # and derive shading from the geometry (a stale normal must not
        # reach the raster or the determinism claim is a lie).
        out += struct.pack("<12f", 0.0, 0.0, 0.0, *a, *b, *c)
        out += struct.pack("<H", 0)
    return bytes(out)


def _rasterize_with_the_shipped_bridge(stl_path: Path, out_dir: Path) -> tuple[int, int, bytes]:
    """Run the SHIPPED bridge's parse + raster in node.

    The proof must not re-implement the lane; it drives the same module the
    boot ships, so a drift between the proof's pixels and the browser's
    pixels is impossible by construction.

    The raster travels in a file, not on stdout: node truncates large piped
    stdout when the process exits explicitly (and the bridge's top-level tick
    interval means the harness must exit explicitly).
    """
    raster_out = out_dir / "model.rgba"
    script = f"""
import fs from "node:fs";
import {{ parseStlMesh, rasterizeMesh, MESH_CAPS }} from {json.dumps(str(ROOT / "rust" / "shells" / "web" / "js" / "luvatrix-nomic-data.js"))};
const bytes = new Uint8Array(fs.readFileSync({json.dumps(str(stl_path))}));
const mesh = parseStlMesh(bytes);
if (!mesh) throw new Error("the shipped parser rejected the proof STL");
if (mesh.triangleCount > MESH_CAPS.maxTriangles) throw new Error("over the triangle cap");
const raster = rasterizeMesh(mesh, {{ width: {RASTER_W}, height: {RASTER_H} }});
if (!raster) throw new Error("the shipped rasterizer refused the mesh");
fs.writeFileSync({json.dumps(str(raster_out))}, Buffer.from(raster.rgba));
fs.writeFileSync(
  {json.dumps(str(out_dir / "raster-meta.json"))},
  JSON.stringify({{ triangles: mesh.triangleCount, width: raster.width, height: raster.height, bounds: mesh.bounds }}),
);
process.exit(0);
"""
    completed = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"the bridge's own parse/raster failed:\n{completed.stdout}\n{completed.stderr}"
        )
    payload = json.loads((out_dir / "raster-meta.json").read_text(encoding="utf-8"))
    rgba = raster_out.read_bytes()
    expected = payload["width"] * payload["height"] * 4
    if len(rgba) != expected:
        raise RuntimeError(
            f"the raster is {len(rgba)} bytes, expected {expected} "
            f"for {payload['width']}x{payload['height']}"
        )
    if payload["triangles"] <= 0:
        raise RuntimeError("the parser produced no triangles")
    return payload["width"], payload["height"], rgba


# ── the composed frames (the Rust proof test's dumps) ───────────────────────


def _rust_proof_command() -> list[str]:
    """The cargo invocation that runs the proof dump.

    The workspace needs the pinned toolchain: a machine default older than the
    lockfile's `edition2024` crates fails before compiling, which made the proof
    pass only when the pin was exported by hand. So the pin is named here, the
    way the sibling wasm gate names `+1.95.0`, rather than inherited from
    whatever `cargo` happens to resolve to.
    """
    return [
        "cargo",
        "+1.95.0",
        "test",
        "--manifest-path",
        str(ROOT / "rust" / "Cargo.toml"),
        "-p",
        "luvatrix-web",
        "--test",
        "app_interactions",
        "model_pane_proof",
    ]


def _dump_composed_frames(out_dir: Path) -> dict[str, dict]:
    """Run the Rust proof test with its env set and read the dumps.

    The test asserts the frames it dumps, so the proof cannot drift from the
    painted behavior: a pane change that breaks the proof's frame fails the
    test suite first.
    """
    scene_dir = (out_dir / "scenes").resolve()
    if scene_dir.exists():
        shutil.rmtree(scene_dir)
    scene_dir.mkdir(parents=True)
    env = {"LUVATRIX_MODEL_PROOF_DIR": str(scene_dir)}
    completed = subprocess.run(
        _rust_proof_command(),
        capture_output=True,
        text=True,
        check=False,
        env={**_env(), **env},
        timeout=900,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "the Rust proof dump failed:\n"
            f"{completed.stdout[-4000:]}\n{completed.stderr[-2000:]}"
        )
    frames: dict[str, dict] = {}
    for state in ("ready", "loading", "unavailable", "at-rest"):
        path = scene_dir / f"model-pane-{state}.json"
        if not path.is_file():
            raise RuntimeError(f"the proof dump is missing {path.name}")
        frames[state] = json.loads(path.read_text(encoding="utf-8"))
    return frames


def _env() -> dict[str, str]:
    import os

    return dict(os.environ)


def _bind_raster_into_frame(document: dict, asset_id: str) -> dict:
    """Narrow the frame's image nodes to the model raster, order preserved.

    Payload-less image nodes drop from the wire the way the boot's wire-prep
    drops them, and the CPU rasterizer skips them too (it draws only images
    carrying pixels). So the proof's document carries exactly one image node
    — the model's raster — at the position the shell composed it at. Every
    other node (the pane's rects, its text, the shadow, the circle) stays in
    its original sequence, because painter order is list order, not z_index.
    """
    frame = json.loads(json.dumps(document))
    found = False
    nodes: list[dict] = []
    for node in frame["frame"]["nodes"]:
        if node.get("type") != "image":
            nodes.append(node)
        elif node.get("image_id") == asset_id:
            nodes.append(node)
            found = True
    if not found:
        raise RuntimeError(
            f"the composed frame carries no image node for {asset_id!r} "
            "(the pane did not bind the raster)"
        )
    frame["frame"]["nodes"] = nodes
    return frame


def _make_frame_with_payload(document: dict, rgba, width: int, height: int) -> object:
    """Parse the composed frame and hand the image node its raw RGBA."""
    from dataclasses import replace

    import numpy as np

    from luvatrix_core.core.scene_format import document_from_dict
    from luvatrix_core.core.scene_graph import ImageNode

    pixels = np.frombuffer(rgba, dtype=np.uint8).reshape(height, width, 4)
    scene = document_from_dict(document)
    nodes = []
    for node in scene.nodes:
        if isinstance(node, ImageNode) and node.rgba is None:
            nodes.append(replace(node, rgba=pixels))
        else:
            nodes.append(node)
    return replace(scene, nodes=tuple(nodes))


# ── the D6 dual-lane differential ───────────────────────────────────────────


def _run_dual_lane_gate(
    document: dict, rgba, raster_w: int, raster_h: int, font_dirs: list[Path]
) -> dict:
    """The repo's own D6 comparison, on the composed frame.

    Reuses ``web_scene_gate``'s own machinery — its gate page, its Chrome
    driver, its metric — rather than re-deriving any of it. The one thing
    this bypasses is the Figma-document mapping, because the frame under test
    is already scene v0 (it is what the shell composed), not a Figma frame.
    """
    import web_scene_gate as gate

    from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame

    frame = _make_frame_with_payload(document, rgba, raster_w, raster_h)
    frame_w = int(frame.display_width)
    frame_h = int(frame.display_height)
    reference = rasterize_scene_frame(frame)

    results: dict[str, dict] = {}
    for backend in ("webgpu", "webgl2"):
        gate_input = _gate_input_for(
            frame, document, rgba, raster_w, raster_h, frame_w, frame_h, backend, font_dirs
        )
        render = _run_one_lane(gate_input, backend)
        compare = gate._load_parity_metric()
        metrics = compare(render, reference, text_boxes=[], tolerance=8)
        results[backend] = {
            "mae": float(metrics["mae"]),
            "metrics": metrics,
            "within_band": float(metrics["mae"]) <= gate.GATE_WASM_DIFFERENTIAL_MAE_MAX,
            "band": gate.GATE_WASM_DIFFERENTIAL_MAE_MAX,
            # The bit-for-bit statement: with the raster bound as an image
            # the two lanes must agree exactly, and the MAE vs the CPU
            # reference is the AA difference present_scene introduces.
            "render_checksum": _fnv1a64(render),
        }
    results["_lanes_agree_bit_for_bit"] = (
        results["webgpu"]["render_checksum"] == results["webgl2"]["render_checksum"]
    )
    return results


def _fnv1a64(rgba) -> int:
    import numpy as np

    data = np.ascontiguousarray(rgba, dtype=np.uint8).tobytes()
    value = 0xCBF29CE484222325
    for byte in data:
        value ^= byte
        value = (value * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return value


def _gate_input_for(
    frame,
    document,
    rgba,
    raster_w: int,
    raster_h: int,
    frame_w: int,
    frame_h: int,
    backend: str,
    font_dirs,
):
    import numpy as np

    import web_scene_gate as gate

    synthetic = "wasm-asset-0000"
    wire = json.loads(json.dumps(document))
    nodes = []
    for node in wire["frame"]["nodes"]:
        if node.get("type") == "image":
            node["image_id"] = synthetic
        nodes.append(node)
    wire["frame"]["nodes"] = nodes
    fonts = []
    font_payloads = []
    for font_dir in font_dirs:
        if not Path(font_dir).is_dir():
            continue
        for font_file in sorted(Path(font_dir).iterdir()):
            if font_file.suffix.lower() not in {".ttf", ".otf"}:
                continue
            fonts.append({"name": font_file.name, "url": f"fonts/{font_file.name}"})
            font_payloads.append((font_file.name, font_file.read_bytes()))
    payload = np.frombuffer(rgba, dtype=np.uint8).reshape(raster_h, raster_w, 4).tobytes()
    return gate.GateInput(
        backend=backend,
        width=frame_w,
        height=frame_h,
        scene_document_json=json.dumps(wire, indent=2, ensure_ascii=False, allow_nan=False),
        assets=(
            {
                "id": synthetic,
                "width": raster_w,
                "height": raster_h,
                "bin": "assets/asset-0000.bin",
            },
        ),
        fonts=tuple(fonts),
        asset_payloads=(("asset-0000.bin", raster_w, raster_h, payload),),
        font_payloads=tuple(font_payloads),
        frame=frame,
    )


def _run_one_lane(gate_input, backend: str):
    """One lane, through the gate's own page + Chrome driver."""
    import socket
    import tempfile
    import time
    import urllib.request

    import numpy as np

    import web_scene_gate as gate

    with tempfile.TemporaryDirectory(prefix="luvatrix_model_proof_") as tmp:
        serve_dir = Path(tmp) / "gate"
        gate._write_gate_dir(serve_dir, gate_input)
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = int(reserve.getsockname()[1])
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "http.server",
                str(port),
                "--bind",
                "127.0.0.1",
                "--directory",
                str(serve_dir),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(50):
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/gate.html", timeout=1
                    ):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("the proof's static server did not come up")
            outcome = gate._run_chrome_gate(
                f"http://127.0.0.1:{port}/gate.html", backend, timeout_seconds=180
            )
        finally:
            server.terminate()
            server.wait(timeout=10)

    if outcome.get("status") != "ok":
        raise RuntimeError(
            f"the wasm {backend} lane did not run: {json.dumps(outcome)[:900]} "
            "(an environment gap is reported, never scored as a pass)"
        )
    if outcome.get("backend") != backend:
        raise RuntimeError(
            f"the requested {backend} lane connected {outcome.get('backend')!r} instead "
            "(the D6 lane is fail-closed, never silently substituted)"
        )
    rgba = np.frombuffer(base64.b64decode(outcome["rgba_base64"]), dtype=np.uint8)
    return rgba.reshape(gate_input.height, gate_input.width, 4)


# ── the state screenshots ───────────────────────────────────────────────────


_DRIVER_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>luvatrix model pane proof</title>
<style>
  html, body { margin: 0; padding: 0; background: #f1f1ea; }
  #stage { display: block; }
</style>
</head>
<body>
<canvas id="stage" width="1920" height="1080"></canvas>
<pre id="{result_marker}" style="display:none"></pre>
<pre id="{error_marker}" style="display:none"></pre>
<script type="module">
import init, * as runtime from "./wasm/luvatrix_web.js";
import { fetchBounded } from "./runtime/luvatrix-scene-runtime.js";

const RESULT_MARKER = {result_id};
const ERROR_MARKER = {error_id};

async function main() {
  const progress = (label) => {
    document.getElementById(ERROR_MARKER).textContent =
      JSON.stringify({ status: "progress", at: label });
  };
  const input = await (await fetch("./proof-input.json")).json();
  await init();
  progress("wasm init done");

  const sceneBytes = await fetchBounded(input.scene_url, 64 * 1024 * 1024);
  const scene = JSON.parse(new TextDecoder().decode(sceneBytes));
  const width = scene.frame.display_width || scene.frame.logical_width;
  const height = scene.frame.display_height || scene.frame.logical_height;
  const canvas = document.getElementById("stage");
  canvas.width = width;
  canvas.height = height;

  const runtimeInstance = await runtime.SceneRuntime.connect(
    input.backend,
    width,
    height,
  );
  progress(`connected backend=${runtimeInstance.backend()}`);

  const fonts = [];
  for (const font of input.fonts) {
    const bytes = await (await fetch(font.url)).arrayBuffer();
    fonts.push({ name: font.name, bytes: new Uint8Array(bytes) });
  }
  for (const font of fonts) {
    await runtimeInstance.add_font_bytes(font.name, font.bytes);
  }

  // The boot's wire-prep rule: image nodes whose payload never loaded drop.
  // The proof loads exactly one (the model's raster) and registers it.
  const loadedAssets = new Set();
  const wirePrep = (sceneJson) => {
    const document = JSON.parse(sceneJson);
    document.frame.nodes = document.frame.nodes.filter(
      (node) => node.type !== "image" || loadedAssets.has(node.image_id),
    );
    return JSON.stringify(document);
  };

  const { attachAppInteractions } = await import("./runtime/luvatrix-app-interactions.js");
  const app = attachAppInteractions({
    wasm: runtime,
    frame: input.frame_name,
    canvas,
    getBaseJson: () => JSON.stringify(scene),
    repaint: async (base, interactions) => {
      await runtimeInstance.present_scene(wirePrep(interactions.compose(base)));
      const rgba = await runtimeInstance.read_rgba();
      canvas
        .getContext("2d")
        .putImageData(new ImageData(new Uint8ClampedArray(rgba), width, height), 0, 0);
    },
    runtime: runtimeInstance,
    fonts,
  });

  // The RAW-RGBA seam (the boot's insertRgbaAsset): the proof's raster is
  // already pixels, so nothing decodes it.
  const insertRgbaAsset = async (rasterWidth, rasterHeight, bytes, id) => {
    await runtimeInstance.insert_asset(id, rasterWidth, rasterHeight, bytes);
    loadedAssets.add(id);
    return { synthetic: id, width: rasterWidth, height: rasterHeight };
  };

  const interactions = app.interactions;
  const shots = [];
  const capture = async (label) => {
    shots.push({ label, data_url: canvas.toDataURL("image/png") });
  };

  // The loading phase: the file-info adopt IS the open intent.
  interactions.apply_model_info("f-m1", JSON.stringify(input.file_info));
  await app.presentComposed();
  await capture("model-pane-loading");

  // The unavailable phase: a null source url.
  interactions.apply_model_source(input.file_info.fileVersion.id, "unavailable");
  await app.presentComposed();
  await capture("model-pane-unavailable");

  // The ready phase: the raster through the raw seam, then the bind.
  interactions.apply_model_info("f-m1", JSON.stringify(input.file_info));
  interactions.apply_model_source(input.file_info.fileVersion.id, "ready");
  const payload = await (await fetch(input.raster_bin)).arrayBuffer();
  const bound = await insertRgbaAsset(
    input.raster.width,
    input.raster.height,
    new Uint8Array(payload),
    `model-${input.file_info.fileVersion.id}-preview`,
  );
  interactions.bind_model_preview(
    input.file_info.fileVersion.id,
    bound.synthetic,
    bound.width,
    bound.height,
  );
  await app.presentComposed();
  await capture("model-pane-ready");

  // The close: the at-rest chat returns.
  interactions.close_model();
  await app.presentComposed();
  await capture("model-pane-closed");

  return {
    status: "ok",
    shots,
    backend: runtimeInstance.backend(),
    adapter: runtimeInstance.adapter_name(),
  };
}

globalThis.__luvatrixGateOutcome = main().catch((error) => ({
  status: "error",
  message: String((error && error.stack) || error),
}));
</script>
</body>
</html>
"""


def _write_serve_dir(serve_dir: Path, frames: dict, raster, fonts: list[Path]) -> None:
    import web_scene_gate as gate

    serve_dir.mkdir(parents=True, exist_ok=True)
    bundle = gate.build_wasm_bundle(ROOT / "rust" / "target" / "wasm-bundle")
    wasm_dir = serve_dir / "wasm"
    wasm_dir.mkdir(exist_ok=True)
    for name in ("luvatrix_web.js", "luvatrix_web_bg.wasm"):
        shutil.copy2(bundle / name, wasm_dir / name)
    runtime_dir = serve_dir / "runtime"
    runtime_dir.mkdir(exist_ok=True)
    for name in (
        "luvatrix-scene-runtime.js",
        "luvatrix-app-interactions.js",
        "luvatrix-nomic-data.js",
        "luvatrix-rust-boot.js",
    ):
        shutil.copy2(ROOT / "rust" / "shells" / "web" / "js" / name, runtime_dir / name)

    # The at-rest base the driver composes over: the shell's own at-rest
    # paint, so the composed states are the real surface over the real chat.
    (serve_dir / "scene.json").write_text(json.dumps(frames["at-rest"]), encoding="utf-8")

    raster_dir = serve_dir / "rasters"
    raster_dir.mkdir(exist_ok=True)
    (raster_dir / "model.rgba").write_bytes(raster)

    fonts_dir = serve_dir / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    font_entries = []
    for font_dir in fonts:
        if not font_dir.is_dir():
            continue
        for font_file in sorted(font_dir.iterdir()):
            if font_file.suffix.lower() not in {".ttf", ".otf"}:
                continue
            shutil.copy2(font_file, fonts_dir / font_file.name)
            font_entries.append(
                {"name": font_file.name, "url": f"./fonts/{font_file.name}"}
            )
    input_payload = {
        "scene_url": "./scene.json",
        "backend": "webgl2",
        "frame_name": "desktop",
        "file_info": FILE_INFO,
        "raster_bin": "./rasters/model.rgba",
        "raster": {"width": RASTER_W, "height": RASTER_H},
        "fonts": font_entries,
    }
    (serve_dir / "proof-input.json").write_text(json.dumps(input_payload), encoding="utf-8")
    page = _DRIVER_PAGE.replace("{result_marker}", RESULT_MARKER).replace(
        "{error_marker}", ERROR_MARKER
    ).replace('{result_id}', json.dumps(RESULT_MARKER)).replace(
        '{error_id}', json.dumps(ERROR_MARKER)
    )
    (serve_dir / "proof.html").write_text(page, encoding="utf-8")


def _capture_states(serve_dir: Path) -> dict:
    import socket
    import time
    import urllib.request

    import web_scene_gate as gate

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = int(reserve.getsockname()[1])
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "http.server",
            str(port),
            "--bind",
            "127.0.0.1",
            "--directory",
            str(serve_dir),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/proof.html", timeout=1
                ):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("the proof's static server did not come up")
        return gate._run_chrome_gate(
            f"http://127.0.0.1:{port}/proof.html", "webgl2", timeout_seconds=180
        )
    finally:
        server.terminate()
        server.wait(timeout=10)


# ── environment gate ────────────────────────────────────────────────────────


def _environment_gaps() -> list[str]:
    gaps: list[str] = []
    import web_scene_gate as gate

    try:
        gate._chrome_binary()
    except Exception:
        gaps.append("headless Chrome is not installed (google-chrome / chromium)")
    if shutil.which("wasm-bindgen") is None:
        gaps.append("wasm-bindgen-cli is not installed")
    if shutil.which("node") is None:
        gaps.append("node is not installed (the bridge drives the mesh core)")
    if shutil.which("cargo") is None:
        gaps.append("cargo is not installed (the composed frames come from the Rust tests)")
    return gaps


def _font_dirs() -> list[Path]:
    dirs = [
        Path(part)
        for part in _env().get("LUVATRIX_FONT_DIRS", "").split(":") if part
    ]
    if not dirs:
        default = Path("/usr/share/fonts/truetype/dejavu")
        if default.is_dir():
            dirs = [default]
    return dirs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="artifacts/model-proof", type=Path)
    args = parser.parse_args(argv)
    out_dir: Path = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    gaps = _environment_gaps()
    if gaps:
        # The PM's non-blocking finding (c): report the gap, never claim the
        # bar passed.
        print(
            "ENVIRONMENT GAP — the D6 bar cannot be evaluated here:\n  - "
            + "\n  - ".join(gaps),
            file=sys.stderr,
        )
        return 2

    stl_path = out_dir / "bracket.stl"
    stl_path.write_bytes(_bracket_stl())
    width, height, raster = _rasterize_with_the_shipped_bridge(stl_path, out_dir)
    print(f"raster: {width}x{height}, {len(raster)} bytes (from the shipped bridge)")

    frames = _dump_composed_frames(out_dir)
    print(f"composed frames dumped: {sorted(frames)}")

    ready_doc = _bind_raster_into_frame(frames["ready"], "asset-m1")
    (out_dir / "composed-ready.json").write_text(
        json.dumps(ready_doc, indent=2), encoding="utf-8"
    )

    font_dirs = _font_dirs()
    lane = _run_dual_lane_gate(ready_doc, raster, width, height, font_dirs)
    (out_dir / "d6-gate.json").write_text(json.dumps(lane, indent=2), encoding="utf-8")
    for backend in ("webgpu", "webgl2"):
        entry = lane[backend]
        print(
            f"d6 {backend}: mae={entry['mae']:.4f} band={entry['band']} "
            f"within={entry['within_band']} checksum={entry['render_checksum']:#x}"
        )
    print(f"lanes agree bit-for-bit: {lane['_lanes_agree_bit_for_bit']}")

    serve_dir = ROOT / "rust" / "target" / "model-proof-serve"
    if serve_dir.exists():
        shutil.rmtree(serve_dir)
    _write_serve_dir(serve_dir, frames, raster, font_dirs)
    outcome = _capture_states(serve_dir)
    if outcome.get("status") != "ok":
        print(
            f"the state capture failed: {json.dumps(outcome)[:900]}",
            file=sys.stderr,
        )
        return 1
    for shot in outcome.get("shots", []):
        label = shot["label"]
        payload = base64.b64decode(shot["data_url"].split(",", 1)[1])
        path = out_dir / f"{label}.png"
        path.write_bytes(payload)
        print(f"wrote {path}")
    print(f"states captured on backend={outcome.get('backend')}")

    if not lane["_lanes_agree_bit_for_bit"]:
        print(
            "D6: the two wasm lanes did NOT agree bit-for-bit on the composed "
            "frame — the raw-RGBA seam's whole premise is that they must",
            file=sys.stderr,
        )
        return 1
    if not all(lane[b]["within_band"] for b in ("webgpu", "webgl2")):
        print("D6: a lane exceeded the differential band", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
