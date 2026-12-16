from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil

from luvatrix_core.core.app_runtime import AppManifest, AppRuntime
from luvatrix_core.core.window_matrix import WindowMatrix
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.platform.web import pwa


WEB_BUILD_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class WebBuildResult:
    app_dir: Path
    out_dir: Path
    manifest: AppManifest
    index_path: Path
    manifest_json_path: Path
    scene_runtime_mode: str | None = None
    scene_json_path: Path | None = None


def build_web_app(
    app_dir: str | Path,
    out_dir: str | Path,
    *,
    scene_runtime: str | Path | None = None,
) -> WebBuildResult:
    """Build the static browser app.

    The default build ships the Pyodide browser runtime (the op-code
    command-buffer path — the D6 last resort stays the default and the
    fallback). With ``scene_runtime`` naming the app's scene v0 bundle
    (the RUST-09 emitted artifact, e.g. ``generated/scene.json``), the
    Rust-runtime mode ships the wasm runtime + the rust boot instead —
    the client renders the scene Python-free on WebGPU or WebGL2, and a
    wasm failure fails closed (PLT-4026: the Rust lane is Pyodide-free —
    no python, no Pyodide boot, no fallback).
    """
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

    rust_mode = scene_runtime is not None
    _copy_runtime_assets(out_path, rust_mode=rust_mode)
    if not rust_mode:
        _copy_python_shim(out_path)
        _copy_first_party_python_packages(out_path / "py")
    _copy_app_files(app_path, out_path / "app", exclude_paths={out_path}, rust_mode=rust_mode)
    _copy_declared_assets(app_path, out_path / "assets", manifest.web.assets)
    if not rust_mode:
        _write_file_manifest(out_path / "py", out_path / "py_manifest.json", url_prefix="./py")
    _write_file_manifest(out_path / "app", out_path / "app_files.json", url_prefix="./app")

    scene_runtime_mode = None
    scene_json_path = None
    if scene_runtime is not None:
        scene_json_path = _ship_scene_runtime(app_path, out_path, scene_runtime)

    manifest_json_path = out_path / "app_manifest.json"
    manifest_json_path.write_text(json.dumps(_web_manifest_payload(manifest, scene_runtime=scene_json_path), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if scene_json_path is not None:
        scene_runtime_mode = "rust"
    _write_pwa_assets(out_path, manifest)
    return WebBuildResult(
        app_dir=app_path,
        out_dir=out_path,
        manifest=manifest,
        index_path=out_path / "index.html",
        manifest_json_path=manifest_json_path,
        scene_runtime_mode=scene_runtime_mode,
        scene_json_path=scene_json_path,
    )


def _ship_scene_runtime(app_path: Path, out_path: Path, scene_runtime: str | Path) -> Path:
    """Ship the wasm runtime + the D6 fallback glue + the scene bundle.

    Fail closed with an actionable hint when the scene bundle is missing
    — a rust-mode page without a scene is never silently built. Fonts ride
    the FFL boundary: bytes copy only from explicit ``LUVATRIX_FONT_DIRS``
    (app-embedded at build time, never repo-vendored); no font ships when
    the source is unset.
    """
    scene_source = Path(scene_runtime)
    if not scene_source.is_absolute():
        scene_source = app_path / scene_source
    if not scene_source.exists():
        raise FileNotFoundError(
            f"scene bundle not found: {scene_source} (the rust-runtime mode ships a "
            "scene v0 document — point --rust-runtime at the app's emitted scene.json)"
        )
    wasm_source = _web_wasm_bundle_dir()
    for part in ("luvatrix_web.js", "luvatrix_web_bg.wasm"):
        if not (wasm_source / part).exists():
            raise FileNotFoundError(
                f"the wasm runtime bundle is missing {wasm_source / part}; build it with: "
                "cargo +1.95.0 build -p luvatrix-web --target wasm32-unknown-unknown "
                "--features webgl --release && wasm-bindgen --target web --out-dir "
                f"{wasm_source} rust/target/wasm32-unknown-unknown/release/luvatrix_web.wasm"
            )
    wasm_dir = out_path / "wasm"
    wasm_dir.mkdir(exist_ok=True)
    for part in ("luvatrix_web.js", "luvatrix_web_bg.wasm"):
        shutil.copy2(wasm_source / part, wasm_dir / part)
    glue_source = Path(__file__).resolve().parents[3] / "rust" / "shells" / "web" / "js" / "luvatrix-scene-runtime.js"
    shutil.copy2(glue_source, out_path / "runtime" / "luvatrix-scene-runtime.js")
    scene_dir = out_path / "scene"
    scene_dir.mkdir(exist_ok=True)
    shutil.copy2(scene_source, scene_dir / "scene.json")
    _ship_scene_fonts(out_path)
    return scene_dir / "scene.json"


def _web_wasm_bundle_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "rust" / "target" / "wasm-bundle"


def _write_pwa_assets(out_path: Path, manifest: AppManifest) -> None:
    """Emit the installable-by-default PWA surface (Alec's Dec 12 addendum).

    Every build ships a W3C manifest, generated icons (no font bytes), a
    versioned shell-caching service worker — the rust-runtime build also
    precaches the wasm lane — and the iOS standalone tags injected into
    the index. Automatic, never opt-in.
    """
    bar = list(manifest.display_bar_color_rgba or (0, 0, 0, 255))
    theme_rgb = (int(bar[0]), int(bar[1]), int(bar[2]))
    title = manifest.display_title or manifest.app_id or "Luvatrix"
    short_name = title.split()[0] if title else "Luvatrix"
    background_rgb = (2, 6, 23)  # the shipped page background (#020617)

    icons = pwa.write_app_icons(out_path, theme_rgb)
    pwa.write_web_manifest(
        out_path,
        name=title,
        short_name=short_name,
        theme_rgb=theme_rgb,
        background_rgb=background_rgb,
        icons=icons,
    )

    index_path = out_path / "index.html"
    index = index_path.read_text(encoding="utf-8")
    index = index.replace(
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, '
        'user-scalable=no, viewport-fit=cover">',
    )
    index = index.replace("  </head>", "  " + pwa.index_pwa_head(theme_rgb=theme_rgb) + "  </head>")
    index = index.replace("  </body>", "  " + pwa.index_service_worker_registration() + "  </body>")
    index_path.write_text(index, encoding="utf-8")

    precache = ["./", "./index.html", "./manifest.webmanifest", "./app_manifest.json"]
    runtime_dir = out_path / "runtime"
    if runtime_dir.is_dir():
        precache.extend(
            f"./runtime/{child.name}"
            for child in sorted(runtime_dir.iterdir())
            if child.is_file()
        )
    precache.extend(f"./{entry['src'].removeprefix('./')}" for entry in icons)
    wasm_dir = out_path / "wasm"
    if wasm_dir.is_dir():
        precache.extend(
            f"./wasm/{child.name}"
            for child in sorted(wasm_dir.iterdir())
            if child.is_file()
        )
    for optional in ("./scene/scene.json", "./fonts/fonts.json"):
        if (out_path / optional.removeprefix("./")).is_file():
            precache.append(optional)
    pwa.write_service_worker(out_path, precache)


def _ship_scene_fonts(out_path: Path) -> None:
    raw = os.environ.get("LUVATRIX_FONT_DIRS", "")
    font_dirs = [Path(part) for part in raw.split(os.pathsep) if part]
    if not font_dirs:
        return
    entries = []
    fonts_dir = out_path / "fonts"
    for font_dir in font_dirs:
        if not font_dir.is_dir():
            continue
        for font_file in sorted(font_dir.iterdir()):
            if font_file.suffix.lower() not in {".ttf", ".otf"}:
                continue
            fonts_dir.mkdir(exist_ok=True)
            shutil.copy2(font_file, fonts_dir / font_file.name)
            entries.append({"name": font_file.name, "url": f"./fonts/{font_file.name}"})
    if entries:
        (fonts_dir / "fonts.json").write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _load_web_manifest(app_path: Path) -> AppManifest:
    runtime = AppRuntime(
        matrix=WindowMatrix(height=1, width=1),
        hdi=HDIThread(source=None),
        sensor_manager=SensorManagerThread(providers={}),
        host_os="web",
    )
    return runtime.load_manifest(app_path)


def _copy_runtime_assets(out_path: Path, *, rust_mode: bool = False) -> None:
    src = Path(__file__).with_name("runtime_assets")
    if rust_mode:
        # The Rust/wasm lane is Pyodide-free by construction: the Pyodide
        # boot and the Canvas2D-lane helpers stay out, and the page boots
        # the rust lane directly (a wasm failure fails closed — there is no
        # fallback to fall to).
        out_path.mkdir(parents=True, exist_ok=True)
        (out_path / "runtime").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "rust-index.html", out_path / "index.html")
        shell_js = src.parents[3] / "rust" / "shells" / "web" / "js"
        for name in (
            "luvatrix-rust-boot.js",
            "luvatrix-nomic-data.js",
            "luvatrix-app-interactions.js",
            "luvatrix-scene-runtime.js",
        ):
            shutil.copy2(shell_js / name, out_path / "runtime" / name)
        # The icon-asset lane: the shell's own chrome's vector glyphs
        # (React's icon sources, captured as assets — never font bytes)
        # ship under runtime/icons/ for the boot's overlay registration.
        icons_src = src / "icons"
        if icons_src.is_dir():
            shutil.copytree(icons_src, out_path / "runtime" / "icons")
        # The onboarding hub's gallery renders (React's public/onboarding
        # PNGs, byte-identical) ship under runtime/onboarding/ — the data
        # bridge's fallback when the app origin serves no /onboarding.
        onboarding_src = src / "onboarding"
        if onboarding_src.is_dir():
            shutil.copytree(onboarding_src, out_path / "runtime" / "onboarding")
        return
    for child in src.iterdir():
        if child.name == "onboarding":
            continue  # rust-lane only: the Pyodide page has no gallery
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


def _copy_app_files(
    app_path: Path,
    dest: Path,
    *,
    exclude_paths: set[Path] | None = None,
    rust_mode: bool = False,
) -> None:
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
        # The Rust lane is Python-free: app .py sources stay out (the
        # scene bundle + assets are what render).
        if rust_mode and child.suffix == ".py":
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


def _web_manifest_payload(manifest: AppManifest, *, scene_runtime: Path | None = None) -> dict[str, object]:
    payload = {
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
    if scene_runtime is not None:
        # The Rust-runtime mode: the client's renderer swaps in behind the
        # D6 fallback chain (WebGPU -> WebGL2 -> the existing Canvas2D JS
        # renderer, which stays the default below and the last resort).
        payload["scene_runtime"] = {
            "mode": "rust",
            "scene_url": "./scene/scene.json",
            "wasm": "./wasm/luvatrix_web.js",
            "fonts_url": "./fonts/fonts.json",
        }
        # The Rust lane is Pyodide-free: the browser-Python package list
        # is meaningless there, so the key stays out of the manifest.
        payload["web"].pop("pyodide_packages", None)
    return payload
