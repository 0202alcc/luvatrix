"""Chat-history seed parsing + Server Action id discovery (no network)."""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_seed


def test_parse_chat_history_array_from_flight() -> None:
    raw = (
        '1:{"success":true,"chatHistory":['
        '{"id":"11111111-1111-4111-8111-111111111111","title":"Review plans",'
        '"sessionStatus":"finished","projectId":null},'
        '{"id":"22222222-2222-4222-8222-222222222222","title":"CAD check",'
        '"sessionStatus":"running","projectId":null}'
        "]}"
    )
    sessions = na_seed.parse_sessions_from_payload(raw)
    assert [s.id for s in sessions] == [
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
    ]
    assert sessions[0].title == "Review plans"
    assert sessions[0].status == "finished"
    assert sessions[1].status == "running"


def test_parse_sessions_from_scattered_rsc_fields() -> None:
    # Flight often splits fields; fall back to UUID + nearby title/status.
    raw = (
        '0:["$","$L1",null,{"children":"$L2"}]\n'
        '2:{"id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa","sessionStatus":"waiting"}\n'
        '3:{"title":"Scattered chat","id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}\n'
        '4:{"id":"bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb","title":"Other","sessionStatus":"finished"}'
    )
    sessions = na_seed.parse_sessions_from_payload(raw)
    by_id = {s.id: s for s in sessions}
    assert by_id["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"].title == "Scattered chat"
    assert by_id["bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"].title == "Other"


def test_discover_server_action_ids_from_bundle() -> None:
    js = (
        'createServerReference("0123456789abcdef0123456789abcdef01234567",'
        "callServer,void 0,findSourceMapURL,\"getChatHistoryAction\"),"
        'createServerReference("abcdef0123456789abcdef0123456789abcdef01",'
        "callServer,void 0,findSourceMapURL,\"createAssistantSessionAction\")"
    )
    found = na_seed.discover_server_action_ids(js)
    assert found["getChatHistoryAction"] == "0123456789abcdef0123456789abcdef01234567"
    assert (
        found["createAssistantSessionAction"]
        == "abcdef0123456789abcdef0123456789abcdef01"
    )


def test_parse_server_action_result_chat_history() -> None:
    raw = (
        '0:{"a":"x"}\n'
        '1:{"success":true,"chatHistory":['
        '{"id":"cccccccc-cccc-4ccc-8ccc-cccccccccccc","title":"From action",'
        '"sessionStatus":"finished"}]}'
    )
    sessions = na_seed.parse_sessions_from_payload(raw)
    assert len(sessions) == 1
    assert sessions[0].title == "From action"


def test_parse_create_session_id() -> None:
    raw = '1:{"success":true,"assistantSessionId":"dddddddd-dddd-4ddd-8ddd-dddddddddddd"}'
    assert (
        na_seed.parse_created_session_id(raw)
        == "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    )
