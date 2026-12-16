// Luvatrix web scene runtime glue (RUST-12, milestone M4).
//
// The D6 fallback chain contract: WebGPU first, then WebGL2, and the
// existing Canvas2D JS renderer stays as the last resort (it lives in
// renderers.js — this glue never deletes or weakens it; `canvas2d` is
// only a marker meaning "stay on the existing JS renderer").
//
// Stage F contracts this module enforces:
// - no dynamic code execution: nothing here invokes the JS evaluator or
//   constructs Functions from strings;
// - asset/scene fetch is same-origin only: every fetch goes through
//   fetchBounded, which refuses cross-origin and non-http(s) URLs
//   before any request is issued;
// - fetches are bounded and cached: explicit byte caps per fetch and a
//   bounded LRU byte-budget cache across fetches.
//
// The wasm module itself (luvatrix_web.js + luvatrix_web_bg.wasm) is the
// wasm-bindgen --target web output of rust/shells/web; the bounded asset
// table lives inside the runtime (the same 64 MiB bound the PyO3 bridge
// enforces).

export const BACKENDS = Object.freeze({
  WEBGPU: "webgpu",
  WEBGL2: "webgl2",
  CANVAS2D: "canvas2d",
});

// Fetch bounding (bytes): scene documents, asset payloads, and the
// fetch cache all carry explicit caps so a hostile bundle cannot grow
// the page's memory without limit.
export const SCENE_MAX_BYTES = 8 * 1024 * 1024;
export const ASSET_MAX_BYTES = 32 * 1024 * 1024;
export const CACHE_MAX_BYTES = 128 * 1024 * 1024;

const fetchCache = new Map();
let fetchCacheBytes = 0;

export class SceneRuntimeError extends Error {
  constructor(message, options) {
    super(message, options);
    this.name = "SceneRuntimeError";
  }
}

// The same-origin guard: parse the URL against the page's location and
// refuse anything that is not a same-origin http(s) resource.
export function assertSameOrigin(url) {
  const resolved = new URL(url, globalThis.location.href);
  if (resolved.protocol !== "http:" && resolved.protocol !== "https:") {
    throw new SceneRuntimeError(`refusing non-http(s) scene resource: ${resolved.protocol}`);
  }
  if (resolved.origin !== globalThis.location.origin) {
    throw new SceneRuntimeError(`refusing cross-origin scene resource: ${resolved.origin}`);
  }
  return resolved;
}

// Bounded, cached, same-origin fetch. `capBytes` is the hard payload
// cap; the response is drained byte-by-byte and refused the moment the
// cap is exceeded (Content-Length is checked first when present).
export async function fetchBounded(url, capBytes, { cache = true } = {}) {
  const resolved = assertSameOrigin(url);
  if (cache && fetchCache.has(resolved.href)) {
    const entry = fetchCache.get(resolved.href);
    fetchCache.delete(resolved.href);
    fetchCache.set(resolved.href, entry);
    return entry.bytes.slice(0);
  }
  const response = await globalThis.fetch(resolved.href, { cache: "no-store" });
  if (!response.ok) {
    throw new SceneRuntimeError(`scene resource fetch failed: ${resolved.href} (${response.status})`);
  }
  const declared = Number(response.headers.get("content-length") || 0);
  if (declared && declared > capBytes) {
    throw new SceneRuntimeError(
      `scene resource exceeds the ${capBytes} byte cap: ${resolved.href} (${declared})`,
    );
  }
  const reader = response.body ? response.body.getReader() : null;
  let bytes;
  if (!reader) {
    bytes = new Uint8Array(await response.arrayBuffer());
  } else {
    const chunks = [];
    let total = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      total += value.byteLength;
      if (total > capBytes) {
        await reader.cancel();
        throw new SceneRuntimeError(
          `scene resource exceeds the ${capBytes} byte cap: ${resolved.href}`,
        );
      }
      chunks.push(value);
    }
    bytes = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      bytes.set(chunk, offset);
      offset += chunk.byteLength;
    }
  }
  if (bytes.byteLength > capBytes) {
    throw new SceneRuntimeError(
      `scene resource exceeds the ${capBytes} byte cap: ${resolved.href}`,
    );
  }
  if (cache) {
    while (cache && fetchCacheBytes + bytes.byteLength > CACHE_MAX_BYTES && fetchCache.size > 0) {
      const oldestKey = fetchCache.keys().next().value;
      const oldest = fetchCache.get(oldestKey);
      fetchCacheBytes -= oldest.bytes.byteLength;
      fetchCache.delete(oldestKey);
    }
    if (fetchCacheBytes + bytes.byteLength <= CACHE_MAX_BYTES) {
      fetchCache.set(resolved.href, { bytes });
      fetchCacheBytes += bytes.byteLength;
    }
  }
  return bytes;
}

export function clearFetchCache() {
  fetchCache.clear();
  fetchCacheBytes = 0;
}

