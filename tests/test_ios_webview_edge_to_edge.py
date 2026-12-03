"""Contracts for iOS fill-window WKWebView: edge-to-edge, no zoom, no outer scroll.

These guard the physical-device Nomic Assistant shell (drive-desktop fill_window)
against white safe-area bars, pinch/double-tap zoom, and document rubber-banding.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IOS_SWIFT = ROOT / "ios" / "Luvatrix" / "LuvatrixWebViewBridge.swift"
TMPL_SWIFT = (
    ROOT
    / "luvatrix_core"
    / "templates"
    / "native"
    / "ios"
    / "Luvatrix"
    / "LuvatrixWebViewBridge.swift"
)
IOS_PLIST = ROOT / "ios" / "Luvatrix" / "Info.plist"
TMPL_PLIST = (
    ROOT
    / "luvatrix_core"
    / "templates"
    / "native"
    / "ios"
    / "Luvatrix"
    / "Info.plist"
)
IOS_PROJECT_YML = ROOT / "ios" / "project.yml"
TMPL_PROJECT_YML = ROOT / "luvatrix_core" / "templates" / "native" / "ios" / "project.yml"
APP_DELEGATE = ROOT / "ios" / "Luvatrix" / "AppDelegate.swift"
TMPL_APP_DELEGATE = (
    ROOT
    / "luvatrix_core"
    / "templates"
    / "native"
    / "ios"
    / "Luvatrix"
    / "AppDelegate.swift"
)


def _swift_sources() -> list[Path]:
    return [IOS_SWIFT, TMPL_SWIFT]


def test_fill_window_pins_to_superview_not_safe_area() -> None:
    for path in _swift_sources():
        source = path.read_text(encoding="utf-8")
        assert "fillWindow" in source
        # Edge-to-edge: pin to the host view itself.
        assert "hostView.topAnchor" in source or "equalTo: hostView.topAnchor" in source
        assert "hostView.bottomAnchor" in source or "equalTo: hostView.bottomAnchor" in source
        # Must not inset under the status bar / home indicator via safe area guides.
        assert "safeAreaLayoutGuide.topAnchor" not in source
        assert "safeAreaLayoutGuide.bottomAnchor" not in source


def test_scroll_view_disables_outer_bounce_and_zoom() -> None:
    for path in _swift_sources():
        source = path.read_text(encoding="utf-8")
        assert "contentInsetAdjustmentBehavior" in source
        assert ".never" in source
        assert "isScrollEnabled = false" in source or "isScrollEnabled=false" in source
        assert "bounces = false" in source or "bounces=false" in source
        assert "alwaysBounceVertical = false" in source or "alwaysBounceVertical=false" in source
        assert "minimumZoomScale = 1" in source or "minimumZoomScale=1" in source
        assert "maximumZoomScale = 1" in source or "maximumZoomScale=1" in source
        assert "viewForZooming" in source


def test_dark_chrome_and_non_opaque_webview() -> None:
    for path in _swift_sources():
        source = path.read_text(encoding="utf-8")
        assert "isOpaque = false" in source or "isOpaque=false" in source
        # Default chrome for fill-window shells (Nomic dark).
        assert "#1C1C1C" in source or "#1c1c1c" in source


def test_user_script_injects_viewport_fit_and_overflow_lock() -> None:
    for path in _swift_sources():
        source = path.read_text(encoding="utf-8")
        assert "WKUserScript" in source
        assert "viewport-fit=cover" in source
        assert "user-scalable=no" in source or "user-scalable=0" in source
        assert "maximum-scale=1" in source
        assert "overflow: hidden !important" in source or "overflow:hidden !important" in source
        assert "overscroll-behavior" in source
        assert "env(safe-area-inset-top)" in source
        assert "font-size: 16px !important" in source or "font-size:16px !important" in source
        assert "jsonBool" in source  # NSNumber-safe fill_window parsing


def test_status_bar_style_is_light() -> None:
    for plist_path, yml_path in (
        (IOS_PLIST, IOS_PROJECT_YML),
        (TMPL_PLIST, TMPL_PROJECT_YML),
    ):
        plist = plist_path.read_text(encoding="utf-8")
        yml = yml_path.read_text(encoding="utf-8")
        assert (
            "UIStatusBarStyleLightContent" in plist
            or "UIStatusBarStyleLightContent" in yml
        )
        assert (
            "UIViewControllerBasedStatusBarAppearance" in plist
            or "UIViewControllerBasedStatusBarAppearance" in yml
        )
    for path in (APP_DELEGATE, TMPL_APP_DELEGATE):
        source = path.read_text(encoding="utf-8")
        assert "preferredStatusBarStyle" in source
        assert ".lightContent" in source


def test_repo_and_template_swift_stay_in_parity() -> None:
    assert IOS_SWIFT.read_text(encoding="utf-8") == TMPL_SWIFT.read_text(encoding="utf-8")
