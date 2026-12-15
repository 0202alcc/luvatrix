#!/usr/bin/env python3
"""The PDF pane's rendered-pixels proof (the second pass's PR artifacts).

Boots the compiled assistant frame through the wasm lane inside headless
Chrome (the same plumbing the web scene gate uses), drives the PDF pane's
wasm surface with fixture data directly (no backend: apply_file_info /
apply_render_pages / bind_page_raster through the boot's asset seam),
presents each proof state, and captures the canvas as PNGs — the reading
lane's states (loading sheet, reading pane, thumbnails rail) plus the
second pass's (the markup pill, a drawn markup with its style bar and the
width menu, the annotated download menu + the busy spinner, the page
comparison's palette) and the closed pane at rest.

The frames are the pane's own states over the compiled Figma frame — the
PDF surface has no Figma frame of its own (declared in the PR body); the
proof's typeface is the house Linux proof font (DejaVu), not the
compiled frame's Switzer (never repo-vendored — the FFL rule).

Usage::

    uv run --extra desktop python tools/pdf_pane_proof.py --out artifacts/pdf-proof
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import struct
import sys
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from web_scene_gate import (  # noqa: E402
    build_wasm_bundle,
    run_web_scene_gate,
)

RESULT_MARKER = "luvatrix-pdf-proof-result"
ERROR_MARKER = "luvatrix-pdf-proof-error"

# The pane's fixture document (the file-info lane's shape).
FILE_INFO = {
    "file": {"name": "Site plan.pdf", "mimeType": "application/pdf"},
    "fileVersion": {
        "id": "fv-proof-1",
        "size": 1024,
        "pageCount": 4,
        "shortId": "proof",
    },
    "pageImageUrl": None,
    "view": "full",
}

# The render envelope: four rendered pages whose presigned urls point at
# the proof's local fixture rasters.
RASTER_PAGES = (1, 2, 3, 4)


def _png_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """A minimal solid-color RGB PNG (no PIL dependency)."""
    row = bytes([0]) + bytes(rgb) * width
    raw = row * height

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(
        ">IIBBBBB", width, height, 8, 2, 0, 0, 0
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


_DRIVER_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>luvatrix pdf pane proof</title>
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
import { fetchBounded, fetchImageAssetRgba } from "./runtime/luvatrix-scene-runtime.js";

const RESULT_MARKER = "{result_marker}";
const ERROR_MARKER = "{error_marker}";

async function loadSceneDocument(url) {
  const bytes = await fetchBounded(url, 64 * 1024 * 1024);
  return JSON.parse(new TextDecoder().decode(bytes));
}

async function main() {
  const progress = (label) => {
    document.getElementById(ERROR_MARKER).textContent =
      JSON.stringify({ status: "progress", at: label });
  };
  const input = await (await fetch("./proof-input.json")).json();
  progress("input loaded");
  await init();
  progress("wasm init done");

  progress("loading scene");
  const scene = await loadSceneDocument(input.scene_url);
  progress("scene loaded");
  const width = scene.frame.display_width || scene.frame.logical_width;
  const height = scene.frame.display_height || scene.frame.logical_height;
  const canvas = document.getElementById("stage");
  canvas.width = width;
  canvas.height = height;

  // The gate page's proven connect flow: the wasm's own SceneRuntime
  // class (the glue's canvas-backed path hangs in headless --disable-gpu
  // Chrome).
  progress("connecting");
  const runtimeInstance = await runtime.SceneRuntime.connect(
    "webgl2",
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
  // The boot's wire-prep rule: a scene image node whose payload never
  // loaded drops (the compiled frame's two baked ids have no payload
  // bytes in the consumer's table — the image draws geometry-only).
  const loadedAssets = new Set();
  const wirePrep = (sceneJson) => {
    const document = JSON.parse(sceneJson);
    document.frame.nodes = document.frame.nodes.filter(
      (node) => node.type !== "image" || loadedAssets.has(node.image_id),
    );
    return JSON.stringify(document);
  };

  const { attachAppInteractions } = await import("./runtime/luvatrix-app-interactions.js");
  const frameName = width === 1920 && height === 1080 ? "desktop" : "mobile";
  const app = attachAppInteractions({
    wasm: runtime,
    frame: frameName,
    canvas,
    getBaseJson: () => JSON.stringify(scene),
    repaint: async (base, interactions) => {
      // The present path mirrors the boot's: compose the wasm's overlay
      // nodes into the base scene, prep through the runtime's asset
      // table, present, read back to the canvas.
      await runtimeInstance.present_scene(
        wirePrep(interactions.compose(base)),
      );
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

  // The proof's injection: the producer's OPEN intent → the document's
  // file-info adopt → the render results → the rasters bound through the
  // boot's asset seam (the local fixture PNGs stand in for the presigned
  // S3 urls).
  const insertImageAsset = async (bytes, id) => {
    const rgba = await (async () => {
      const blob = new Blob([bytes]);
      const objectUrl = URL.createObjectURL(blob);
      try {
        const image = await new Promise((resolve, reject) => {
          const element = new Image();
          element.onload = () => resolve(element);
          element.onerror = () => reject(new Error("decode failed"));
          element.src = objectUrl;
        });
        const paint = document.createElement("canvas");
        paint.width = image.naturalWidth || image.width;
        paint.height = image.naturalHeight || image.height;
        const context = paint.getContext("2d", { willReadFrequently: true });
        context.drawImage(image, 0, 0);
        const data = context.getImageData(0, 0, paint.width, paint.height);
        return { width: paint.width, height: paint.height, bytes: data.data };
      } finally {
        URL.revokeObjectURL(objectUrl);
      }
    })();
    await runtimeInstance.insert_asset(id, rgba.width, rgba.height, rgba.bytes);
    loadedAssets.add(id);
    return { synthetic: id, width: rgba.width, height: rgba.height };
  };

  const interactions = app.interactions;

  // The icon-asset lane (the boot's rule): the interactions layer's own
  // chrome paints image nodes whose vector assets ride the runtime's icon
  // dir — register them so the pane's icons paint (an unloaded icon
  // drops, never fatal).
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

  interactions.apply_file_info("f-proof-1", JSON.stringify(input.file_info));

  const shots = [];
  const capture = async (label) => {
    shots.push({
      label,
      data_url: canvas.toDataURL("image/png"),
    });
  };

  // The fresh adopt's loading phase: the draft-sheet loader covers the
  // viewport (the sweep band rides its tick) until the first window
  // answers.
  for (let tick = 0; tick < 20; tick++) interactions.pdf_loader_tick();
  await app.presentComposed();
  await capture("loading-sheet");

  const results = [];
  for (const page of input.raster_pages) {
    results.push({
      page,
      status: "rendered",
      url: `./rasters/page-${page}.png`,
      desc: null,
    });
  }
  interactions.apply_render_pages(
    input.file_info.fileVersion.id,
    JSON.stringify({ results }),
  );

  for (const result of results) {
    try {
      const bytes = await (await fetch(result.url)).arrayBuffer();
      const raster = await insertImageAsset(
        bytes,
        `pdf-${input.file_info.fileVersion.id}-${result.page}-r72`,
      );
      interactions.bind_page_raster(
        input.file_info.fileVersion.id,
        result.page,
        raster.synthetic,
        raster.width,
        raster.height,
        72,
      );
    } catch (error) {
      console.warn(`raster ${result.page} failed: ${error}`);
    }
  }
  await app.presentComposed();
  await capture("reading-pane");

  // The thumbnails toggle (the header's first control on the mobile
  // pane): open the rail, then close it again for the reading states.
  interactions.tap(12 + 14, 4 + 14);
  await app.presentComposed();
  await capture("thumbnails-open");
  interactions.tap(12 + 14, 4 + 14);
  await app.presentComposed();

  // The markup tools' pill: the rectangle tool pressed (a pinned
  // default on the phone pane's four shown).
  interactions.pdf_tool("rectangle");
  await app.presentComposed();
  await capture("markup-pill");

  // A drawn markup, auto-selected: the rectangle draws over page 1 and
  // the style bar rides above the pill.
  interactions.pdf_markup_begin(120, 150);
  interactions.pdf_markup_extend(260, 330);
  interactions.pdf_markup_end();
  await app.presentComposed();
  await capture("markup-drawn");

  // The style bar's width menu (the selected rectangle's rows).
  interactions.pdf_style_menu("width");
  await app.presentComposed();
  await capture("style-menu");
  interactions.pdf_style_menu("none");
  await app.presentComposed();

  // The download menu: one drawn markup makes the trigger carry the
  // session's exportable count, so the tap opens With/Without
  // annotations; the outside tap closes it (absorbed).
  interactions.tap(16 + 44, 2 + 16);
  await app.presentComposed();
  await capture("download-menu");
  interactions.tap(195, 200);
  await app.presentComposed();

  // The busy spinner on the download control (the export flight).
  interactions.set_pdf_download_busy(true);
  await app.presentComposed();
  await capture("download-busy");
  interactions.set_pdf_download_busy(false);
  await app.presentComposed();

  // The page comparison: the overlay document's cite opens the palette
  // (loading), then its raster binds ready and both sheets show.
  interactions.apply_pdf_comparison(
    JSON.stringify({
      basePageNumber: 1,
      baseName: input.file_info.file.name,
      overlayFileVersionId: "fv-proof-2",
      overlayPageNumber: 1,
      overlayName: "Site plan (rev A).pdf",
      alignment: { a: 1, b: 0, c: 0, d: 1, tx: 0, ty: 0 },
      region: null,
      openNonce: 1,
    }),
  );
  await app.presentComposed();
  await capture("comparison-loading");
  try {
    const bytes = await (await fetch("./rasters/page-3.png")).arrayBuffer();
    const overlay = await insertImageAsset(bytes, "pdf-fv-proof-2-1-r72");
    interactions.bind_comparison_raster(
      "fv-proof-2",
      1,
      overlay.synthetic,
      overlay.width,
      overlay.height,
      72,
    );
  } catch (error) {
    console.warn(`overlay raster failed: ${error}`);
  }
  await app.presentComposed();
  await capture("comparison-palette");

  interactions.close_pdf();
  await app.presentComposed();
  await capture("chat-at-rest");

  return { status: "ok", shots };
}

// The chrome gate driver awaits this promise (the gate page's contract);
// the DOM markers above stay for the progress trace.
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
    serve_dir.mkdir(parents=True, exist_ok=True)
    bundle = build_wasm_bundle(ROOT / "rust" / "target" / "wasm-bundle")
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
        source = ROOT / "rust" / "shells" / "web" / "js" / name
        if source.exists():
            shutil.copy2(source, runtime_dir / name)
    scene_src = (
        ROOT / "examples" / "assistant_native" / "generated" / "scene.json"
    )
    shutil.copy2(scene_src, serve_dir / "scene.json")
    icons_dir = serve_dir / "runtime" / "icons"
    icons_dir.mkdir(exist_ok=True)
    icons_src = ROOT / "luvatrix_core" / "platform" / "web" / "runtime_assets" / "icons"
    if icons_src.is_dir():
        for icon in sorted(icons_src.glob("*.svg")):
            shutil.copy2(icon, icons_dir / icon.name)
    rasters_dir = serve_dir / "rasters"
    rasters_dir.mkdir(exist_ok=True)
    palette = [(214, 226, 214), (226, 214, 205), (205, 214, 226), (232, 228, 214)]
    for page in RASTER_PAGES:
        (rasters_dir / f"page-{page}.png").write_bytes(
            _png_bytes(850, 1100, palette[(page - 1) % len(palette)])
        )
    fonts_dir = serve_dir / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    fonts = []
    dejavu = Path("/usr/share/fonts/truetype/dejavu")
    if dejavu.is_dir():
        for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
            if (dejavu / name).exists():
                shutil.copy2(dejavu / name, fonts_dir / name)
                fonts.append({"name": name.removesuffix(".ttf"), "url": f"./fonts/{name}"})
    phosphor = ROOT / "assets" / "fonts" / "Phosphor.ttf"
    if phosphor.exists():
        shutil.copy2(phosphor, fonts_dir / "Phosphor.ttf")
        fonts.append({"name": "Phosphor", "url": "./fonts/Phosphor.ttf"})
    input_payload = {
        "scene_url": "./scene.json",
        "file_info": FILE_INFO,
        "raster_pages": list(RASTER_PAGES),
        "fonts": fonts,
    }
    (serve_dir / "proof-input.json").write_text(json.dumps(input_payload), encoding="utf-8")
    page = _DRIVER_PAGE.replace("{result_marker}", RESULT_MARKER).replace(
        "{error_marker}", ERROR_MARKER
    )
    (serve_dir / "proof.html").write_text(page, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="artifacts/pdf-proof", type=Path)
    args = parser.parse_args(argv)
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    import web_scene_gate as gate

    build_wasm_bundle(ROOT / "rust" / "target" / "wasm-bundle")
    serve_dir = ROOT / "rust" / "target" / "pdf-proof-serve"
    _write_serve_dir(serve_dir)

    import socket
    import subprocess
    import urllib.request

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
        for _ in range(50):
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/proof.html", timeout=1
                ):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            print("the proof's static server did not come up", file=sys.stderr)
            return 1
        url = f"http://127.0.0.1:{port}/proof.html"
        outcome = gate._run_chrome_gate(url, "webgl2", timeout_seconds=120)
    finally:
        server.terminate()
        server.wait(timeout=10)

    if outcome.get("status") != "ok":
        print(
            f"proof failed: {json.dumps(outcome)[:800]}",
            file=sys.stderr,
        )
        return 1
    for shot in outcome.get("shots", []):
        label = shot["label"]
        payload = base64.b64decode(shot["data_url"].split(",", 1)[1])
        path = out_dir / f"{label}.png"
        path.write_bytes(payload)
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

