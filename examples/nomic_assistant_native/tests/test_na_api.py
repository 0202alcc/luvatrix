"""Native assistant HTTP client stubs: Cookie injection, Set-Cookie, 401 refresh."""
from __future__ import annotations

import json
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_api
import na_auth
import na_config


class _MemoryStore:
    def __init__(self, value: str | None = None) -> None:
        self.value = value

    def load(self) -> str | None:
        return self.value

    def save(self, value: str) -> None:
        self.value = value

    def clear(self) -> None:
        self.value = None


class _FakeTransport:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.responses: list[na_api.HttpResponse] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> na_api.HttpResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "body": body,
            }
        )
        if not self.responses:
            return na_api.HttpResponse(status=500, headers={}, body=b"")
        return self.responses.pop(0)


def test_client_injects_cookie_header_and_captures_set_cookie() -> None:
    store = _MemoryStore("initial-session")
    auth = na_auth.AuthSession(store=store)
    transport = _FakeTransport()
    transport.responses.append(
        na_api.HttpResponse(
            status=200,
            headers={
                "Set-Cookie": "wos-session=rotated-session; Path=/; HttpOnly; Secure; SameSite=Lax",
                "Content-Type": "application/json",
            },
            body=b'{"name":"Alec"}',
        )
    )
    client = na_api.AssistantApiClient(auth=auth, transport=transport)
    profile = client.get_docs_session()
    assert profile["name"] == "Alec"
    assert transport.calls[0]["url"] == f"{na_config.BASE_URL}/api/docs-session"
    assert transport.calls[0]["headers"]["Cookie"] == "wos-session=initial-session"
    assert store.load() == "rotated-session"


def test_client_refreshes_on_watch_401_then_retries() -> None:
    store = _MemoryStore("stale")
    auth = na_auth.AuthSession(store=store)
    transport = _FakeTransport()
    transport.responses.extend(
        [
            na_api.HttpResponse(status=401, headers={}, body=b"unauthorized"),
            na_api.HttpResponse(
                status=200,
                headers={
                    "Set-Cookie": "wos-session=fresh; Path=/; HttpOnly; Secure",
                },
                body=b'{"email":"a@nomic.ai"}',
            ),
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "application/json"},
                body=b'{"ok":true}',
            ),
        ]
    )
    client = na_api.AssistantApiClient(auth=auth, transport=transport)
    payload = client.submit_prompt(session_id="sess-1", text="hello", client_request_id="req-1")
    assert payload == {"ok": True}
    assert [c["url"] for c in transport.calls] == [
        f"{na_config.BASE_URL}/api/assistant/sess-1/submit",
        f"{na_config.BASE_URL}/api/docs-session",
        f"{na_config.BASE_URL}/api/assistant/sess-1/submit",
    ]
    assert transport.calls[2]["headers"]["Cookie"] == "wos-session=fresh"
    assert store.load() == "fresh"


def test_client_marks_reauth_required_when_refresh_fails() -> None:
    store = _MemoryStore("stale")
    auth = na_auth.AuthSession(store=store)
    transport = _FakeTransport()
    transport.responses.extend(
        [
            na_api.HttpResponse(status=401, headers={}, body=b"unauthorized"),
            na_api.HttpResponse(status=401, headers={}, body=b"still bad"),
        ]
    )
    client = na_api.AssistantApiClient(auth=auth, transport=transport)
    try:
        client.submit_prompt(session_id="sess-1", text="hello", client_request_id="req-1")
        raise AssertionError("expected AuthRequiredError")
    except na_api.AuthRequiredError:
        pass
    assert auth.needs_login() is True


