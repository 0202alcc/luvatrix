// The Rust/wasm lane's page boot (PLT-4026). This lane runs no browser
// Python of any kind: the bundle ships no python sources and no
// Python-runtime boot, and a wasm failure FAILS CLOSED with a status
// error — there is no fallback to fall to (the Canvas2D JS renderer's
// browser-Python flow is banned for this lane).
//
// Boot: WebGPU first, then WebGL2 (the D6 chain), render the base scene,
// then attach the app-native interaction layer + the Phase 1 data bridge
// when the scene is one of the Nomic app frames. fetch and EventSource
// only — the synchronous request lane stays banned.

import * as glue from "./luvatrix-scene-runtime.js";

const STATE_KEY = "__luvatrixAppUIState";

function fail(status, message) {
  status.textContent = message;
  status.dataset.error = "true";
  console.error(new glue.SceneRuntimeError(message));
}

function frameNameForScene(scene) {
  const width = scene.frame?.display_width || scene.frame?.logical_width;
  const height = scene.frame?.display_height || scene.frame?.logical_height;
  if (width === 390 && height === 844) return "mobile";
  if (width === 1920 && height === 1080) return "desktop";
  return null; // Fail closed: not a Nomic app frame.
}

async function loadFonts(manifest) {
  if (!manifest.scene_runtime?.fonts_url) return [];
  const response = await fetch(manifest.scene_runtime.fonts_url, { cache: "no-store" });
  if (!response.ok) return [];
  const entries = await response.json();
  const fonts = [];
  for (const font of entries) {
    const bytes = await glue.fetchBounded(font.url, glue.ASSET_MAX_BYTES);
    fonts.push({ name: font.name, bytes });
  }
  return fonts;
}

async function collectImageAssets(scene) {
  const seen = new Set();
  const assets = [];
  for (const node of scene.frame?.nodes || []) {
    if (node.type === "image" && node.image_id && !seen.has(node.image_id)) {
      seen.add(node.image_id);
      assets.push({ id: node.image_id, url: `./app/${node.image_id}` });
    }
  }
  return assets;
}

// The wire contract the wasm runtime enforces: image ids are opaque keys,
// so payload-backed image nodes go onto the wire under a synthetic id
// (carrying the payload inserted into the runtime's asset table), and
// payload-less image nodes drop — the same prep the wasm gate applies
// server-side. The compiler never inlines or commits asset payloads (D3),
// so unloaded assets are skipped, not fatal.
function makeWirePrep(loadedAssets) {
  return (sceneJson) => {
    const document = JSON.parse(sceneJson);
    const nodes = [];
    for (const node of document.frame.nodes) {
      if (node.type === "image") {
        const loaded = loadedAssets.get(node.image_id);
        if (!loaded) {
          continue;
        }
        node.image_id = loaded.synthetic;
      }
      nodes.push(node);
    }
    document.frame.nodes = nodes;
    return JSON.stringify(document);
  };
}

