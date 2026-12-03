"""Parse chat-history seeds from RSC / Server Action flight payloads.

Interactive session list is Server-Action-only on drive-next. Option A for the
native app is to (1) discover ``Next-Action`` hashes from page JS, (2) POST the
action with Cookie, and (3) parse the returned flight — falling back to scraping
``GET /assistant`` RSC text when the action map is unavailable.
"""
from __future__ import annotations

import json
import re
from typing import Any

import na_store

UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)

# Next.js 15 createServerReference("hash", ..., "ActionName")
_SERVER_REF_RE = re.compile(
    r'createServerReference\(\s*"([0-9a-f]{32,})"\s*,[^)]*?,\s*"([A-Za-z0-9_]+)"\s*\)',
    re.IGNORECASE | re.DOTALL,
)
# Fallback: "ActionName" ... "hash" within a short window
_NAME_THEN_HASH_RE = re.compile(
    r'"(getChatHistoryAction|createAssistantSessionAction|searchSessionsAction)"'
    r'.{0,120}?"([0-9a-f]{32,})"',
    re.IGNORECASE | re.DOTALL,
)
_HASH_THEN_NAME_RE = re.compile(
    r'"([0-9a-f]{32,})".{0,120}?'
    r'"(getChatHistoryAction|createAssistantSessionAction|searchSessionsAction)"',
    re.IGNORECASE | re.DOTALL,
)

_CHAT_HISTORY_KEY_RE = re.compile(r'"chatHistory"\s*:\s*\[')
_CREATED_ID_RE = re.compile(
    r'"assistantSessionId"\s*:\s*"(' + UUID_RE.pattern + r')"',
    re.IGNORECASE,
)
_SCRIPT_SRC_RE = re.compile(
    r'<script[^>]+src=["\']([^"\']+)["\']',
    re.IGNORECASE,
)


def discover_server_action_ids(js_or_html: str) -> dict[str, str]:
    """Map stable action names → Next-Action hashes found in bundled JS/HTML."""
    text = str(js_or_html or "")
    found: dict[str, str] = {}
    for match in _SERVER_REF_RE.finditer(text):
        action_hash, name = match.group(1), match.group(2)
        found[name] = action_hash
    for match in _NAME_THEN_HASH_RE.finditer(text):
        name, action_hash = match.group(1), match.group(2)
        found.setdefault(name, action_hash)
    for match in _HASH_THEN_NAME_RE.finditer(text):
        action_hash, name = match.group(1), match.group(2)
        found.setdefault(name, action_hash)
    return found


def extract_script_urls(html: str, *, base_url: str = "") -> list[str]:
    """Absolute script URLs referenced by an HTML document."""
    out: list[str] = []
    base = str(base_url or "").rstrip("/")
    for match in _SCRIPT_SRC_RE.finditer(str(html or "")):
        src = match.group(1).strip()
        if not src:
            continue
        if src.startswith("http://") or src.startswith("https://"):
            out.append(src)
        elif src.startswith("//"):
            out.append("https:" + src)
        elif src.startswith("/"):
            out.append(f"{base}{src}" if base else src)
        elif base:
            out.append(f"{base}/{src}")
        else:
            out.append(src)
    return out


def _session_from_obj(obj: dict[str, Any]) -> na_store.SessionSummary | None:
    session_id = str(obj.get("id") or obj.get("sessionId") or "").strip()
    if not session_id or not UUID_RE.fullmatch(session_id):
        return None
    title = str(obj.get("title") or "").strip() or "New session"
    status = str(
        obj.get("sessionStatus") or obj.get("status") or "finished"
    ).strip() or "finished"
    return na_store.SessionSummary(id=session_id, title=title, status=status)


def _try_decode_json_array(text: str, start_bracket: int) -> list[Any] | None:
    decoder = json.JSONDecoder()
    try:
        value, _ = decoder.raw_decode(text[start_bracket:])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, list) else None


def _sessions_from_chat_history_arrays(text: str) -> list[na_store.SessionSummary]:
    sessions: list[na_store.SessionSummary] = []
    seen: set[str] = set()
    for match in _CHAT_HISTORY_KEY_RE.finditer(text):
        bracket = match.end() - 1  # points at '['
        items = _try_decode_json_array(text, bracket)
        if not items:
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            summary = _session_from_obj(item)
            if summary is None or summary.id in seen:
                continue
            seen.add(summary.id)
            sessions.append(summary)
    return sessions


def _merge_scattered_fields(text: str) -> list[na_store.SessionSummary]:
    """Collect id/title/status mentions near each UUID when arrays aren't intact."""
    titles: dict[str, str] = {}
    statuses: dict[str, str] = {}
    # "id":"uuid" ... "title":"..."
    for match in re.finditer(
        r'"id"\s*:\s*"(' + UUID_RE.pattern + r')"(.{0,240}?)(?="id"\s*:|$)',
        text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        sid = match.group(1)
        window = match.group(0)
        title_m = re.search(r'"title"\s*:\s*"((?:\\.|[^"\\])*)"', window)
        if title_m:
            titles[sid] = bytes(title_m.group(1), "utf-8").decode("unicode_escape")
        status_m = re.search(
            r'"(?:sessionStatus|status)"\s*:\s*"((?:\\.|[^"\\])*)"',
            window,
        )
        if status_m:
            statuses[sid] = status_m.group(1)
    # Also catch title-before-id objects.
    for match in re.finditer(
        r'"title"\s*:\s*"((?:\\.|[^"\\])*)".{0,160}?"id"\s*:\s*"('
        + UUID_RE.pattern
        + r')"',
        text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        title = bytes(match.group(1), "utf-8").decode("unicode_escape")
        sid = match.group(2)
        titles.setdefault(sid, title)

    sessions: list[na_store.SessionSummary] = []
    for sid in list(dict.fromkeys([*titles.keys(), *statuses.keys()])):
        sessions.append(
            na_store.SessionSummary(
                id=sid,
                title=titles.get(sid) or "New session",
                status=statuses.get(sid) or "finished",
            )
        )
    return sessions


def parse_sessions_from_payload(raw: str) -> list[na_store.SessionSummary]:
    """Extract ``SessionSummary`` rows from RSC / Server Action flight text."""
    text = str(raw or "")
    if not text.strip():
        return []
    sessions = _sessions_from_chat_history_arrays(text)
    if sessions:
        return sessions
    return _merge_scattered_fields(text)


def parse_created_session_id(raw: str) -> str | None:
    match = _CREATED_ID_RE.search(str(raw or ""))
    if match:
        return match.group(1)
    # Fall back: success payload with only an id field near assistantSession.
    for match in UUID_RE.finditer(str(raw or "")):
        window_start = max(0, match.start() - 80)
        window = raw[window_start : match.end() + 40]
        if "assistantSessionId" in window or "assistantSession" in window:
            return match.group(0)
    return None


def apply_seed_to_store(
    store: na_store.AssistantStore,
    sessions: list[na_store.SessionSummary],
) -> int:
    """Replace bootstrap stubs with real sessions. Returns count applied."""
    real = [s for s in sessions if UUID_RE.fullmatch(s.id)]
    if not real:
        return 0
    store.sessions = list(real)
    if store.active_session_id not in {s.id for s in real}:
        store.active_session_id = real[0].id
    return len(real)
