#!/usr/bin/env python3
"""Serve (and optionally prove) the standalone 2D viewer.

The standalone 2D viewer is the same wasm viewer the one-app shell
carries (Alec's Dec 16 direction): the ``viewer`` frame — a window whose
pane IS the window — booted by ``rust/shells/web/standalone``'s page,
with no Nomic bridge. A DXF opens entirely locally (the wasm-side parse
is the render); a PDF needs the drive-next render service, so the page
carries the honest notice and the ``?file=<fileId>`` deep link rides the
shared ``fetchPdfPages`` lane (same-origin deployments, or ``--api``).

Usage::

    uv run python tools/serve_2d_viewer_standalone.py [--port 8742] \
        [--api https://drive.example] [--file f-123] [--keep-open]

    # The rendered-pixels proof (headless Chrome against the served app):
    uv run python tools/serve_2d_viewer_standalone.py --proof out/dir
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

STANDALONE_DIR = ROOT / "rust" / "shells" / "web" / "standalone"
SAMPLE_DXF = STANDALONE_DIR / "samples" / "plan.dxf"

RESULT_MARKER = "luvatrix-viewer-proof-result"
ERROR_MARKER = "luvatrix-viewer-proof-error"

# The proof driver page: imports the SHIPPED standalone boot module (the
# same bootViewer the page runs), auto-opens the bundled sample drawing,
# draws a markup over the sheet the Notability way, and captures the
# canvas. The shipped viewer.html itself stays proof-free; the driver is
# the proof's own page over the same code.
_DRIVER_PAGE = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>luvatrix 2d viewer proof</title>
<style>html, body { margin: 0; background: #f1f1ea; } #stage { display: block; }</style>
</head>
<body>
<canvas id="stage" width="1280" height="800"></canvas>
<div id="notice" hidden></div>
<input id="file-input" type="file" accept=".pdf,.dxf" hidden>
<pre id="{result_marker}" style="display:none"></pre>
<pre id="{error_marker}" style="display:none"></pre>
<script type="module">
globalThis.__luvatrixViewerBootManual = true;
const { bootViewer } = await import("./luvatrix-viewer-main.js");

async function main() {
  const progress = (label) => {
    document.getElementById("{error_marker}").textContent =
      JSON.stringify({ status: "progress", at: label });
  };
  progress("booting the shipped viewer");
  const app = await bootViewer({
    canvas: document.getElementById("stage"),
    fileInput: document.getElementById("file-input"),
    notice: document.getElementById("notice"),
    apiBase: "",
    autoOpenUrl: "./samples/plan.dxf",
  });
  progress("document opened");
  const canvas = document.getElementById("stage");
  const shots = [];
  const capture = async (label) => {
    shots.push({ label, data_url: canvas.toDataURL("image/png") });
  };
  await app.presentComposed();
  await capture("standalone-dxf-open");

  // The Notability interaction, driven through the same wasm surface:
  // the thumbnails rail opens, a rectangle markup draws on the sheet,
  // and the captures show the viewer's own chrome over the drawing.
  const interactions = app.interactions;
  interactions.tap(12 + 14, 4 + 14);
  await app.presentComposed();
  await capture("standalone-dxf-thumbs");
  interactions.tap(12 + 14, 4 + 14);
  await app.presentComposed();
  interactions.pdf_tool("rectangle");
  interactions.pdf_markup_begin(600, 150);
  interactions.pdf_markup_extend(860, 360);
  interactions.pdf_markup_end();
  await app.presentComposed();
  await capture("standalone-dxf-markup");
  return { status: "ok", shots };
}

globalThis.__luvatrixGateOutcome = main().then(
  (outcome) => outcome,
  (error) => ({
    status: "error",
    message: (error && error.message) || String(error),
  }),
);
</script>
</body>
</html>
"""

