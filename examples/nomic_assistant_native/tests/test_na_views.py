"""Minimal native scene layout: sidebar + transcript + composer chrome."""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_config
import na_store
import na_views


def test_layout_regions_match_mvp_geometry() -> None:
    layout = na_views.compute_layout(width=393, height=852, sidebar_width=256)
    top = na_config.SAFE_AREA_TOP_PX
    bottom = na_config.SAFE_AREA_BOTTOM_PX
    assert layout.sidebar == na_views.Rect(0, top, 256, 852 - top - bottom)
    assert layout.transcript.x == 256
    assert layout.transcript.width == 393 - 256
    assert layout.composer.height == na_views.COMPOSER_HEIGHT
    assert layout.composer.y == 852 - bottom - na_views.COMPOSER_HEIGHT
    assert layout.composer.width == layout.transcript.width


def test_build_scene_primitives_include_sidebar_transcript_composer() -> None:
    state = na_store.AssistantStore()
    state.sessions = [
        na_store.SessionSummary(id="s1", title="Review plans", status="finished"),
        na_store.SessionSummary(id="s2", title="New session", status="running"),
    ]
    state.active_session_id = "s1"
    state.messages = [
        na_store.ChatMessage(id="m1", role="user", text="Hello"),
        na_store.ChatMessage(id="m2", role="assistant", text="Hi Alec"),
    ]
    state.composer_text = "Follow-up"

    primitives = na_views.build_scene_primitives(
        state,
        width=393,
        height=852,
    )
    kinds = {p["kind"] for p in primitives}
    assert "rect" in kinds
    assert "text" in kinds
    labels = [p["text"] for p in primitives if p["kind"] == "text"]
    assert "New Session" in labels
    assert "Review plans" in labels
    assert "Hello" in labels
    assert "Hi Alec" in labels
    assert "Task Nomic with anything..." in labels or "Follow-up" in labels
    assert any(p.get("role") == "sidebar" for p in primitives)
    assert any(p.get("role") == "transcript" for p in primitives)
    assert any(p.get("role") == "composer" for p in primitives)
