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
    # Phone width stacks full-bleed; wide layout keeps side-by-side columns.
    phone = na_views.compute_layout(width=393, height=852, sidebar_width=256)
    top = na_config.SAFE_AREA_TOP_PX
    bottom = na_config.SAFE_AREA_BOTTOM_PX
    assert phone.sidebar.width == 393
    assert phone.composer.width == 393
    assert phone.composer.height == na_views.COMPOSER_HEIGHT
    assert phone.composer.y == 852 - bottom - na_views.COMPOSER_HEIGHT
    assert phone.transcript.width == 0.0

    wide = na_views.compute_layout(width=1024, height=768, sidebar_width=256)
    assert wide.sidebar == na_views.Rect(0, top, 256, 768 - top - bottom)
    assert wide.transcript.x == 256
    assert wide.composer.width == 1024 - 256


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

    # Wide layout exercises sidebar + transcript + composer together.
    primitives = na_views.build_scene_primitives(
        state,
        width=1024,
        height=768,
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

    phone = na_views.build_scene_primitives(state, width=393, height=852)
    phone_composer = next(p for p in phone if p.get("role") == "composer" and p["kind"] == "rect")
    assert phone_composer["width"] == 393

