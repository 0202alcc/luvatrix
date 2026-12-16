// The standalone 2D viewer's boot (Alec's Dec 16 direction): the SAME
// viewer the one-app shell carries, runnable on its own — one wasm
// module, one interaction glue, one viewer code path. This boot only
// supplies what the full app's shell would have: the "viewer" frame (a
// window with no sidebar — the pane IS the window), the start surface as
// the base scene, and the file opening (a local DXF parses entirely on
// the wasm side; a PDF needs the render service, see the notice lane).
//
// No Python runtime anywhere — the app is the Rust/wasm shell itself.
import { attachAppInteractions } from "./runtime/luvatrix-app-interactions.js";
import { fetchPdfPages } from "./runtime/luvatrix-nomic-data.js";

const VIEWER_FRAME = "viewer";

// The start surface: the boot's own base scene (the pane covers it while
// a document is open and yields to it on Close — the pane's own rule).
const VIEWER_WIDTH = 1280;
const VIEWER_HEIGHT = 800;
const START_SCENE = {
  version: 0,
  frame: {
    revision: 1,
    logical_width: VIEWER_WIDTH,
    logical_height: VIEWER_HEIGHT,
    display_width: VIEWER_WIDTH,
    display_height: VIEWER_HEIGHT,
    ts_ns: 0,
    nodes: [
      { type: "clear", color_rgba: [241, 241, 234, 255] },
      {
        type: "rounded_rect",
        x: 340,
        y: 290,
        width: 600,
        height: 220,
        radius: 16,
        color_rgba: [255, 255, 255, 255],
        z_index: 1,
      },
      {
        type: "text",
        text: "2D viewer",
        x: 590,
        y: 330,
        font_family: "Switzer",
        font_size_px: 22,
        color_rgba: [38, 43, 39, 255],
        z_index: 2,
      },
      {
        type: "text",
        text: "Open a PDF or DXF to view and annotate it.",
        x: 545,
        y: 376,
        font_family: "Switzer",
        font_size_px: 14,
        color_rgba: [38, 43, 39, 255],
        z_index: 3,
      },
      {
        type: "text",
        text: "Drop a file here, or click the canvas to choose one.",
        x: 528,
        y: 404,
        font_family: "Switzer",
        font_size_px: 12,
        color_rgba: [100, 106, 100, 255],
        z_index: 3,
      },
      {
        type: "text",
        text: "PDF rendering needs the render service (see the notice).",
        x: 524,
        y: 430,
        font_family: "Switzer",
        font_size_px: 11,
        color_rgba: [130, 136, 130, 255],
        z_index: 3,
      },
    ],
  },
};

const PDF_BLOCKED_NOTICE =
  "PDF needs a render service for its page images (the drive-next " +
  "backend: GET /api/file-info + POST /api/files/render-pages + " +
  "presigned raster urls — there is no client-side PDF rasterizer in " +
  "the wasm shell). Open a DXF locally — it parses fully offline — or " +
  "serve this page from the app's origin and open a drive PDF with " +
  "?file=<fileId>.";

function viewerDocumentId() {
  // The local document's fabricated identity: the version id the
  // viewer's own lanes key on (the parse keys to it like any source).
  return "local-dxf-1";
}