// Detect the best backend for the wasm runtime. Order is the D6 chain:
// WebGPU, then WebGL2, else the canvas2d marker (stay on the existing
// JS renderer).
export async function detectBackend(wasmModule) {
  const backend = wasmModule.detect_backend();
  if (backend !== BACKENDS.CANVAS2D) {
    return backend;
  }
  return BACKENDS.CANVAS2D;
}

// Connect the wasm runtime on the requested D6 lane, with the honest
// fallback: this helper never silently substitutes a lane — on failure
// it throws so the caller applies the D6 order explicitly.
export async function connectSceneRuntime(wasmModule, backend, { width, height }) {
  if (backend !== BACKENDS.WEBGPU && backend !== BACKENDS.WEBGL2) {
    throw new SceneRuntimeError(
      `the wasm runtime connects only the '${BACKENDS.WEBGPU}' and '${BACKENDS.WEBGL2}' lanes; ` +
        `'${backend}' means staying on the existing Canvas2D JS renderer (the D6 last resort)`,
    );
  }
  try {
    return await wasmModule.SceneRuntime.connect(backend, width, height);
  } catch (error) {
    throw new SceneRuntimeError(`wasm ${backend} connect failed: ${error}`, { cause: error });
  }
}

// Install asset payloads declared by a gate/serve asset manifest:
// [{ id, width, height, bin }]. Payload bytes fetch bounded + cached
// and enter the runtime through the bounded asset table; a payload
// over the asset cap fails the whole install (fail closed, never
// silently dropped).
export async function installAssets(runtime, wasmModule, entries, baseUrl) {
  for (const entry of entries) {
    const bytes = await fetchBounded(new URL(entry.bin, baseUrl).href, ASSET_MAX_BYTES);
    const expected = entry.width * entry.height * 4;
    if (bytes.byteLength !== expected) {
      throw new SceneRuntimeError(
        `asset payload size mismatch for ${entry.id}: got ${bytes.byteLength}, expected ${expected}`,
      );
    }
    await runtime.insert_asset(entry.id, entry.width, entry.height, bytes);
  }
}

// Register font bytes (the FFL boundary: fonts arrive as app-embedded
// bytes fetched same-origin — nothing is scanned implicitly and no
// system fallback exists in the browser).
export async function installFonts(runtime, fonts, baseUrl) {
  for (const font of fonts) {
    const bytes = await fetchBounded(new URL(font.url, baseUrl).href, ASSET_MAX_BYTES);
    await runtime.add_font_bytes(font.name, bytes);
  }
}

// Fetch + decode one image asset to RGBA bytes (png/jpeg/webp/svg —
// decoded through Image + canvas, no eval anywhere). Same-origin and
// byte-capped like every other scene fetch; the decoded payload enters
// the runtime's bounded asset table.
export async function fetchImageAssetRgba(url) {
  const bytes = await fetchBounded(url, ASSET_MAX_BYTES);
  return decodeImageBytesRgba(bytes);
}

// <img> sniffs raster formats (PNG/JPEG/WebP) from their magic bytes, but
// never SVG: an untyped SVG blob fails to decode. SVG markup is typed from
// its leading bytes; everything else stays untyped for the browser's sniff.
function svgBlobType(bytes) {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const head = new TextDecoder()
    .decode(view.subarray(0, 64))
    .replace(/^\uFEFF/, "")
    .trimStart();
  return head.startsWith("<svg") || head.startsWith("<?xml") ? "image/svg+xml" : "";
}

// Decode already-fetched image bytes to RGBA (the pdf lane's raster
// path): Blob → objectURL → Image → canvas readback. The bytes' origin
// is the CALLER's business — the scene resource fetches above stay
// same-origin by design, while the pdf lane's rasters arrive cross-origin
// (presigned urls, loaded the same way the React app loads them).
export async function decodeImageBytesRgba(bytes) {
  const type = svgBlobType(bytes);
  const blob = type ? new Blob([bytes], { type }) : new Blob([bytes]);
  const objectUrl = URL.createObjectURL(blob);
  try {
    const image = await new Promise((resolve, reject) => {
      const element = new Image();
      element.onload = () => resolve(element);
      element.onerror = () => reject(new SceneRuntimeError(`image decode failed`));
      element.src = objectUrl;
    });
    const canvas = document.createElement("canvas");
    canvas.width = image.naturalWidth || image.width;
    canvas.height = image.naturalHeight || image.height;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    context.drawImage(image, 0, 0);
    const data = context.getImageData(0, 0, canvas.width, canvas.height);
    return { width: canvas.width, height: canvas.height, bytes: data.data };
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

// Present one scene document and return the rendered frame outcome:
// { rgba: Uint8Array, checksum: string, adapter, backend }.
export async function renderSceneDocument(runtime, wasmModule, sceneJson) {
  const text = typeof sceneJson === "string" ? sceneJson : JSON.stringify(sceneJson);
  await runtime.present_scene(text);
  const rgba = await runtime.read_rgba();
  return {
    rgba,
    checksum: wasmModule.fnv1a64Bytes(rgba),
    adapter: runtime.adapter_name(),
    backend: runtime.backend(),
  };
}