# The in-app 2D viewer's DXF proof: the same wasm surface over the
# compiled app frame (the one-app shell's desktop), driving the same
# lanes the app's bridge drives (the file-info adopt, the parse, the
# markup) — the DXF side of the one 2D viewer, in the app itself.
_APP_DRIVER_PAGE = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><title>luvatrix app 2d viewer proof</title>
<style>html, body { margin: 0; background: #f1f1ea; } #stage { display: block; }</style>
</head>
<body>
<canvas id="stage" width="1920" height="1080"></canvas>
<pre id="{result_marker}" style="display:none"></pre>
<pre id="{error_marker}" style="display:none"></pre>
<script type="module">
import init, * as runtime from "./wasm/luvatrix_web.js";
import { fetchBounded, fetchImageAssetRgba } from "./runtime/luvatrix-scene-runtime.js";
import { attachAppInteractions } from "./runtime/luvatrix-app-interactions.js";

const RESULT_MARKER = "{result_marker}";
const ERROR_MARKER = "{error_marker}";

async function main() {
  const progress = (label) => {
    document.getElementById(ERROR_MARKER).textContent =
      JSON.stringify({ status: "progress", at: label });
  };
  await init();
  progress("wasm init done");
  const sceneBytes = await fetchBounded("./scene.json", 64 * 1024 * 1024);
  const scene = JSON.parse(new TextDecoder().decode(sceneBytes));
  const width = scene.frame.display_width || scene.frame.logical_width;
  const height = scene.frame.display_height || scene.frame.logical_height;
  const canvas = document.getElementById("stage");
  canvas.width = width;
  canvas.height = height;
  progress("connecting");
  const runtimeInstance = await runtime.SceneRuntime.connect("webgl2", width, height);
  progress(`connected backend=${runtimeInstance.backend()}`);
  const fonts = [];
  for (const font of [
    { name: "DejaVuSans", url: "./fonts/DejaVuSans.ttf" },
    { name: "DejaVuSans-Bold", url: "./fonts/DejaVuSans-Bold.ttf" },
    { name: "Phosphor", url: "./fonts/Phosphor.ttf" },
  ]) {
    try {
      const bytes = await (await fetch(font.url)).arrayBuffer();
      fonts.push({ name: font.name, bytes: new Uint8Array(bytes) });
      await runtimeInstance.add_font_bytes(font.name, new Uint8Array(bytes));
    } catch (error) {
      console.warn(`font skipped: ${font.name} (${error})`);
    }
  }
  const loadedAssets = new Set();
  const wirePrep = (sceneJson) => {
    const document = JSON.parse(sceneJson);
    document.frame.nodes = document.frame.nodes.filter(
      (node) => node.type !== "image" || loadedAssets.has(node.image_id),
    );
    return JSON.stringify(document);
  };
  const app = attachAppInteractions({
    wasm: runtime,
    frame: "desktop",
    canvas,
    getBaseJson: () => JSON.stringify(scene),
    repaint: async (base, interactions) => {
      await runtimeInstance.present_scene(wirePrep(interactions.compose(base)));
      const rgba = await runtimeInstance.read_rgba();
      const ctx = canvas.getContext("2d");
      ctx.putImageData(
        new ImageData(new Uint8ClampedArray(rgba), width, height),
        0,
        0,
      );
    },
    runtime: runtimeInstance,
    fonts,
  });
  const interactions = app.interactions;
  for (const id of interactions.overlay_image_ids()) {
    if (loadedAssets.has(id)) continue;
    try {
      const rgba = await fetchImageAssetRgba(`./runtime/icons/${id}.svg`);
      await runtimeInstance.insert_asset(id, rgba.width, rgba.height, rgba.bytes);
      loadedAssets.add(id);
    } catch (error) {
      console.warn(`skipping unloaded overlay asset ${id} (${error})`);
    }
  }
  const shots = [];
  const capture = async (label) => {
    shots.push({ label, data_url: canvas.toDataURL("image/png") });
  };

  progress("opening the drawing in the app's 2D viewer");
  const sample = new Uint8Array(await (await fetch("./samples/plan.dxf")).arrayBuffer());
  const versionId = "fv-proof-dxf";
  const info = {
    file: { name: "Site plan.dxf", mimeType: "image/vnd.dxf" },
    fileVersion: { id: versionId, size: sample.byteLength, shortId: "proof" },
    pageImageUrl: null,
    view: "full",
  };
  interactions.set_pdf_load_state("loading");
  interactions.apply_file_info("f-proof-dxf", JSON.stringify(info));
  await app.presentComposed();
  interactions.apply_dxf_source(versionId, sample);
  await app.presentComposed();
  await capture("app-dxf-open");

  // The Notability interaction in the app: the thumbnails rail, then a
  // rectangle markup on the sheet (the desktop pane's toggle sits at
  // panel_x + 12).
  interactions.tap(256 + 12 + 14, 4 + 14);
  await app.presentComposed();
  await capture("app-dxf-thumbs");
  interactions.tap(256 + 12 + 14, 4 + 14);
  await app.presentComposed();
  interactions.pdf_tool("rectangle");
  interactions.pdf_markup_begin(1100, 160);
  interactions.pdf_markup_extend(1360, 330);
  interactions.pdf_markup_end();
  await app.presentComposed();
  await capture("app-dxf-markup");
  return { status: "ok", shots };
}

globalThis.__luvatrixGateOutcome = main().then(
  (outcome) => outcome,
  (error) => ({
    status: "error",
    message: (error && error.message) || String(error),
  }),
);
</script>
</body>
</html>
"""


def _write_serve_dir(serve_dir: Path) -> None:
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
    ):
        shutil.copy2(ROOT / "rust" / "shells" / "web" / "js" / name, runtime_dir / name)
    # The shipped standalone page + boot + the bundled sample drawing.
    shutil.copy2(STANDALONE_DIR / "viewer.html", serve_dir / "viewer.html")
    shutil.copy2(
        STANDALONE_DIR / "luvatrix-viewer-main.js",
        serve_dir / "luvatrix-viewer-main.js",
    )
    samples_dir = serve_dir / "samples"
    samples_dir.mkdir(exist_ok=True)
    shutil.copy2(SAMPLE_DXF, samples_dir / "plan.dxf")
    icons_dir = runtime_dir / "icons"
    icons_dir.mkdir(exist_ok=True)
    icons_src = ROOT / "luvatrix_core" / "platform" / "web" / "runtime_assets" / "icons"
    if icons_src.is_dir():
        for icon in sorted(icons_src.glob("*.svg")):
            shutil.copy2(icon, icons_dir / icon.name)
    # The compiled app frame (the in-app proof's base scene) and the
    # app-shell fonts the pane measures with.
    scene_src = ROOT / "examples" / "assistant_native" / "generated" / "scene.json"
    if scene_src.exists():
        shutil.copy2(scene_src, serve_dir / "scene.json")
    phosphor = ROOT / "assets" / "fonts" / "Phosphor.ttf"
    if phosphor.exists():
        shutil.copy2(phosphor, fonts_dir / "Phosphor.ttf")
    # The fonts: the house Linux proof font (never repo-vendored — the
    # FFL rule; the serve resolves what the host carries).
    fonts_dir = serve_dir / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    dejavu = Path("/usr/share/fonts/truetype/dejavu")
    if dejavu.is_dir():
        for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
            if (dejavu / name).exists():
                shutil.copy2(dejavu / name, fonts_dir / name)


def _serve(serve_dir: Path, port: int | None) -> tuple[int, subprocess.Popen]:
    if port is None:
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
            "0.0.0.0",
            "--directory",
            str(serve_dir),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/viewer.html", timeout=1
            ):
                return port, server
        except OSError:
            time.sleep(0.1)
    server.terminate()
    server.wait(timeout=10)
    raise RuntimeError("the standalone viewer's static server did not come up")


def _run_proof(serve_dir: Path, out_dir: Path, port: int) -> int:
    import web_scene_gate as gate

    out_dir.mkdir(parents=True, exist_ok=True)
    page = _DRIVER_PAGE.replace("{result_marker}", RESULT_MARKER).replace(
        "{error_marker}", ERROR_MARKER
    )
    (serve_dir / "viewer-proof.html").write_text(page, encoding="utf-8")
    app_page = _APP_DRIVER_PAGE.replace("{result_marker}", RESULT_MARKER).replace(
        "{error_marker}", ERROR_MARKER
    )
    (serve_dir / "app-dxf-proof.html").write_text(app_page, encoding="utf-8")
    status = 0
    for name in ("viewer-proof.html", "app-dxf-proof.html"):
        url = f"http://127.0.0.1:{port}/{name}"
        outcome = gate._run_chrome_gate(url, "webgl2", timeout_seconds=180)
        if outcome.get("status") != "ok":
            print(f"{name} proof failed: {json.dumps(outcome)[:800]}", file=sys.stderr)
            status = 1
            continue
        for shot in outcome.get("shots", []):
            payload = base64.b64decode(shot["data_url"].split(",", 1)[1])
            path = out_dir / f"{shot['label']}.png"
            path.write_bytes(payload)
            print(f"wrote {path}")
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--api", default="", help="the render service's origin for the PDF lane")
    parser.add_argument("--file", default="", help="a drive file id for the ?file= deep link")
    parser.add_argument("--proof", type=Path, default=None, help="run the proof, writing PNGs here")
    parser.add_argument(
        "--keep-open",
        action="store_true",
        help="keep the static server running after the script's own work (Ctrl-C stops it)",
    )
    args = parser.parse_args(argv)

    serve_dir = args.serve_dir or (ROOT / "rust" / "target" / "viewer-standalone-serve")
    _write_serve_dir(serve_dir)
    port, server = _serve(serve_dir, args.port)

    params = []
    if args.api:
        params.append(f"api={args.api}")
    if args.file:
        params.append(f"file={args.file}")
    query = f"?{'&'.join(params)}" if params else ""
    url = f"http://127.0.0.1:{port}/viewer.html{query}"
    print(f"the standalone 2D viewer serves at {url}")

    try:
        if args.proof:
            status = _run_proof(serve_dir, args.proof, port)
            if status != 0 or not args.keep_open:
                return status
        if args.keep_open:
            print("serving until Ctrl-C…")
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
        return 0
    finally:
        if not args.keep_open:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main())