async function main() {
  const status = document.getElementById("status");
  const canvas = document.getElementById("stage");
  try {
    const manifestResponse = await fetch("./app_manifest.json", { cache: "no-store" });
    const manifest = await manifestResponse.json();
    if (!manifest.scene_runtime) {
      return fail(status, "not a Rust-runtime bundle");
    }
    const sceneRuntime = manifest.scene_runtime;

    // Both compiled frames (mobile + desktop): the boot picks by viewport
    // width when the manifest carries the desktop scene (the parity
    // goldens bundle). A single-scene manifest keeps its one frame.
    const useDesktop =
      Boolean(sceneRuntime.scene_url_desktop) && window.innerWidth >= 1024;
    const sceneUrl = useDesktop
      ? sceneRuntime.scene_url_desktop
      : sceneRuntime.scene_url;

    const wasmModule = await import(
      new URL(sceneRuntime.wasm, document.baseURI).href
    );
    await wasmModule.default();
    const detected = await glue.detectBackend(wasmModule);
    if (detected === glue.BACKENDS.CANVAS2D) {
      return fail(
        status,
        "no wasm GPU backend available (WebGPU/WebGL2); this lane has no fallback",
      );
    }

    const sceneBytes = await glue.fetchBounded(sceneUrl, glue.SCENE_MAX_BYTES);
    const baseSceneJson = new TextDecoder().decode(sceneBytes);
    const scene = JSON.parse(baseSceneJson);
    const width = scene.frame.display_width || scene.frame.logical_width;
    const height = scene.frame.display_height || scene.frame.logical_height;
    canvas.width = width;
    canvas.height = height;

    // The D6 chain, walked explicitly: connectSceneRuntime never silently
    // substitutes a lane, so the boot tries WebGPU first and retries with
    // WebGL2 when the connect fails (a detected-but-unconnectable WebGPU —
    // the headless-Chrome case — must not kill the lane). No lane connects:
    // fail closed (there is no fallback to fall to).
    const lanes =
      detected === glue.BACKENDS.WEBGPU
        ? [glue.BACKENDS.WEBGPU, glue.BACKENDS.WEBGL2]
        : [glue.BACKENDS.WEBGL2];
    let runtime = null;
    let backend = null;
    for (const lane of lanes) {
      try {
        runtime = await glue.connectSceneRuntime(wasmModule, lane, { width, height });
        backend = lane;
        break;
      } catch (error) {
        console.warn(`wasm ${lane} connect failed: ${error}`);
      }
    }
    if (runtime === null) {
      return fail(
        status,
        "no wasm GPU backend could connect (tried WebGPU then WebGL2); this lane has no fallback",
      );
    }
    status.textContent = `wasm ${backend} renderer`;

    const fonts = await loadFonts(manifest);
    for (const font of fonts) {
      await runtime.add_font_bytes(font.name, font.bytes);
    }
    const loadedAssets = new Map();
    // The parity-goldens lane: the manifest names every mapped payload
    // (synthetic ids + raw RGBA bins) — those carry the compiled chrome
    // (the header icons, the sidebar rows' status-dot rasters). The
    // build-web lane keeps the ./app image fetch below.
    if (Array.isArray(sceneRuntime.assets)) {
      for (const asset of sceneRuntime.assets) {
        try {
          const bytes = await glue.fetchBounded(asset.bin, glue.ASSET_MAX_BYTES);
          await runtime.insert_asset(asset.id, asset.width, asset.height, bytes);
          loadedAssets.set(asset.id, { synthetic: asset.id });
        } catch (error) {
          console.warn(`skipping unloaded asset ${asset.id} (${error})`);
        }
      }
    }
    for (const asset of await collectImageAssets(scene)) {
      if (loadedAssets.has(asset.id)) {
        continue;
      }
      try {
        const rgba = await glue.fetchImageAssetRgba(asset.url);
        const synthetic = `asset-${loadedAssets.size}`;
        await runtime.insert_asset(synthetic, rgba.width, rgba.height, rgba.bytes);
        loadedAssets.set(asset.id, { synthetic });
      } catch (error) {
        console.warn(`skipping unloaded asset ${asset.id} (${error})`);
      }
    }
    const wirePrep = makeWirePrep(loadedAssets);

    // PDF phase 3 (Lane A): the runtime-asset seam for the data bridge's
    // raster lane. The bridge fetches a rendered page's presigned url
    // ITSELF (cross-origin by design — the scene resource fetches above
    // stay same-origin); this seam decodes the bytes and inserts the
    // asset into the runtime's table under the DETERMINISTIC synthetic
    // id, then registers the id with the wire prep's loaded set so the
    // composed image node passes through instead of dropping.
    async function insertImageAsset(bytes, id) {
      const existing = loadedAssets.get(id);
      if (existing) {
        return existing;
      }
      const rgba = await glue.decodeImageBytesRgba(bytes);
      await runtime.insert_asset(id, rgba.width, rgba.height, rgba.bytes);
      const entry = { synthetic: id, width: rgba.width, height: rgba.height };
      loadedAssets.set(id, entry);
      return entry;
    }

    // The RAW-RGBA sibling of the seam above: for pixels this process
    // computed itself (the 3D viewer's software raster), decoding them
    // through the image codec would be a pointless round trip and would
    // put an encoder between the deterministic raster and the pixels the
    // scene compares. insert_asset takes RGBA bytes directly, so this
    // hands them over and registers the id the same way.
    async function insertRgbaAsset(width, height, bytes, id) {
      const existing = loadedAssets.get(id);
      if (existing) {
        return existing;
      }
      await runtime.insert_asset(id, width, height, bytes);
      const entry = { synthetic: id, width, height };
      loadedAssets.set(id, entry);
      return entry;
    }

    const ctx = canvas.getContext("2d");
    async function present(sceneJson) {
      await runtime.present_scene(wirePrep(sceneJson));
      const rgba = await runtime.read_rgba();
      ctx.putImageData(new ImageData(new Uint8ClampedArray(rgba), width, height), 0, 0);
    }
    await present(baseSceneJson);
    status.textContent = `wasm ${backend} renderer | adapter ${runtime.adapter_name()}`;
    status.dataset.ready = "true";

    // The app-native layer: the FULL interactions glue (canvas taps, the
    // hidden native composer input with Enter/caret, the menus) plus the
    // data bridge — only for the Nomic app frames (fail closed otherwise —
    // the static scene stays as rendered).
    const frameName = frameNameForScene(scene);
    if (frameName && typeof wasmModule.AppInteractions === "function") {
      const fontEntries = fonts.map((font) => ({
        name: font.name,
        bytes: font.bytes,
      }));
      const { attachAppInteractions } = await import(
        new URL("runtime/luvatrix-app-interactions.js", document.baseURI)
          .href
      );
      const app = attachAppInteractions({
        wasm: wasmModule,
        frame: frameName,
        canvas,
        getBaseJson: () => baseSceneJson,
        onDriveDrop: (files) => {
          // The dropped files ride the SAME upload lane the input change
          // does. The router: the parse screen's drop target feeds the
          // parse upload lane (the tool's own drop zone — React's
          // ParseDropZone's onDrop); every other surface feeds the drive
          // area's lane.
          const state = globalThis[STATE_KEY];
          const dataBridge = globalThis.__luvatrixNomicDataBridge;
          if (state?.screen === "parse" && dataBridge?.parseUploadFiles) {
            void dataBridge.parseUploadFiles(files);
            return;
          }
          if (dataBridge?.driveUploadFiles) {
            void dataBridge.driveUploadFiles(files);
          }
        },
        repaint: async (base, interactions) => {
          if (!runtime || !base) return;
          await present(interactions.compose(base));
        },
        runtime,
        fonts: fontEntries,
      });
      globalThis[STATE_KEY] = JSON.parse(
        app.interactions.ui_state_json(),
      );
      // The icon-asset lane: the interactions layer's own chrome paints
      // image nodes whose vector assets ride the runtime's icon dir —
      // registered under their own ids so the wire prep maps them like
      // every base asset (an unloaded icon drops, never fatal). The
      // glyphs fetch + decode as one concurrent batch; the inserts keep
      // the declaration order.
      const overlayIds = app.interactions
        .overlay_image_ids()
        .filter((id) => !loadedAssets.has(id));
      const overlayRasters = await Promise.allSettled(
        overlayIds.map((id) => glue.fetchImageAssetRgba(`./runtime/icons/${id}.svg`)),
      );
      for (const [index, id] of overlayIds.entries()) {
        try {
          const outcome = overlayRasters[index];
          if (outcome.status === "rejected") throw outcome.reason;
          const rgba = outcome.value;
          await runtime.insert_asset(id, rgba.width, rgba.height, rgba.bytes);
          loadedAssets.set(id, { synthetic: id });
        } catch (error) {
          console.warn(`skipping unloaded overlay asset ${id} (${error})`);
        }
      }
      const { attachNomicData } = await import(
        new URL("runtime/luvatrix-nomic-data.js", document.baseURI).href
      );
      await attachNomicData({
        interactions: app.interactions,
        presentComposed: app.presentComposed,
        insertImageAsset,
        insertRgbaAsset,
      });
    }
  } catch (error) {
    fail(status, `rust boot failed (${error.message || error})`);
  }
}

main();
