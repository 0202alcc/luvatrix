from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import zlib

import pytest

from luvatrix_core.platform.web.build import build_web_app
from luvatrix_core.platform.web import server as web_server


ROOT = Path(__file__).resolve().parents[1]
FULL_SUITE = ROOT / "examples" / "full_suite_interactive"
HELLO_WORLD = ROOT / "examples" / "hello_world"


def _make_png(width: int, height: int, rgba: tuple[int, int, int, int] = (42, 111, 219, 255)) -> bytes:
    """Create a minimal valid RGBA PNG of the requested dimensions."""
    row = b"\x00" + bytes(rgba) * width
    raw = row * height

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def _png_dimensions(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return (width, height)


def _extract_sw_constant(sw_text: str, name: str) -> object:
    match = re.search(rf"const\s+{re.escape(name)}\s*=\s*(.+?);", sw_text, flags=re.DOTALL)
    assert match is not None, f"missing `{name}` constant in sw.js"
    return json.loads(match.group(1))


def _write_minimal_web_app(
    app_dir: Path,
    *,
    app_id: str = "tests.pwa_demo",
    extra_toml: str = "",
    body_py: str = "def create():\n    return object()\n",
) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    toml = (
        f'app_id = "{app_id}"\n'
        'protocol_version = "3"\n'
        'entrypoint = "app_main:create"\n'
        'platform_support = ["web"]\n'
        'required_capabilities = ["window.write"]\n'
        + extra_toml
    )
    (app_dir / "app.toml").write_text(toml, encoding="utf-8")
    (app_dir / "app_main.py").write_text(body_py, encoding="utf-8")
    return app_dir


def test_build_web_emits_valid_webmanifest_from_app_toml(tmp_path: Path) -> None:
    result = build_web_app(FULL_SUITE, tmp_path / "dist")

    manifest_path = result.out_dir / "manifest.webmanifest"
    assert manifest_path.exists()
    assert result.web_manifest_path == manifest_path

    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["id"] == "./"
    assert data["name"] == "examples.full_suite_interactive"
    assert isinstance(data["short_name"], str) and 1 <= len(data["short_name"]) <= 12
    assert data["display"] == "standalone"
    assert data["start_url"] == "./"
    assert data["scope"] == "./"
    assert data["theme_color"] == "#000000"
    assert data["background_color"] == "#000000"
    assert isinstance(data["icons"], list) and len(data["icons"]) >= 2

    sizes_seen: set[str] = set()
    for icon in data["icons"]:
        assert set(icon.keys()) >= {"src", "sizes", "type"}
        assert icon["src"].startswith("./")
        icon_file = (result.out_dir / icon["src"].removeprefix("./")).resolve()
        assert icon_file.is_file(), f"missing emitted icon: {icon['src']}"
        sizes_seen.add(icon["sizes"])
        if icon["type"] == "image/png":
            w, h = _png_dimensions(icon_file.read_bytes())
            assert icon["sizes"] == f"{w}x{h}"

    assert "192x192" in sizes_seen
    assert "512x512" in sizes_seen


def test_webmanifest_uses_display_and_web_overrides_and_custom_png_icon(tmp_path: Path) -> None:
    app_dir = _write_minimal_web_app(
        tmp_path / "app",
        app_id="dev.luvatrix.weather",
        extra_toml=(
            "\n[display]\n"
            'title = "Weather Station"\n'
            "bar_color_rgba = [18, 52, 86, 255]\n"
            'icon = "assets/app_icon.png"\n'
        ),
    )
    (app_dir / "assets").mkdir()
    custom_png = _make_png(192, 192, rgba=(18, 52, 86, 255))
    (app_dir / "assets" / "app_icon.png").write_bytes(custom_png)

    result = build_web_app(app_dir, tmp_path / "dist")
    data = json.loads(result.web_manifest_path.read_text(encoding="utf-8"))

    assert data["name"] == "Weather Station"
    assert data["short_name"] == "Weather Stat"
    assert data["theme_color"] == "#123456"
    assert data["background_color"] == "#123456"
    assert len(data["icons"]) == 1
    icon = data["icons"][0]
    assert icon["type"] == "image/png"
    assert icon["sizes"] == "192x192"
    emitted_icon = result.out_dir / icon["src"].removeprefix("./")
    assert emitted_icon.read_bytes() == custom_png


def test_webmanifest_respects_explicit_web_pwa_metadata_and_svg_icon(tmp_path: Path) -> None:
    app_dir = _write_minimal_web_app(
        tmp_path / "app",
        app_id="dev.luvatrix.notes",
        extra_toml=(
            "\n[display]\n"
            'title = "Display Title"\n'
            "bar_color_rgba = [0, 0, 0, 255]\n"
            "\n[web]\n"
            'title = "Field Notes Pro"\n'
            'short_name = "FieldNotes"\n'
            'theme_color = "#0f172a"\n'
            'background_color = "#1e293b"\n'
            'icon = "assets/logo.svg"\n'
        ),
    )
    (app_dir / "assets").mkdir()
    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="28"/></svg>\n'
    (app_dir / "assets" / "logo.svg").write_bytes(svg_bytes)

    result = build_web_app(app_dir, tmp_path / "dist")
    data = json.loads(result.web_manifest_path.read_text(encoding="utf-8"))

    assert data["name"] == "Field Notes Pro"
    assert data["short_name"] == "FieldNotes"
    assert data["theme_color"] == "#0f172a"
    assert data["background_color"] == "#1e293b"
    assert len(data["icons"]) == 1
    icon = data["icons"][0]
    assert icon["type"] == "image/svg+xml"
    assert icon["sizes"] == "any"
    assert (result.out_dir / icon["src"].removeprefix("./")).read_bytes() == svg_bytes


def test_webmanifest_falls_back_to_generated_icons_when_declared_icon_missing(tmp_path: Path) -> None:
    # examples/hello_world declares icon = "assets/icon.png" without shipping the file.
    result = build_web_app(HELLO_WORLD, tmp_path / "dist")
    data = json.loads(result.web_manifest_path.read_text(encoding="utf-8"))

    assert data["name"] == "Hello World App"
    assert len(data["icons"]) >= 2
    for icon in data["icons"]:
        assert (result.out_dir / icon["src"].removeprefix("./")).is_file()


def test_build_web_rejects_icon_escaping_app_directory(tmp_path: Path) -> None:
    app_dir = _write_minimal_web_app(
        tmp_path / "app",
        extra_toml='\n[web]\nicon = "../outside.png"\n',
    )
    (tmp_path / "outside.png").write_bytes(_make_png(16, 16))

    with pytest.raises(ValueError, match="icon"):
        build_web_app(app_dir, tmp_path / "dist")


def test_build_web_rejects_invalid_web_color_metadata(tmp_path: Path) -> None:
    app_dir = _write_minimal_web_app(
        tmp_path / "app",
        extra_toml='\n[web]\ntheme_color = "not-a-hex-color"\n',
    )

    with pytest.raises(ValueError, match="theme_color"):
        build_web_app(app_dir, tmp_path / "dist")


def test_service_worker_precaches_all_emitted_assets_with_deterministic_hash(tmp_path: Path) -> None:
    out_a = tmp_path / "dist-a"
    out_b = tmp_path / "dist-b"

    result_a = build_web_app(FULL_SUITE, out_a)
    result_b = build_web_app(FULL_SUITE, out_b)

    sw_path = out_a / "sw.js"
    assert sw_path.exists()
    assert result_a.service_worker_path == sw_path
    assert re.fullmatch(r"[0-9a-f]{64}", result_a.cache_version)

    sw_a = sw_path.read_text(encoding="utf-8")
    sw_b = (out_b / "sw.js").read_text(encoding="utf-8")
    assert result_a.cache_version == result_b.cache_version
    assert sw_a == sw_b
    assert (out_a / "manifest.webmanifest").read_text(encoding="utf-8") == (
        out_b / "manifest.webmanifest"
    ).read_text(encoding="utf-8")

    version = _extract_sw_constant(sw_a, "CACHE_VERSION")
    precache = _extract_sw_constant(sw_a, "PRECACHE_ASSETS")
    assert version == result_a.cache_version
    assert isinstance(precache, list)
    assert "./" in precache
    assert "./sw.js" not in precache

    emitted_files = {
        f"./{path.relative_to(out_a).as_posix()}"
        for path in out_a.rglob("*")
        if path.is_file() and path.name != "sw.js"
    }
    expected_precache = sorted({"./"} | emitted_files)
    assert precache == expected_precache
    assert "./index.html" in precache
    assert "./manifest.webmanifest" in precache
    assert "./app_manifest.json" in precache
    assert "./py_manifest.json" in precache
    assert "./app_files.json" in precache
    assert "./runtime/luvatrix-web.js" in precache
    assert "./app/app_main.py" in precache


def test_service_worker_cache_version_invalidates_when_app_changes(tmp_path: Path) -> None:
    app_dir = _write_minimal_web_app(
        tmp_path / "app",
        app_id="dev.luvatrix.counter",
        body_py="VALUE = 1\ndef create():\n    return object()\n",
    )
    first = build_web_app(app_dir, tmp_path / "dist-v1")
    first_sw = first.service_worker_path.read_text(encoding="utf-8")

    (app_dir / "app_main.py").write_text("VALUE = 2\ndef create():\n    return object()\n", encoding="utf-8")
    second = build_web_app(app_dir, tmp_path / "dist-v2")
    second_sw = second.service_worker_path.read_text(encoding="utf-8")

    assert first.cache_version != second.cache_version
    assert _extract_sw_constant(first_sw, "CACHE_PREFIX") == _extract_sw_constant(second_sw, "CACHE_PREFIX")
    assert _extract_sw_constant(first_sw, "CACHE_VERSION") != _extract_sw_constant(second_sw, "CACHE_VERSION")


def test_index_html_wires_manifest_meta_and_safe_sw_registration(tmp_path: Path) -> None:
    app_dir = _write_minimal_web_app(
        tmp_path / "app",
        app_id="dev.luvatrix.html_test",
        extra_toml=(
            "\n[display]\n"
            'title = "My <App> & Demo"\n'
            "bar_color_rgba = [10, 20, 30, 255]\n"
        ),
    )
    result = build_web_app(app_dir, tmp_path / "dist")
    html = result.index_path.read_text(encoding="utf-8")

    assert "<title>My &lt;App&gt; &amp; Demo</title>" in html
    assert '<link rel="manifest" href="./manifest.webmanifest">' in html
    assert '<meta name="theme-color" content="#0a141e">' in html
    assert '<link rel="icon" href="./icons/' in html
    # Existing stage/runtime elements remain intact for build-web / serve-web.
    assert '<canvas id="stage"' in html
    assert '<canvas id="stage3d"' in html
    assert 'src="./runtime/luvatrix-web.js' in html
    # Safe SW registration guarded by feature check, secure context, load event, and catch handler.
    assert '"serviceWorker" in navigator' in html
    assert "window.isSecureContext" in html
    assert 'navigator.serviceWorker.register("./sw.js"' in html
    assert ".catch(" in html


def test_serve_web_handler_registers_pwa_mime_types() -> None:
    handler_cls = getattr(web_server, "WebAppRequestHandler", None)
    assert handler_cls is not None, "WebAppRequestHandler not exposed on web.server"
    assert handler_cls.extensions_map[".webmanifest"] == "application/manifest+json"
    assert "javascript" in handler_cls.extensions_map[".js"]


def test_generated_service_worker_offline_lifecycle_in_node(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    result = build_web_app(FULL_SUITE, tmp_path / "dist")
    sw_path = result.service_worker_path

    driver = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");

const swSource = fs.readFileSync(process.argv[1], "utf8");
const expectedVersion = process.argv[2];

const listeners = new Map();
const store = new Map();
// Pre-populate one stale cache for the same app and one unrelated cache.
let skippedWaiting = false;
let claimed = false;

const cachesMock = {
  async open(name) {
    if (!store.has(name)) store.set(name, new Map());
    const bucket = store.get(name);
    return {
      async addAll(urls) {
        for (const u of urls) {
          const abs = new URL(u, "https://app.example/sub/").href;
          bucket.set(abs, { url: abs, status: 200, body: `cached:${u}` });
        }
      },
      async match(request, opts = {}) {
        const rawUrl = typeof request === "string" ? request : request.url;
        const parsed = new URL(rawUrl, "https://app.example/sub/");
        if (opts.ignoreSearch) parsed.search = "";
        return bucket.get(parsed.href) || undefined;
      },
    };
  },
  async keys() {
    return Array.from(store.keys());
  },
  async delete(name) {
    return store.delete(name);
  },
};

const selfMock = {
  location: new URL("https://app.example/sub/sw.js"),
  addEventListener(type, fn) {
    listeners.set(type, fn);
  },
  async skipWaiting() {
    skippedWaiting = true;
  },
  clients: {
    async claim() {
      claimed = true;
    },
  },
};

const sandbox = {
  self: selfMock,
  caches: cachesMock,
  URL,
  fetch: async () => {
    throw new Error("offline");
  },
  console,
};

vm.runInNewContext(swSource, sandbox, { filename: "sw.js" });

(async () => {
  // 1. Install caches all precache assets and calls skipWaiting().
  let installPromise;
  listeners.get("install")({
    waitUntil(p) {
      installPromise = p;
    },
  });
  await installPromise;
  assert.equal(skippedWaiting, true);

  const activeCacheName = Array.from(store.keys()).find((k) => k.endsWith(expectedVersion));
  assert.ok(activeCacheName, "expected active cache with version hash");
  const prefix = activeCacheName.slice(0, activeCacheName.length - expectedVersion.length);

  // Add a stale cache from an older build and an unrelated cache from another app.
  store.set(`${prefix}0000000000000000`, new Map());
  store.set("unrelated-other-app-v1", new Map());

  // 2. Activate removes stale caches with same prefix, preserves unrelated caches, claims clients.
  let activatePromise;
  listeners.get("activate")({
    waitUntil(p) {
      activatePromise = p;
    },
  });
  await activatePromise;
  assert.equal(claimed, true);
  assert.equal(store.has(`${prefix}0000000000000000`), false);
  assert.equal(store.has(activeCacheName), true);
  assert.equal(store.has("unrelated-other-app-v1"), true);

  // 3. Offline fetch serves cache-busted asset URLs (e.g. app_manifest.json?v=123).
  let responsePromise;
  listeners.get("fetch")({
    request: {
      method: "GET",
      mode: "cors",
      url: "https://app.example/sub/app_manifest.json?v=cachebust123",
    },
    respondWith(p) {
      responsePromise = p;
    },
  });
  const manifestResp = await responsePromise;
  assert.ok(manifestResp);
  assert.equal(manifestResp.body, "cached:./app_manifest.json");

  // 4. Offline navigation falls back to ./index.html.
  let navPromise;
  listeners.get("fetch")({
    request: {
      method: "GET",
      mode: "navigate",
      url: "https://app.example/sub/deep-route",
    },
    respondWith(p) {
      navPromise = p;
    },
  });
  const navResp = await navPromise;
  assert.ok(navResp);
  assert.equal(navResp.body, "cached:./index.html");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""

    completed = subprocess.run(
        [node, "-e", driver, str(sw_path), result.cache_version],
        check=False,
        text=True,
        capture_output=True,
    )
    if completed.returncode < 0 and "Library not loaded" in completed.stderr:
        pytest.skip("node is installed but cannot load its dynamic libraries")
    assert completed.returncode == 0, completed.stderr + completed.stdout
