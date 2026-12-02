from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import struct
import zlib

from luvatrix_core.core.app_runtime import AppManifest, AppRuntime
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix


WEB_BUILD_SCHEMA_VERSION = 1

_ICON_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class WebBuildResult:
    app_dir: Path
    out_dir: Path
    manifest: AppManifest
    index_path: Path
    manifest_json_path: Path
    web_manifest_path: Path
    service_worker_path: Path
    cache_version: str


def build_web_app(app_dir: str | Path, out_dir: str | Path) -> WebBuildResult:
    app_path = Path(app_dir).resolve()
    out_path = Path(out_dir).resolve()
    manifest = _load_web_manifest(app_path)
    if manifest.platform_support and "web" not in manifest.platform_support:
        raise RuntimeError(
            f"app `{manifest.app_id}` does not support web; supported={','.join(sorted(manifest.platform_support))}"
        )

    if out_path.exists():
        shutil.rmtree(out_path)
    out_path.mkdir(parents=True, exist_ok=True)

    _copy_runtime_assets(out_path)
    _copy_python_shim(out_path)
    _copy_first_party_python_packages(out_path / "py")
    _copy_app_files(app_path, out_path / "app", exclude_paths={out_path})
    _copy_declared_assets(app_path, out_path / "assets", manifest.web.assets)
    _write_file_manifest(out_path / "py", out_path / "py_manifest.json", url_prefix="./py")
    _write_file_manifest(out_path / "app", out_path / "app_files.json", url_prefix="./app")

    manifest_json_path = out_path / "app_manifest.json"
    manifest_json_path.write_text(
        json.dumps(_web_manifest_payload(manifest), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    app_name = manifest.web.title or manifest.display_title or manifest.app_id
    short_name = _derive_short_name(app_name, manifest.web.short_name)
    default_color = _rgba_to_hex(manifest.display_bar_color_rgba)
    theme_color = manifest.web.theme_color or default_color
    background_color = manifest.web.background_color or default_color

    icons = _emit_pwa_icons(
        app_path,
        out_path,
        manifest,
        theme_color=theme_color,
        app_name=app_name,
    )
    web_manifest_path = _write_web_manifest(
        out_path,
        app_name=app_name,
        short_name=short_name,
        theme_color=theme_color,
        background_color=background_color,
        icons=icons,
    )
    index_path = _render_index_html(
        out_path,
        app_name=app_name,
        theme_color=theme_color,
        primary_icon_src=icons[0]["src"],
    )

    precache_assets, cache_version = _collect_precache_assets(out_path)
    service_worker_path = _write_service_worker(
        out_path,
        app_id=manifest.app_id,
        cache_version=cache_version,
        precache_assets=precache_assets,
    )

    return WebBuildResult(
        app_dir=app_path,
        out_dir=out_path,
        manifest=manifest,
        index_path=index_path,
        manifest_json_path=manifest_json_path,
        web_manifest_path=web_manifest_path,
        service_worker_path=service_worker_path,
        cache_version=cache_version,
    )


def _load_web_manifest(app_path: Path) -> AppManifest:
    runtime = AppRuntime(
        matrix=WindowMatrix(height=1, width=1),
        hdi=HDIThread(source=None),
        sensor_manager=SensorManagerThread(providers={}),
        host_os="web",
    )
    return runtime.load_manifest(app_path)


def _copy_runtime_assets(out_path: Path) -> None:
    src = Path(__file__).with_name("runtime_assets")
    for child in src.iterdir():
        dest = out_path / child.name
        if child.is_dir():
            shutil.copytree(child, dest)
        else:
            shutil.copy2(child, dest)


def _copy_python_shim(out_path: Path) -> None:
    src = Path(__file__).with_name("python_shim")
    shutil.copytree(src, out_path / "py")


def _copy_first_party_python_packages(dest: Path) -> None:
    project_root = Path(__file__).resolve().parents[3]
    for package_name in ("luvatrix_ui",):
        source = project_root / package_name
        if not source.exists():
            continue
        _copy_python_package(source, dest / package_name)


def _copy_python_package(source: Path, dest: Path) -> None:
    for child in source.rglob("*"):
        if child.is_dir():
            continue
        if "__pycache__" in child.parts or child.suffix in {".pyc", ".pyo"}:
            continue
        relative = child.relative_to(source)
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(child, target)


def _copy_app_files(app_path: Path, dest: Path, *, exclude_paths: set[Path] | None = None) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    resolved_excludes = {path.resolve() for path in exclude_paths or set()}
    for child in app_path.rglob("*"):
        resolved_child = child.resolve()
        if any(resolved_child == excluded or excluded in resolved_child.parents for excluded in resolved_excludes):
            continue
        if child.is_dir():
            continue
        if "__pycache__" in child.parts or child.suffix in {".pyc", ".pyo"}:
            continue
        relative = child.relative_to(app_path)
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(child, target)


def _copy_declared_assets(app_path: Path, dest: Path, assets: list[str]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for asset in assets:
        source = (app_path / asset).resolve()
        app_root = app_path.resolve()
        if source != app_root and app_root not in source.parents:
            raise ValueError(f"web asset escapes app directory: {asset}")
        if not source.exists():
            raise FileNotFoundError(f"web asset not found: {asset}")
        target = dest / asset
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            shutil.copy2(source, target)


def _write_file_manifest(root: Path, manifest_path: Path, *, url_prefix: str) -> None:
    entries: list[dict[str, str]] = []
    for child in sorted(root.rglob("*")):
        if child.is_dir():
            continue
        rel = child.relative_to(root).as_posix()
        entries.append({"path": rel, "url": f"{url_prefix}/{rel}"})
    manifest_path.write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _web_manifest_payload(manifest: AppManifest) -> dict[str, object]:
    return {
        "schema_version": WEB_BUILD_SCHEMA_VERSION,
        "app_id": manifest.app_id,
        "protocol_version": manifest.protocol_version,
        "entrypoint": manifest.entrypoint,
        "platform_support": manifest.platform_support,
        "display": {
            "native_width": manifest.display_native_width,
            "native_height": manifest.display_native_height,
            "title": manifest.display_title,
            "icon": manifest.display_icon,
            "bar_color_rgba": list(manifest.display_bar_color_rgba),
            "default_coordinate_frame": manifest.display_default_coordinate_frame,
        },
        "render": {
            "preferred": manifest.render_preferred,
            "fallbacks": manifest.render_fallbacks,
        },
        "web": asdict(manifest.web),
    }


def _rgba_to_hex(rgba: tuple[int, int, int, int]) -> str:
    r = max(0, min(255, int(rgba[0])))
    g = max(0, min(255, int(rgba[1])))
    b = max(0, min(255, int(rgba[2])))
    return f"#{r:02x}{g:02x}{b:02x}"


def _hex_to_rgba(hex_color: str) -> tuple[int, int, int, int]:
    digits = hex_color.lstrip("#")
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    if len(digits) == 6:
        return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16), 255)
    if len(digits) == 8:
        return (
            int(digits[0:2], 16),
            int(digits[2:4], 16),
            int(digits[4:6], 16),
            int(digits[6:8], 16),
        )
    return (2, 6, 23, 255)


def _derive_short_name(name: str, explicit_short_name: str | None) -> str:
    if explicit_short_name and explicit_short_name.strip():
        return explicit_short_name.strip()
    cleaned = " ".join(name.split()).strip()
    if len(cleaned) <= 12:
        return cleaned or "Luvatrix"
    return cleaned[:12].rstrip(" .-") or cleaned[:12]


def _detect_png_sizes(data: bytes) -> str:
    if len(data) >= 24 and data[:8] == _PNG_SIGNATURE and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        if width > 0 and height > 0:
            return f"{width}x{height}"
    return "any"


def _encode_solid_png(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    row = b"\x00" + bytes(rgba) * width
    raw = row * height

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, level=9))
        + _chunk(b"IEND", b"")
    )


