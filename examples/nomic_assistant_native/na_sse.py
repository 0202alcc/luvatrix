"""Session-list SSE helpers (``/api/sessions/watch/list?kind=user``).

The wire only streams status/title patches + heartbeats. Clients seed the
initial list separately (Server Action / bridge). This module is the native
patch applicator + parser so Simulator can stay live once seed exists.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Iterator

import na_store

LIST_WATCH_PATH = "/api/sessions/watch/list"


def session_list_watch_path(*, kind: str = "user") -> str:
    return f"{LIST_WATCH_PATH}?kind={kind}"


def parse_sse_frames(raw: str) -> Iterator[dict[str, Any]]:
    """Yield ``{event, data}`` dicts from an SSE text buffer."""
    event_name = "message"
    data_lines: list[str] = []
    for line in str(raw or "").splitlines():
        if line == "":
            if data_lines:
                payload_text = "\n".join(data_lines)
                try:
                    payload = json.loads(payload_text) if payload_text else {}
                except json.JSONDecodeError:
                    payload = {"raw": payload_text}
                yield {"event": event_name, "data": payload}
            event_name = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip() or "message"
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
            continue
    if data_lines:
        payload_text = "\n".join(data_lines)
        try:
            payload = json.loads(payload_text) if payload_text else {}
        except json.JSONDecodeError:
            payload = {"raw": payload_text}
        yield {"event": event_name, "data": payload}


def _upsert_session(
    store: na_store.AssistantStore,
    session_id: str,
    *,
    title: str | None = None,
    status: str | None = None,
) -> na_store.SessionSummary:
    for session in store.sessions:
        if session.id == session_id:
            if title is not None:
                session.title = title
            if status is not None:
                session.status = status
            return session
    created = na_store.SessionSummary(
        id=session_id,
        title=title or "New session",
        status=status or "finished",
    )
    store.sessions.append(created)
    if store.active_session_id is None:
        store.active_session_id = session_id
    return created


def apply_list_frame(store: na_store.AssistantStore, frame: dict[str, Any]) -> bool:
    """Apply one list-watch frame to ``store``. Returns True when state changed."""
    event = str(frame.get("event") or "")
    data = frame.get("data")
    if not isinstance(data, dict):
        return False
    if event in {"heartbeat", "message"} and not data:
        return False
    if event == "list.status":
        session_id = str(data.get("sessionId") or "").strip()
        status = str(data.get("sessionStatus") or "").strip()
        if not session_id or not status:
            return False
        _upsert_session(store, session_id, status=status)
        return True
    if event == "list.title":
        session_id = str(data.get("sessionId") or "").strip()
        title = str(data.get("title") or "")
        if not session_id:
            return False
        _upsert_session(store, session_id, title=title or "New session")
        return True
    return False


def apply_list_frames(
    store: na_store.AssistantStore,
    frames: Iterable[dict[str, Any]],
) -> int:
    changed = 0
    for frame in frames:
        if apply_list_frame(store, frame):
            changed += 1
    return changed
