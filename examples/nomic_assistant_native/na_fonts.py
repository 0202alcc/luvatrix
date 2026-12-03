"""Register the Nomic brand font (Switzer) for Luvatrix scene text.

Drive / docs ship Switzer via Fontshare (FFL). Metal scene chrome loads the
bundled TTFs through ``LUVATRIX_FONT_DIRS`` + Pillow/FreeType — the same path
Phosphor icons use — rather than UIAppFonts/CTFontManager.
"""
from __future__ import annotations

import os
from pathlib import Path

import na_config

_APP_DIR = Path(__file__).resolve().parent


def fonts_dir() -> Path:
    return _APP_DIR / "assets" / "fonts"


def register_app_fonts() -> Path:
    """Ensure Switzer is discoverable by ``_resolve_system_font_path``.

    Always prepends this app's ``assets/fonts`` to ``LUVATRIX_FONT_DIRS`` and
    clears the renderer discovery cache so a prior Menlo/system fallback cannot
    stick after the brand TTFs become visible.
    """
    path = fonts_dir()
    if not path.is_dir():
        return path
    current = [p for p in os.environ.get("LUVATRIX_FONT_DIRS", "").split(os.pathsep) if p.strip()]
    resolved = str(path.resolve())
    # Keep brand fonts first even if a stale system path was injected earlier.
    rest = [p for p in current if p != resolved]
    os.environ["LUVATRIX_FONT_DIRS"] = os.pathsep.join([resolved, *rest])
    try:
        from luvatrix_core.core.ui_frame_renderer import _clear_font_discovery_cache

        _clear_font_discovery_cache()
    except Exception:  # noqa: BLE001
        pass
    return path


def resolve_brand_font_path(*, family: str | None = None) -> str:
    register_app_fonts()
    wanted = family or na_config.FONT_FAMILY
    try:
        from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

        return str(_resolve_system_font_path(wanted) or "")
    except Exception:  # noqa: BLE001
        # Fall back to an explicit file when the renderer helpers are unavailable.
        for name in ("Switzer-500.ttf", "Switzer-400.ttf", "Switzer-600.ttf"):
            candidate = fonts_dir() / name
            if candidate.is_file():
                return str(candidate.resolve())
        return ""