def _render_default_svg_icon(*, theme_color: str, app_name: str) -> bytes:
    initial = next((ch.upper() for ch in app_name if ch.isalnum()), "L")
    bg = html.escape(theme_color, quote=True)
    glyph = html.escape(initial)
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">\n'
        f'  <rect width="512" height="512" rx="96" fill="{bg}"/>\n'
        '  <rect x="36" y="36" width="440" height="440" rx="72" fill="none" stroke="#e2e8f0" stroke-opacity="0.25" stroke-width="12"/>\n'
        f'  <text x="256" y="324" text-anchor="middle" font-family="system-ui, -apple-system, sans-serif" font-size="240" font-weight="700" fill="#e2e8f0">{glyph}</text>\n'
        "</svg>\n"
    )
    return svg.encode("utf-8")


def _emit_pwa_icons(
    app_path: Path,
    out_path: Path,
    manifest: AppManifest,
    *,
    theme_color: str,
    app_name: str,
) -> list[dict[str, str]]:
    icons_dir = out_path / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)

    icon_rel = manifest.web.icon
    if icon_rel is not None:
        if Path(icon_rel).is_absolute():
            raise ValueError(f"web icon escapes app directory: {icon_rel}")
        source = (app_path / icon_rel).resolve()
        app_root = app_path.resolve()
        if source != app_root and app_root not in source.parents:
            raise ValueError(f"web icon escapes app directory: {icon_rel}")
        if source.is_file():
            target = icons_dir / source.name
            shutil.copy2(source, target)
            suffix = source.suffix.lower()
            mime_type = _ICON_MIME_TYPES.get(suffix, "application/octet-stream")
            if suffix == ".svg":
                sizes = "any"
            elif suffix == ".png":
                sizes = _detect_png_sizes(target.read_bytes())
            else:
                sizes = "any"
            return [
                {
                    "src": f"./icons/{source.name}",
                    "sizes": sizes,
                    "type": mime_type,
                    "purpose": "any",
                }
            ]

    rgba = _hex_to_rgba(theme_color)
    (icons_dir / "icon-192.png").write_bytes(_encode_solid_png(192, 192, rgba))
    (icons_dir / "icon-512.png").write_bytes(_encode_solid_png(512, 512, rgba))
    (icons_dir / "icon.svg").write_bytes(_render_default_svg_icon(theme_color=theme_color, app_name=app_name))
    return [
        {
            "src": "./icons/icon-192.png",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": "./icons/icon-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": "./icons/icon.svg",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any maskable",
        },
    ]