export async function bootViewer(env = {}) {
  const {
    canvas,
    fileInput = null,
    notice = null,
    apiBase = "",
    autoOpenUrl = null,
  } = env;
  if (!canvas) throw new Error("luvatrix-viewer-main: canvas is required");

  const runtime = await import("./runtime/luvatrix-scene-runtime.js");
  const wasmModule = await import("./wasm/luvatrix_web.js");
  await wasmModule.default();

  // The D6 chain, walked explicitly: the glue never silently substitutes a
  // lane, so connect WebGPU first and retry the connect with WebGL2 (a
  // detected-but-unconnectable WebGPU — the headless-Chrome case — must not
  // kill the boot). The glue owns the wasm module handle; the boot only
  // names the lane and the frame.
  let runtimeInstance;
  let backendError = null;
  let connectedBackend = null;
  for (const backend of ["webgpu", "webgl2"]) {
    try {
      runtimeInstance = await runtime.connectSceneRuntime(wasmModule, backend, {
        width: VIEWER_WIDTH,
        height: VIEWER_HEIGHT,
      });
      connectedBackend = backend;
      break;
    } catch (error) {
      backendError = error;
      console.warn(`wasm ${backend} connect failed: ${error}`);
    }
  }
  if (!runtimeInstance) {
    throw new Error(
      `no scene backend (webgpu, then webgl2) connected: ${backendError}`,
    );
  }

  const fonts = [];
  for (const font of env.fonts ?? []) {
    try {
      const bytes = await (await fetch(font.url)).arrayBuffer();
      fonts.push({ name: font.name, bytes: new Uint8Array(bytes) });
    } catch (error) {
      console.warn(`viewer font skipped: ${font.name} (${error})`);
    }
  }
  for (const font of fonts) {
    await runtimeInstance.add_font_bytes(font.name, font.bytes);
  }

  // The boot's wire-prep rule: an image node whose payload never loaded
  // drops (the pdf rasters' own seam; the start scene carries none).
  const loadedAssets = new Set();
  const wirePrep = (sceneJson) => {
    const document = JSON.parse(sceneJson);
    document.frame.nodes = document.frame.nodes.filter(
      (node) => node.type !== "image" || loadedAssets.has(node.image_id),
    );
    return JSON.stringify(document);
  };

  const repaint = async (base, interactions) => {
    await runtimeInstance.present_scene(wirePrep(interactions.compose(base)));
    const rgba = await runtimeInstance.read_rgba();
    const ctx = canvas.getContext("2d");
    ctx.putImageData(
      new ImageData(new Uint8ClampedArray(rgba), VIEWER_WIDTH, VIEWER_HEIGHT),
      0,
      0,
    );
  };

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

  const app = attachAppInteractions({
    wasm: wasmModule,
    frame: VIEWER_FRAME,
    canvas,
    getBaseJson: () => JSON.stringify(START_SCENE),
    repaint,
    runtime: runtimeInstance,
    fonts,
  });
  const interactions = app.interactions;
  const presentComposed = app.presentComposed;

  const showNotice = (message) => {
    if (notice) {
      notice.textContent = message;
      notice.hidden = false;
    } else {
      console.warn(message);
    }
  };
  const hideNotice = () => {
    if (notice) notice.hidden = true;
  };

  // The local DXF's open: the same lanes the app's bridge drives — the
  // file-info adopt opens the pane, the raw bytes parse on the wasm side
  // (apply_dxf_source) into the sheets the pane paints. A failed parse
  // lands the pane's own retry card (the failed state).
  const openLocalDxf = async (name, bytes) => {
    hideNotice();
    const versionId = viewerDocumentId();
    const info = {
      file: { name, mimeType: "image/vnd.dxf" },
      fileVersion: { id: versionId, size: bytes.byteLength },
      pageImageUrl: null,
      view: "full",
    };
    interactions.set_pdf_load_state("loading");
    interactions.apply_file_info("local", JSON.stringify(info));
    await presentComposed();
    try {
      interactions.apply_dxf_source(versionId, new Uint8Array(bytes));
    } catch (error) {
      console.warn(`dxf parse failed: ${error}`);
      interactions.set_pdf_load_state("failed");
    }
    await presentComposed();
  };

  const openDrivePdf = async (fileId) => {
    hideNotice();
    await fetchPdfPages(
      fileId,
      interactions,
      presentComposed,
      insertImageAsset,
      apiBase,
    );
  };

  const openFile = async (file) => {
    if (!file) return;
    const name = String(file.name ?? "");
    const lower = name.toLowerCase();
    if (lower.endsWith(".dxf")) {
      const bytes = await file.arrayBuffer();
      await openLocalDxf(name, bytes);
      return;
    }
    if (lower.endsWith(".pdf")) {
      // The local PDF is the blocked lane (the render service owns the
      // raster); the notice says exactly what it needs.
      showNotice(PDF_BLOCKED_NOTICE);
      return;
    }
    showNotice("The 2D viewer opens PDF and DXF files.");
  };

  if (fileInput) {
    fileInput.addEventListener("change", () => {
      const file = fileInput.files && fileInput.files[0];
      fileInput.value = "";
      void openFile(file);
    });
    // The start card's open affordance: with no document open the
    // canvas's click opens the file picker (the picker is the browser's
    // own primitive; the canvas never hosts DOM).
    canvas.addEventListener("click", () => {
      const state = app.state;
      if (state?.pdf?.open || state?.cad?.open) return;
      fileInput.click();
    });
    canvas.addEventListener("dragover", (event) => event.preventDefault());
    canvas.addEventListener("drop", (event) => {
      event.preventDefault();
      const file = event.dataTransfer && event.dataTransfer.files[0];
      void openFile(file);
    });
  }

  if (autoOpenUrl) {
    try {
      const bytes = await (await fetch(autoOpenUrl)).arrayBuffer();
      const name = String(autoOpenUrl).split("/").pop() || "drawing.dxf";
      await openLocalDxf(name, bytes);
    } catch (error) {
      console.warn(`auto-open failed: ${error}`);
    }
  }

  // The ?file=<fileId> deep link: a drive PDF opens through the same
  // fetchPdfPages lane the app's bridge drives (the render service's
  // own flow — the page must be able to authenticate with the api
  // origin, so same-origin deployments are the natural one).
  if (typeof window !== "undefined" && window.location) {
    const params = new URLSearchParams(window.location.search);
    const driveFile = String(params.get("file") ?? "").trim();
    if (driveFile) {
      void openDrivePdf(driveFile);
    }
  }

  // The connected lane travels out with the handles so a proof can assert
  // which D6 backend actually served the frame.
  return { interactions, presentComposed, openFile, openDrivePdf, backend: connectedBackend };
}

// The page entry: auto-start unless a driver (the proof harness) imports
// the module to drive bootViewer itself.
export async function main() {
  const canvas = document.getElementById("stage");
  const fileInput = document.getElementById("file-input");
  const notice = document.getElementById("notice");
  const params = new URLSearchParams(window.location.search);
  // The serve stages these beside the page, so the boot measures against
  // real faces instead of an empty font library. A face the serve could
  // not resolve is skipped by the boot itself (its own warn-and-continue).
  await bootViewer({
    canvas,
    fileInput,
    notice,
    apiBase: String(params.get("api") ?? ""),
    fonts: [
      { name: "DejaVuSans", url: "./fonts/DejaVuSans.ttf" },
      { name: "DejaVuSans-Bold", url: "./fonts/DejaVuSans-Bold.ttf" },
      { name: "Phosphor", url: "./fonts/Phosphor.ttf" },
    ],
  });
}

if (typeof globalThis.__luvatrixViewerBootManual === "undefined") {
  main().catch((error) => {
    console.error(`viewer boot failed: ${error}`);
    const notice = document.getElementById("notice");
    if (notice) {
      notice.textContent = `The viewer failed to boot: ${error}`;
      notice.hidden = false;
    }
  });
}
