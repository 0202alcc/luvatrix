"""Native assistant HTTP client stubs: Cookie injection, Set-Cookie, 401 refresh."""
from __future__ import annotations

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
