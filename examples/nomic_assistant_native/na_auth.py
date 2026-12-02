"""Login-sheet cookie harvest and Keychain-backed ``wos-session`` helpers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

import na_config


class SessionSecretStore(Protocol):
    def load(self) -> str | None: ...

    def save(self, value: str) -> None: ...

    def clear(self) -> None: ...


class WebViewCookieSource(Protocol):
    def current_url(self) -> str: ...

    def find_cookie(self, name: str, *, domain: str | None = None) -> dict | None: ...


def is_login_complete_url(url: str) -> bool:
    """True when navigation landed on the product host past login/auth callback."""
    try:
        parsed = urlparse(str(url))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host != na_config.BASE_HOST:
        return False
    path = parsed.path or "/"
    if path.startswith("/login") or path.startswith("/api/auth"):
        return False
    return True


def _parse_set_cookie_value(header: str, *, name: str) -> str | None:
    raw = str(header or "").strip()
    if not raw:
        return None
    # Only the first segment carries name=value; attributes follow with ';'.
    first = raw.split(";", 1)[0].strip()
    if "=" not in first:
        return None
    key, value = first.split("=", 1)
    if key.strip() != name:
        return None
    value = value.strip()
    return value or None


@dataclass
class AuthSession:
    store: SessionSecretStore
    cookie_name: str = na_config.SESSION_COOKIE_NAME
    cookie_domain: str = na_config.BASE_HOST

    def needs_login(self) -> bool:
        value = self.store.load()
        return not bool(value and str(value).strip())

    def cookie_header(self) -> str | None:
        value = self.store.load()
        if not value:
            return None
        return f"{self.cookie_name}={value}"

    def harvest_from_webview(self, webview: WebViewCookieSource) -> str | None:
        if not is_login_complete_url(webview.current_url()):
            return None
        cookie = webview.find_cookie(self.cookie_name, domain=self.cookie_domain)
        if cookie is None:
            return None
        value = str(cookie.get("value", "")).strip()
        if not value:
            return None
        self.store.save(value)
        return value

    def apply_set_cookie(self, set_cookie_header: str) -> bool:
        value = _parse_set_cookie_value(set_cookie_header, name=self.cookie_name)
        if value is None:
            return False
        self.store.save(value)
        return True

    def clear(self) -> None:
        self.store.clear()
