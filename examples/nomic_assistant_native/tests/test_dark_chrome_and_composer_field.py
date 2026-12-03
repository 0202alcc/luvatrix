"""Contracts for dark edge-to-edge chrome and native composer text field wiring."""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
ROOT = APP_DIR.parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_config
import na_store
import na_views


def test_palette_is_dark_edge_to_edge_chrome() -> None:
    # Match WKWebView shell learning: ~#1c1c1c host, light glyphs.
    assert na_config.COLOR_BG[0] <= 40
    assert na_config.COLOR_BG[1] <= 40
    assert na_config.COLOR_BG[2] <= 40
    assert na_config.COLOR_FG[0] >= 200
    assert na_config.SAFE_AREA_TOP_PX >= 40.0
    assert na_config.SAFE_AREA_BOTTOM_PX >= 20.0


def test_layout_pads_safe_area_and_keeps_composer_above_home_indicator() -> None:
    layout = na_views.compute_layout(width=393.0, height=852.0)
    assert layout.header.y >= na_config.SAFE_AREA_TOP_PX - 0.5
    assert layout.composer.y + layout.composer.height <= 852.0 - na_config.SAFE_AREA_BOTTOM_PX + 0.5
    assert layout.sidebar.y >= na_config.SAFE_AREA_TOP_PX - 0.5


def test_scene_primitives_use_dark_surfaces() -> None:
    store = na_store.AssistantStore(needs_login=False, status_message="Signed in as Alec")
    store.sessions = [
        na_store.SessionSummary(
            id="11111111-1111-4111-8111-111111111111",
            title="Recent one",
            status="finished",
        )
    ]
    # Wide layout includes transcript; phone stack omits the empty column rect.
    prims = na_views.build_scene_primitives(store, width=1024.0, height=768.0)
    by_role = {p["role"]: p for p in prims if p["kind"] == "rect"}
    assert by_role["sidebar"]["color"][0] <= 50
    assert by_role["transcript"]["color"][0] <= 50
    assert by_role["composer"]["color"][0] <= 60


def test_app_delegate_forces_light_status_bar_over_dark_root() -> None:
    app_delegate_path = ROOT / "ios" / "Luvatrix" / "AppDelegate.swift"
    tmpl_path = (
        ROOT
        / "luvatrix_core"
        / "templates"
        / "native"
        / "ios"
        / "Luvatrix"
        / "AppDelegate.swift"
    )
    if not app_delegate_path.is_file() or not tmpl_path.is_file():
        # drive-next mirrors the app package only; Swift lives in luvatrix.
        return
    for path in (app_delegate_path, tmpl_path):
        source = path.read_text(encoding="utf-8")
        assert "preferredStatusBarStyle" in source
        assert ".lightContent" in source
        assert "28.0 / 255.0" in source or "#1C1C1C" in source or "28.0/255" in source


def test_swift_declares_text_field_bridge_selectors() -> None:
    swift_path = ROOT / "ios" / "Luvatrix" / "LuvatrixWebViewBridge.swift"
    tmpl_path = (
        ROOT
        / "luvatrix_core"
        / "templates"
        / "native"
        / "ios"
        / "Luvatrix"
        / "LuvatrixWebViewBridge.swift"
    )
    if not swift_path.is_file() or not tmpl_path.is_file():
        return
    swift = swift_path.read_text(encoding="utf-8")
    tmpl = tmpl_path.read_text(encoding="utf-8")
    assert swift == tmpl
    for token in (
        "@objc(createTextField:)",
        "@objc(setTextFieldValue:value:)",
        "@objc(textFieldValue:)",
        "@objc(focusTextField:)",
        "@objc(resignTextField:)",
        "UITextField",
        "text_change",
        "text_submit",
    ):
        assert token in swift, token