def _write_web_manifest(
    out_path: Path,
    *,
    app_name: str,
    short_name: str,
    theme_color: str,
    background_color: str,
    icons: list[dict[str, str]],
) -> Path:
    payload = {
        "id": "./",
        "name": app_name,
        "short_name": short_name,
        "start_url": "./",
        "scope": "./",
        "display": "standalone",
        "theme_color": theme_color,
        "background_color": background_color,
        "icons": icons,
    }
    web_manifest_path = out_path / "manifest.webmanifest"
    web_manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return web_manifest_path


def _render_index_html(
    out_path: Path,
    *,
    app_name: str,
    theme_color: str,
    primary_icon_src: str,
) -> Path:
    index_path = out_path / "index.html"
    template = index_path.read_text(encoding="utf-8")

    escaped_title = html.escape(app_name)
    escaped_theme = html.escape(theme_color, quote=True)
    escaped_icon = html.escape(primary_icon_src, quote=True)
    head_injection = (
        f"<title>{escaped_title}</title>\n"
        f'    <meta name="theme-color" content="{escaped_theme}">\n'
        '    <link rel="manifest" href="./manifest.webmanifest">\n'
        f'    <link rel="icon" href="{escaped_icon}">'
    )
    if "<title>Luvatrix</title>" in template:
        rendered = template.replace("<title>Luvatrix</title>", head_injection, 1)
    else:
        rendered = template.replace("</head>", f"    {head_injection}\n  </head>", 1)

    sw_registration = (
        "    <script>\n"
        '      if ("serviceWorker" in navigator && window.isSecureContext) {\n'
        '        window.addEventListener("load", () => {\n'
        '          navigator.serviceWorker.register("./sw.js", { scope: "./" }).catch((err) => {\n'
        '            console.warn("[luvatrix] Service worker registration skipped:", err);\n'
        "          });\n"
        "        });\n"
        "      }\n"
        "    </script>\n"
        "  </body>"
    )
    if "  </body>" in rendered:
        rendered = rendered.replace("  </body>", sw_registration, 1)
    else:
        rendered = rendered.replace("</body>", sw_registration.lstrip(), 1)
    index_path.write_text(rendered, encoding="utf-8")
    return index_path


