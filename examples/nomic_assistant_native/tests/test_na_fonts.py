"""Brand font (Switzer) registration for native scene chrome."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_config
import na_fonts
import na_store
import na_views


def test_brand_font_files_are_bundled() -> None:
    fonts = na_fonts.fonts_dir()
    assert (fonts / "Switzer-400.ttf").is_file()
    assert (fonts / "Switzer-500.ttf").is_file()
    assert (fonts / "Switzer-600.ttf").is_file()
    assert (fonts / "FFL.txt").is_file()
    assert na_config.FONT_FAMILY == "Switzer"


def test_register_app_fonts_resolves_switzer(monkeypatch) -> None:
    monkeypatch.delenv("LUVATRIX_FONT_DIRS", raising=False)
    path = na_fonts.register_app_fonts()
    assert path == na_fonts.fonts_dir()
    assert str(path) in os.environ.get("LUVATRIX_FONT_DIRS", "")
    resolved = na_fonts.resolve_brand_font_path()
    assert resolved
    assert "Switzer" in Path(resolved).name


def test_scene_primitives_request_switzer_font_family() -> None:
    store = na_store.AssistantStore()
    store.needs_login = False
    store.status_message = "Signed in as Alec"
    store.sessions = [na_store.SessionSummary(id="s1", title="Hello", status="finished")]
    store.composer_text = "Draft"
    prims = na_views.build_scene_primitives(store, width=390, height=844)
    text = [p for p in prims if p["kind"] == "text"]
    assert text
    assert all(p.get("font_family") == "Switzer" for p in text)
    roles = {p["role"] for p in text}
    assert {"sidebar", "header", "composer"} <= roles
