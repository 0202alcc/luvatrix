"""Auth sheet cookie harvest → Keychain helpers (injectable fakes, no network)."""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import na_auth
import na_config


class _FakeWebView:
    def __init__(self, cookies: list[dict] | None = None, url: str = "") -> None:
        self._cookies = list(cookies or [])
        self._url = url
        self.destroyed = False
        self.loads: list[str] = []

    def load_url(self, url: str) -> None:
        self.loads.append(url)
        self._url = url

    def current_url(self) -> str:
        return self._url

    def get_cookies(self) -> list[dict]:
        return list(self._cookies)

    def find_cookie(self, name: str, *, domain: str | None = None) -> dict | None:
        domain_filter = None if domain is None else domain.lower().lstrip(".")
        for cookie in self._cookies:
            if cookie.get("name") != name:
                continue
            if domain_filter is not None and str(cookie.get("domain", "")).lower().lstrip(".") != domain_filter:
                continue
            return cookie
        return None

    def destroy(self) -> None:
        self.destroyed = True


class _MemoryStore:
    def __init__(self) -> None:
        self.value: str | None = None

    def load(self) -> str | None:
        return self.value

    def save(self, value: str) -> None:
        self.value = value

    def clear(self) -> None:
        self.value = None


def test_harvest_wos_session_from_login_landing() -> None:
    store = _MemoryStore()
    webview = _FakeWebView(
        url=f"{na_config.BASE_URL}/assistant",
        cookies=[
            {
                "name": "wos-session",
                "value": "sealed-abc",
                "domain": "alec.drive-research.nomic.ai",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "sameSite": "Lax",
            }
        ],
    )
    session = na_auth.AuthSession(store=store)
    assert session.needs_login() is True
    harvested = session.harvest_from_webview(webview)
    assert harvested == "sealed-abc"
    assert store.load() == "sealed-abc"
    assert session.needs_login() is False
    assert session.cookie_header() == "wos-session=sealed-abc"


def test_harvest_ignores_login_path_and_missing_cookie() -> None:
    store = _MemoryStore()
    session = na_auth.AuthSession(store=store)
    webview = _FakeWebView(
        url=f"{na_config.BASE_URL}/login",
        cookies=[{"name": "wos-session", "value": "too-early", "domain": "alec.drive-research.nomic.ai"}],
    )
    assert session.harvest_from_webview(webview) is None
    assert store.load() is None

    webview._url = f"{na_config.BASE_URL}/assistant"
    webview._cookies = []
    assert session.harvest_from_webview(webview) is None


def test_is_login_complete_url() -> None:
    assert na_auth.is_login_complete_url(f"{na_config.BASE_URL}/assistant") is True
    assert na_auth.is_login_complete_url(f"{na_config.BASE_URL}/assistant/abc") is True
    assert na_auth.is_login_complete_url(f"{na_config.BASE_URL}/login") is False
    assert na_auth.is_login_complete_url(f"{na_config.BASE_URL}/api/auth/callback/workos") is False
    assert na_auth.is_login_complete_url("https://evil.example/assistant") is False


def test_apply_set_cookie_rotates_store() -> None:
    store = _MemoryStore()
    store.save("old")
    session = na_auth.AuthSession(store=store)
    rotated = session.apply_set_cookie(
        'wos-session=new-sealed; Path=/; HttpOnly; Secure; SameSite=Lax'
    )
    assert rotated is True
    assert store.load() == "new-sealed"
    assert session.cookie_header() == "wos-session=new-sealed"
