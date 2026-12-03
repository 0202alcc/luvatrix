"""Phone portrait uses a full-width stacked list + composer (not a thin side column)."""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_config
import na_views


def test_phone_width_stacks_full_bleed_sidebar_and_composer() -> None:
    layout = na_views.compute_layout(width=393.0, height=852.0, sidebar_width=256.0)
    assert layout.sidebar.x == 0.0
    assert layout.sidebar.width == 393.0
    assert layout.composer.x == 0.0
    assert layout.composer.width == 393.0
    assert layout.composer.height == na_config.COMPOSER_HEIGHT
    assert layout.composer.y + layout.composer.height == 852.0 - na_config.SAFE_AREA_BOTTOM_PX
    # No thin main column on phone — transcript is collapsed until wide layout.
    assert layout.transcript.width == 0.0


def test_wide_layout_keeps_side_by_side_columns() -> None:
    layout = na_views.compute_layout(width=1024.0, height=768.0, sidebar_width=256.0)
    assert layout.sidebar.width == 256.0
    assert layout.transcript.x == 256.0
    assert layout.composer.x == 256.0
    assert layout.composer.width == 1024.0 - 256.0


def test_phone_primitives_omit_zero_size_rects() -> None:
    """Zero-size transcript/header must not be emitted — scene graph rejects them."""
    import na_store

    store = na_store.AssistantStore(needs_login=False, status_message="Signed in as Alec")
    prims = na_views.build_scene_primitives(store, width=393.0, height=852.0)
    rects = [p for p in prims if p["kind"] == "rect"]
    assert rects
    assert all(p["width"] > 0 and p["height"] > 0 for p in rects)
    assert not any(p.get("role") == "transcript" for p in rects)


def test_phone_status_does_not_overlap_brand_wordmark() -> None:
    import na_store

    store = na_store.AssistantStore(needs_login=False, status_message="Signed in as Alec")
    prims = na_views.build_scene_primitives(store, width=393.0, height=852.0)
    brand = next(p for p in prims if p.get("text") == "Nomic")
    status = next(p for p in prims if p.get("text") == "Signed in as Alec")
    # Status sits under "New Session", not on the brand baseline.
    assert status["y"] >= brand["y"] + na_config.FONT_SIZE_BRAND_PX
