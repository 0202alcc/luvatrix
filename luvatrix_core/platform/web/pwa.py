"""PWA-by-default emission for built web apps (Alec's Dec 12 addendum).

Every web build is installable out of the box: a W3C web app manifest,
a versioned service worker that precaches the shell (plus the wasm lane
in rust-runtime mode) for offline launch, programmatic icons (no font
bytes ever ride an icon), and the iOS standalone surface (touch icon,
capable + status-bar metas, safe-area insets under viewport-fit=cover).

Everything here is stdlib-only: the PNG icons are encoded with zlib +
struct so no imaging dependency (and no font file) is ever involved.
"""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
import zlib


def write_png(path: Path, width: int, height: int, pixels: list[list[tuple[int, int, int]]]) -> None:
    """Write an 8-bit RGB PNG (stdlib zlib encoder; no imaging deps)."""
    raw = b"".join(
        b"\x00" + b"".join(struct.pack("BBB", *pixel) for pixel in row)
        for row in pixels
    )

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _icon_pixels(size: int, theme: tuple[int, int, int], maskable: bool) -> list[list[tuple[int, int, int]]]:
    """Deterministic app icon: a theme-colored rounded tile with a simple
    offset-square glyph. Maskable variants keep all art inside the 80%
    safe zone so any launcher crop stays clean."""
    tile = theme
    glyph = (
        min(255, tile[0] + 55),
        min(255, tile[1] + 55),
        min(255, tile[2] + 55),
    )
    inset = int(size * (0.18 if maskable else 0.08))
    span = size - 2 * inset
    glyph_inset = inset + max(2, int(span * 0.28))
    glyph_span = span - 2 * max(2, int(span * 0.28))
    pixels: list[list[tuple[int, int, int]]] = []
    for y in range(size):
        row: list[tuple[int, int, int]] = []
        for x in range(size):
            if inset <= x < inset + span and inset <= y < inset + span:
                if glyph_inset <= x < glyph_inset + glyph_span and glyph_inset <= y < glyph_inset + glyph_span:
                    row.append(glyph)
                else:
                    row.append(tile)
            else:
                row.append((0, 0, 0))
        pixels.append(row)
    return pixels


def write_app_icons(out_path: Path, theme_rgb: tuple[int, int, int]) -> list[dict[str, str]]:
    """Write 192 + 512 icons (any + maskable) and return manifest entries."""
    entries: list[dict[str, str]] = []
    for size in (192, 512):
        for purpose in ("any", "maskable"):
            name = f"icons/icon-{size}{'-maskable' if purpose == 'maskable' else ''}.png"
            write_png(out_path / name, size, size, _icon_pixels(size, theme_rgb, purpose == "maskable"))
            entries.append({"src": f"./{name}", "sizes": f"{size}x{size}", "purpose": purpose})
    return entries


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def write_web_manifest(
    out_path: Path,
    *,
    name: str,
    short_name: str,
    theme_rgb: tuple[int, int, int],
    background_rgb: tuple[int, int, int],
    icons: list[dict[str, str]],
) -> Path:
    manifest = {
        "name": name,
        "short_name": short_name,
        "start_url": "./",
        "scope": "./",
        "display": "standalone",
        "theme_color": _hex(theme_rgb),
        "background_color": _hex(background_rgb),
        "icons": icons,
    }
    path = out_path / "manifest.webmanifest"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def write_service_worker(out_path: Path, precache_paths: list[str]) -> Path:
    """Write the versioned shell-caching service worker.

    The cache version derives from the precached content, so every deploy
    with changed bytes installs a fresh cache; the activate step deletes
    every stale cache, so updates roll forward and offline launch always
    serves the newest visited deploy.
    """
    digest = hashlib.sha256(
        "\n".join(
            f"{path}:{(out_path / path.removeprefix('./')).read_bytes() if (out_path / path.removeprefix('./')).is_file() else ''}"
            for path in precache_paths
        ).encode("utf-8")
    ).hexdigest()[:16]
    worker = f"""// Luvatrix app-shell service worker (generated at build time).
// Versioned by the precached content: a new deploy changes the version,
// installs a fresh cache, and deletes stale ones on activate.
const CACHE_VERSION = "{digest}";
const PRECACHE = {json.dumps(precache_paths)};

self.addEventListener("install", (event) => {{
  event.waitUntil(
    caches.open(CACHE_VERSION).then((cache) => cache.addAll(PRECACHE))
  );
  self.skipWaiting();
}});

self.addEventListener("activate", (event) => {{
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE_VERSION).map((key) => caches.delete(key)))
    ).then(() => self.clients.claim())
  );
}});

self.addEventListener("fetch", (event) => {{
  const request = event.request;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) {{
    return;
  }}
  event.respondWith(
    caches.match(request, {{ ignoreSearch: true }}).then((cached) => {{
      if (cached) {{
        return cached;
      }}
      return fetch(request).then((response) => {{
        const copy = response.clone();
        caches.open(CACHE_VERSION).then((cache) => cache.put(request, copy));
        return response;
      }});
    }})
  );
}});
"""
    path = out_path / "sw.js"
    path.write_text(worker, encoding="utf-8")
    return path


def index_pwa_head(
    *,
    theme_rgb: tuple[int, int, int],
    touch_icon: str = "./icons/icon-192.png",
) -> str:
    """The <head> tags every installable build injects: the manifest link,
    the theme color, the iOS standalone surface, and the no-zoom native
    app behavior (Alec's Dec 12 iPhone finding: pinch and double-tap zoom
    must be OFF in both the Safari tab and standalone). The viewport meta
    caps the scale; iOS Safari ignores the meta in practice, so the
    gesture listeners preventDefault every multi-touch zoom gesture and
    touch-action kills the double-tap on the canvas."""
    return (
        f'    <link rel="manifest" href="./manifest.webmanifest">\n'
        f'    <meta name="theme-color" content="{_hex(theme_rgb)}">\n'
        f'    <link rel="apple-touch-icon" href="{touch_icon}">\n'
        f'    <meta name="apple-mobile-web-app-capable" content="yes">\n'
        f'    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">\n'
        f"    <style>\n"
        f"      html, body {{\n"
        f"        padding-left: env(safe-area-inset-left, 0px);\n"
        f"        padding-right: env(safe-area-inset-right, 0px);\n"
        f"        touch-action: manipulation;\n"
        f"      }}\n"
        f"      canvas {{ touch-action: none; }}\n"
        f"    </style>\n"
        f"    <script>\n"
        f"      // Native-app zoom behavior: pinch and double-tap zoom stay off.\n"
        f"      // iOS Safari ignores maximum-scale/user-scalable in practice, so\n"
        f"      // every zoom gesture is preventDefault'd non-passively too.\n"
        f"      for (const gesture of ['gesturestart', 'gesturechange', 'gestureend']) {{\n"
        f"        document.addEventListener(gesture, (event) => event.preventDefault());\n"
        f"      }}\n"
        f"      document.addEventListener('touchmove', (event) => {{\n"
        f"        if (event.touches && event.touches.length > 1) {{\n"
        f"          event.preventDefault();\n"
        f"        }}\n"
        f"      }}, {{ passive: false }});\n"
        f"    </script>\n"
    )


def index_service_worker_registration() -> str:
    return (
        "    <script>\n"
        "      if ('serviceWorker' in navigator) {\n"
        "        window.addEventListener('load', () => {\n"
        "          navigator.serviceWorker.register('./sw.js');\n"
        "        });\n"
        "      }\n"
        "    </script>\n"
    )