def test_list_watch_sse_injects_cookie_and_parses_frames() -> None:
    store = _MemoryStore("live-session")
    auth = na_auth.AuthSession(store=store)
    transport = _FakeTransport()
    transport.responses.append(
        na_api.HttpResponse(
            status=200,
            headers={"Content-Type": "text/event-stream"},
            body=(
                b"event: list.title\n"
                b"data: {\"sessionId\":\"s9\",\"title\":\"From SSE\"}\n\n"
            ),
        )
    )
    client = na_api.AssistantApiClient(auth=auth, transport=transport)
    frames = list(client.iter_session_list_frames())
    assert transport.calls[0]["url"].endswith("/api/sessions/watch/list?kind=user")
    assert transport.calls[0]["headers"]["Cookie"] == "wos-session=live-session"
    assert frames[0]["event"] == "list.title"
    assert frames[0]["data"]["title"] == "From SSE"


def test_seed_chat_history_via_server_action() -> None:
    store = _MemoryStore("live-session")
    auth = na_auth.AuthSession(store=store)
    transport = _FakeTransport()
    action_hash = "0123456789abcdef0123456789abcdef01234567"
    transport.responses.extend(
        [
            # GET /assistant HTML with script tag
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "text/html"},
                body=(
                    b"<html><script src=\"/assets/actions.js\"></script></html>"
                ),
            ),
            # JS bundle with createServerReference
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "application/javascript"},
                body=(
                    f'createServerReference("{action_hash}",callServer,void 0,'
                    f'findSourceMapURL,"getChatHistoryAction")'
                ).encode(),
            ),
            # Server Action POST result
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "text/x-component"},
                body=(
                    b'1:{"success":true,"chatHistory":['
                    b'{"id":"11111111-1111-4111-8111-111111111111",'
                    b'"title":"Seeded","sessionStatus":"finished"}]}'
                ),
            ),
        ]
    )
    client = na_api.AssistantApiClient(auth=auth, transport=transport)
    sessions = client.seed_chat_history()
    assert len(sessions) == 1
    assert sessions[0].title == "Seeded"
    assert transport.calls[2]["method"] == "POST"
    assert transport.calls[2]["headers"]["Next-Action"] == action_hash
    assert transport.calls[2]["headers"]["Cookie"] == "wos-session=live-session"
    assert transport.calls[2]["headers"]["Origin"] == na_config.BASE_URL


def test_seed_falls_back_to_assistant_rsc_when_action_missing() -> None:
    store = _MemoryStore("live-session")
    auth = na_auth.AuthSession(store=store)
    transport = _FakeTransport()
    transport.responses.extend(
        [
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "text/html"},
                body=b"<html><body>no actions</body></html>",
            ),
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "text/x-component"},
                body=(
                    b'1:{"chatHistory":[{"id":"22222222-2222-4222-8222-222222222222",'
                    b'"title":"RSC seed","sessionStatus":"running"}]}'
                ),
            ),
        ]
    )
    client = na_api.AssistantApiClient(auth=auth, transport=transport)
    sessions = client.seed_chat_history()
    assert sessions[0].title == "RSC seed"
    assert transport.calls[1]["headers"].get("RSC") == "1"


def test_create_interactive_session_via_server_action() -> None:
    store = _MemoryStore("live-session")
    auth = na_auth.AuthSession(store=store)
    transport = _FakeTransport()
    action_hash = "abcdef0123456789abcdef0123456789abcdef01"
    transport.responses.extend(
        [
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "text/html"},
                body=b'<script src="/bundle.js"></script>',
            ),
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "application/javascript"},
                body=(
                    f'createServerReference("{action_hash}",callServer,void 0,'
                    f'findSourceMapURL,"createAssistantSessionAction")'
                ).encode(),
            ),
            na_api.HttpResponse(
                status=200,
                headers={"Content-Type": "text/x-component"},
                body=(
                    b'1:{"success":true,"assistantSessionId":'
                    b'"33333333-3333-4333-8333-333333333333"}'
                ),
            ),
        ]
    )
    client = na_api.AssistantApiClient(auth=auth, transport=transport)
    session_id = client.create_interactive_session()
    assert session_id == "33333333-3333-4333-8333-333333333333"
    body = json.loads(transport.calls[2]["body"].decode())
    assert body[0]["fileIds"] == []
