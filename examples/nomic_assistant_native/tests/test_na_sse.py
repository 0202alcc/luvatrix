"""Session-list SSE frame parse + store patches (no network)."""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_sse
import na_store


def test_parse_sse_chunks_status_title_heartbeat() -> None:
    raw = (
        "event: heartbeat\n"
        "data: {}\n"
        "\n"
        "event: list.status\n"
        'data: {"sessionId":"s1","sessionStatus":"running","updatedAt":"2026-12-02T23:00:00.000Z"}\n'
        "\n"
        "event: list.title\n"
        'data: {"sessionId":"s1","title":"Review plans"}\n'
        "\n"
    )
    frames = list(na_sse.parse_sse_frames(raw))
    assert frames[0] == {"event": "heartbeat", "data": {}}
    assert frames[1]["event"] == "list.status"
    assert frames[1]["data"]["sessionId"] == "s1"
    assert frames[1]["data"]["sessionStatus"] == "running"
    assert frames[2]["event"] == "list.title"
    assert frames[2]["data"]["title"] == "Review plans"


def test_apply_list_frames_patches_store() -> None:
    store = na_store.AssistantStore()
    store.sessions = [
        na_store.SessionSummary(id="s1", title="Old", status="finished"),
        na_store.SessionSummary(id="s2", title="Other", status="finished"),
    ]
    na_sse.apply_list_frame(
        store,
        {
            "event": "list.status",
            "data": {
                "sessionId": "s1",
                "sessionStatus": "running",
                "updatedAt": "t",
            },
        },
    )
    na_sse.apply_list_frame(
        store,
        {"event": "list.title", "data": {"sessionId": "s1", "title": "New title"}},
    )
    # Unknown session id is inserted so a late seed can still show updates.
    na_sse.apply_list_frame(
        store,
        {
            "event": "list.status",
            "data": {
                "sessionId": "s3",
                "sessionStatus": "finished",
                "updatedAt": "t",
            },
        },
    )
    by_id = {s.id: s for s in store.sessions}
    assert by_id["s1"].status == "running"
    assert by_id["s1"].title == "New title"
    assert by_id["s3"].id == "s3"
    assert by_id["s2"].title == "Other"


def test_list_watch_url() -> None:
    assert na_sse.session_list_watch_path() == "/api/sessions/watch/list?kind=user"
