"""Manifest and factory smoke for the native iOS Nomic Assistant scaffold."""
from __future__ import annotations

from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]


def test_manifest_declares_ios_only_platform_support() -> None:
    from luvatrix.app import load_app_manifest

    manifest = load_app_manifest(APP_DIR, host_os="ios", host_arch="arm64")
    assert manifest.app_id == "ai.nomic.drive.assistant.native"
    assert list(manifest.platform_support) == ["ios"]
    assert manifest.entrypoint == "app_main:create"


def test_create_factory_builds_app_with_layout_regions() -> None:
    import sys

    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    from app_main import create

    app = create()
    assert app is not None
    layout = app.layout_snapshot(width=393, height=852)
    # Phone portrait: full-bleed list + composer (not a thin side column).
    assert layout["sidebar"]["width"] == 393
    assert layout["composer"]["width"] == 393
    assert layout["composer"]["height"] > 0
    import na_config

    assert (
        layout["composer"]["y"] + layout["composer"]["height"]
        == 852 - na_config.SAFE_AREA_BOTTOM_PX
    )