def _collect_precache_assets(out_path: Path) -> tuple[list[str], str]:
    rel_paths: list[str] = []
    hasher = hashlib.sha256()
    for child in sorted(out_path.rglob("*")):
        if not child.is_file():
            continue
        rel = child.relative_to(out_path).as_posix()
        if rel == "sw.js":
            continue
        data = child.read_bytes()
        rel_paths.append(rel)
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(str(len(data)).encode("ascii"))
        hasher.update(b"\x00")
        hasher.update(data)
        hasher.update(b"\x00")
    assets = sorted({"./"} | {f"./{rel}" for rel in rel_paths})
    return (assets, hasher.hexdigest())


def _sanitize_cache_slug(app_id: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", app_id.lower()).strip("-")
    return slug or "app"


def _write_service_worker(
    out_path: Path,
    *,
    app_id: str,
    cache_version: str,
    precache_assets: list[str],
) -> Path:
    cache_prefix = f"luvatrix-pwa-{_sanitize_cache_slug(app_id)}-"
    precache_json = json.dumps(precache_assets, indent=2)
    source = (
        "// Generated deterministically by `luvatrix build-web`.\n"
        f"const CACHE_PREFIX = {json.dumps(cache_prefix)};\n"
        f"const CACHE_VERSION = {json.dumps(cache_version)};\n"
        "const CACHE_NAME = `${CACHE_PREFIX}${CACHE_VERSION}`;\n"
        f"const PRECACHE_ASSETS = {precache_json};\n"
        "\n"
        'self.addEventListener("install", (event) => {\n'
        "  event.waitUntil(\n"
        "    caches\n"
        "      .open(CACHE_NAME)\n"
        "      .then((cache) => cache.addAll(PRECACHE_ASSETS))\n"
        "      .then(() => self.skipWaiting())\n"
        "  );\n"
        "});\n"
        "\n"
        'self.addEventListener("activate", (event) => {\n'
        "  event.waitUntil(\n"
        "    caches\n"
        "      .keys()\n"
        "      .then((keys) =>\n"
        "        Promise.all(\n"
        "          keys\n"
        "            .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME)\n"
        "            .map((key) => caches.delete(key))\n"
        "        )\n"
        "      )\n"
        "      .then(() => self.clients.claim())\n"
        "  );\n"
        "});\n"
        "\n"
        'self.addEventListener("fetch", (event) => {\n'
        "  const request = event.request;\n"
        '  if (request.method !== "GET") {\n'
        "    return;\n"
        "  }\n"
        "  const url = new URL(request.url, self.location.href);\n"
        "  if (url.origin !== self.location.origin) {\n"
        "    return;\n"
        "  }\n"
        "  event.respondWith(\n"
        "    caches.open(CACHE_NAME).then(async (cache) => {\n"
        "      const cached = await cache.match(request, { ignoreSearch: true });\n"
        "      if (cached) {\n"
        "        return cached;\n"
        "      }\n"
        "      try {\n"
        "        return await fetch(request);\n"
        "      } catch (err) {\n"
        '        if (request.mode === "navigate") {\n'
        '          const fallback = await cache.match("./index.html", { ignoreSearch: true });\n'
        "          if (fallback) {\n"
        "            return fallback;\n"
        "          }\n"
        "        }\n"
        "        throw err;\n"
        "      }\n"
        "    })\n"
        "  );\n"
        "});\n"
    )
    sw_path = out_path / "sw.js"
    sw_path.write_text(source, encoding="utf-8")
    return sw_path
