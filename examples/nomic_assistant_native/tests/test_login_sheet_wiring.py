"""Login sheet → cookie harvest → Keychain → native session UI wiring."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_config
import na_store
from app_main import NomicAssistantNativeApp, create


class _MemoryStore:
    def __init__(self, value: str | None = None) -> None:
        self.value = value

    def load(self) -> str | None:
        return self.value

    def save(self, value: str) -> None:
        self.value = value

    def clear(self) -> None:
        self.value = None


class _FakeWebView:
    def __init__(self) -> None:
        self.loads: list[str] = []
        self.destroyed = False
        self.hidden = False
        self._url = ""
        self._cookies: list[dict[str, Any]] = []
        self.kwargs: dict[str, Any] = {}

    def load_url(self, url: str) -> None:
        self.loads.append(url)
        self._url = url

    def current_url(self) -> str:
        return self._url

    def get_cookies(self) -> list[dict[str, Any]]:
        return list(self._cookies)

    def find_cookie(self, name: str, *, domain: str | None = None) -> dict[str, Any] | None:
        domain_filter = None if domain is None else domain.lower().lstrip(".")
        for cookie in self._cookies:
            if cookie.get("name") != name:
                continue
            if domain_filter is not None and str(cookie.get("domain", "")).lower().lstrip(".") != domain_filter:
                continue
            return cookie
        return None

    def hide(self) -> None:
        self.hidden = True

    def destroy(self) -> None:
        self.destroyed = True


class _FakeBridge:
    available = True

    def __init__(self) -> None:
        self.created: list[_FakeWebView] = []
        self.drained = 0

    def create_web_view(self, x, y, width, height, url=None, **kwargs):
        view = _FakeWebView()
        view.kwargs = {
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "url": url,
            **kwargs,
        }
        if url:
            view.load_url(str(url))
        self.created.append(view)
        return view

    def drain_events(self) -> list:
        self.drained += 1
        return []


class _FakeCtx:
    logical_width_px = 393.0
    logical_height_px = 852.0
    display_width_px = 393.0
    display_height_px = 852.0
    supports_scene_graph = True


def test_create_factory_returns_native_app() -> None:
    app = create()
    assert isinstance(app, NomicAssistantNativeApp)
    assert app.fill_window_webview is False


def test_setup_presents_login_sheet_when_no_session(monkeypatch) -> None:
    bridge = _FakeBridge()
    monkeypatch.setattr("app_main._get_native_controls", lambda: bridge)
    store = _MemoryStore()
    app = NomicAssistantNativeApp(session_store=store)
    app.ctx = _FakeCtx()
    app.setup()

    assert len(bridge.created) == 1
    view = bridge.created[0]
    assert view.kwargs["fill_window"] is False
    assert view.kwargs["url"] == na_config.LOGIN_URL
    assert view.kwargs["width"] < 393.0  # inset sheet, not full-bleed
    assert view.kwargs["height"] < 852.0
    assert app.store.needs_login is True
    assert app._login_webview is view


def test_preview_signed_in_skips_login_sheet_and_seeds_sessions(monkeypatch) -> None:
    bridge = _FakeBridge()
    monkeypatch.setattr("app_main._get_native_controls", lambda: bridge)
    monkeypatch.setenv("LUVATRIX_NA_PREVIEW_SIGNED_IN", "1")
    store = _MemoryStore()
    app = NomicAssistantNativeApp(session_store=store)
    app.ctx = _FakeCtx()
    app.setup()

    assert bridge.created == []
    assert app._login_webview is None
    assert app.auth.needs_login() is False
    assert app.store.needs_login is False
    assert store.load() == "preview-local-session"
    assert len(app.store.sessions) >= 2
    assert app.store.status_message == "Signed in (preview)"


def test_url_change_harvests_cookie_dismisses_sheet_and_shows_session_ui(monkeypatch) -> None:
    bridge = _FakeBridge()
    monkeypatch.setattr("app_main._get_native_controls", lambda: bridge)
    store = _MemoryStore()
    app = NomicAssistantNativeApp(session_store=store)
    app.ctx = _FakeCtx()
    app.setup()
    view = bridge.created[0]
    view._cookies = [
        {
            "name": "wos-session",
            "value": "sealed-from-sheet",
            "domain": "alec.drive-research.nomic.ai",
            "path": "/",
        }
    ]

    # Simulate WorkOS landing on /assistant after login.
    on_url = view.kwargs.get("on_url_change")
    assert callable(on_url)
    on_url(f"{na_config.BASE_URL}/assistant")

    assert store.load() == "sealed-from-sheet"
    assert app.auth.needs_login() is False
    assert app.store.needs_login is False
    assert view.destroyed is True
    assert app._login_webview is None
    assert "Sign in" not in (app.store.status_message or "")


def test_setup_skips_sheet_when_keychain_has_session(monkeypatch) -> None:
    bridge = _FakeBridge()
    monkeypatch.setattr("app_main._get_native_controls", lambda: bridge)
    store = _MemoryStore("already-there")
    app = NomicAssistantNativeApp(session_store=store)
    app.ctx = _FakeCtx()
    app.setup()

    assert bridge.created == []
    assert app.store.needs_login is False
    assert app._login_webview is None


def test_submit_composer_posts_active_session(monkeypatch) -> None:
    store = _MemoryStore("tok")
    app = NomicAssistantNativeApp(session_store=store)

    class _Api:
        def __init__(self) -> None:
            self.calls = []

        def submit_prompt(self, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True, **kwargs}

    api = _Api()
    app.api = api  # type: ignore[assignment]
    app.store.active_session_id = "sess-1"
    app.store.composer_text = "Hello Nomic"
    app.store.needs_login = False
    # Force auth store non-empty
    assert app.auth.needs_login() is False
    result = app.submit_composer()
    assert result is not None
    assert api.calls[0]["session_id"] == "sess-1"
    assert api.calls[0]["text"] == "Hello Nomic"
    assert app.store.composer_text == ""
    assert app.store.messages[-1].text == "Hello Nomic"


def test_ingest_session_list_sse_updates_sidebar() -> None:
    app = NomicAssistantNativeApp(session_store=_MemoryStore("tok"))
    changed = app.ingest_session_list_sse(
        "event: list.title\n"
        'data: {"sessionId":"sx","title":"Watched"}\n\n'
    )
    assert changed == 1
    assert app.store.sessions[0].id == "sx"
    assert app.store.sessions[0].title == "Watched"


def test_bootstrap_applies_seeded_sessions(monkeypatch) -> None:
    store = _MemoryStore("tok")
    app = NomicAssistantNativeApp(session_store=store)

    class _Api:
        def get_docs_session(self):
            return {"name": "Alec"}

        def seed_chat_history(self):
            return [
                na_store.SessionSummary(
                    id="11111111-1111-4111-8111-111111111111",
                    title="Review plans",
                    status="finished",
                )
            ]

        def create_interactive_session(self):
            raise AssertionError("should not create when seed returns rows")

    app.api = _Api()  # type: ignore[assignment]
    app._bootstrap_session_state()
    assert app.store.sessions[0].title == "Review plans"
    assert app.store.active_session_id == "11111111-1111-4111-8111-111111111111"
    assert "Alec" in (app.store.status_message or "")


def test_composer_tap_submits_smoke_prompt(monkeypatch) -> None:
    store = _MemoryStore("tok")
    app = NomicAssistantNativeApp(session_store=store)
    app.ctx = _FakeCtx()
    app.store.needs_login = False
    app.store.active_session_id = "11111111-1111-4111-8111-111111111111"
    app.store.sessions = [
        na_store.SessionSummary(
            id="11111111-1111-4111-8111-111111111111",
            title="Active",
            status="finished",
        )
    ]

    class _Api:
        def __init__(self) -> None:
            self.calls = []

        def submit_prompt(self, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True}

    api = _Api()
    app.api = api  # type: ignore[assignment]
    # Tap composer region (full-width bar at bottom on phone).
    app._handle_pointer_tap(196.0, 800.0)
    assert api.calls
    assert "native iOS" in api.calls[0]["text"]
