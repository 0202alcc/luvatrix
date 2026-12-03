"""Cookie harvest / inject contract for iOS NativeWebView (Option A auth).

Python ``get_cookies`` / ``set_cookie`` must round-trip through the Swift
``LuvatrixWebViewBridge`` JSON methods so a login-sheet WKWebView can export
``wos-session`` into Keychain-backed session stores.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from luvatrix_core.core.native_controls import unregister_native_control_bridge


ROOT = Path(__file__).resolve().parents[1]
IOS_DIR = ROOT / "ios"
TEMPLATE_IOS_DIR = ROOT / "luvatrix_core" / "templates" / "native" / "ios"


class _FakeSwiftWebViewBridge:
    """In-memory double for cookie-capable ``LuvatrixWebViewBridge.shared``."""

    def __init__(self) -> None:
        self._next_id = 1
        self.created: dict[str, dict] = {}
        self.calls: list[tuple[str, tuple]] = []
        self.state: dict[str, dict] = {}
        self.cookies: dict[str, list[dict]] = {}
        self.events: list[dict] = []

    def createWebView_(self, config_json: str) -> str:
        payload = json.loads(config_json)
        view_id = f"wv-{self._next_id}"
        self._next_id += 1
        self.created[view_id] = payload
        self.state[view_id] = {
            "url": payload.get("url", ""),
            "title": "",
            "can_go_back": False,
            "can_go_forward": False,
            "visible": True,
            "frame": (
                payload.get("x", 0.0),
                payload.get("y", 0.0),
                payload.get("width", 0.0),
                payload.get("height", 0.0),
            ),
        }
        self.cookies[view_id] = []
        self.calls.append(("createWebView_", (payload,)))
        return view_id

    def navigate_url_(self, view_id: str, url: str) -> None:
        self.calls.append(("navigate_url_", (view_id, url)))
        if view_id in self.state:
            self.state[view_id]["url"] = url

    def reload_(self, view_id: str) -> None:
        self.calls.append(("reload_", (view_id,)))

    def goBack_(self, view_id: str) -> None:
        self.calls.append(("goBack_", (view_id,)))

    def goForward_(self, view_id: str) -> None:
        self.calls.append(("goForward_", (view_id,)))

    def canGoBack_(self, view_id: str) -> bool:
        return bool(self.state.get(view_id, {}).get("can_go_back", False))

    def canGoForward_(self, view_id: str) -> bool:
        return bool(self.state.get(view_id, {}).get("can_go_forward", False))

    def currentURL_(self, view_id: str) -> str:
        return str(self.state.get(view_id, {}).get("url", ""))

    def currentTitle_(self, view_id: str) -> str:
        return str(self.state.get(view_id, {}).get("title", ""))

    def setFrame_x_y_width_height_(
        self, view_id: str, x: float, y: float, width: float, height: float
    ) -> None:
        self.calls.append(("setFrame", (view_id, x, y, width, height)))
        if view_id in self.state:
            self.state[view_id]["frame"] = (x, y, width, height)

    def setVisible_visible_(self, view_id: str, visible: bool) -> None:
        self.calls.append(("setVisible", (view_id, bool(visible))))
        if view_id in self.state:
            self.state[view_id]["visible"] = bool(visible)

    def destroy_(self, view_id: str) -> None:
        self.calls.append(("destroy_", (view_id,)))
        self.state.pop(view_id, None)
        self.cookies.pop(view_id, None)

    def destroyAll(self) -> None:
        self.calls.append(("destroyAll", ()))
        self.state.clear()
        self.cookies.clear()

    def drainEventsJson(self) -> str:
        out = list(self.events)
        self.events.clear()
        return json.dumps(out)

    def getCookiesJson_(self, view_id: str) -> str:
        self.calls.append(("getCookiesJson_", (view_id,)))
        return json.dumps(list(self.cookies.get(view_id, [])))

    def setCookieJson_json_(self, view_id: str, cookie_json: str) -> bool:
        self.calls.append(("setCookieJson_json_", (view_id, cookie_json)))
        try:
            cookie = json.loads(cookie_json)
        except json.JSONDecodeError:
            return False
        if not isinstance(cookie, dict) or not str(cookie.get("name", "")).strip():
            return False
        jar = self.cookies.setdefault(view_id, [])
        name = str(cookie["name"])
        domain = str(cookie.get("domain", ""))
        path = str(cookie.get("path", "/"))
        jar[:] = [
            c
            for c in jar
            if not (
                str(c.get("name")) == name
                and str(c.get("domain", "")) == domain
                and str(c.get("path", "/")) == path
            )
        ]
        jar.append(
            {
                "name": name,
                "value": str(cookie.get("value", "")),
                "domain": domain,
                "path": path,
                "secure": bool(cookie.get("secure", False)),
                "httpOnly": bool(cookie.get("httpOnly", False)),
                "sameSite": str(cookie.get("sameSite", "")),
                "expiresDate": cookie.get("expiresDate"),
            }
        )
        return True


@pytest.fixture(autouse=True)
def _clear_active_bridge() -> None:
    unregister_native_control_bridge()
    yield
    unregister_native_control_bridge()


class TestIOSWebViewCookieAPI:
    def test_get_cookies_and_set_cookie_round_trip_via_fake_bridge(self) -> None:
        from luvatrix_core.platform.ios.native_controls import UIKitNativeControlBridge

        fake = _FakeSwiftWebViewBridge()
        bridge = UIKitNativeControlBridge(native_bridge=fake)
        view = bridge.create_web_view(
            x=24.0,
            y=80.0,
            width=345.0,
            height=640.0,
            url="https://alec.drive-research.nomic.ai/login",
            fill_window=False,
        )

        assert hasattr(view, "get_cookies")
        assert hasattr(view, "set_cookie")
        assert view.get_cookies() == []

        ok = view.set_cookie(
            {
                "name": "wos-session",
                "value": "sealed-token-abc",
                "domain": "alec.drive-research.nomic.ai",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "sameSite": "Lax",
                "expiresDate": 1893456000.0,
            }
        )
        assert ok is True

        cookies = view.get_cookies()
        assert len(cookies) == 1
        assert cookies[0]["name"] == "wos-session"
        assert cookies[0]["value"] == "sealed-token-abc"
        assert cookies[0]["domain"] == "alec.drive-research.nomic.ai"
        assert cookies[0]["secure"] is True
        assert cookies[0]["httpOnly"] is True
        assert cookies[0]["sameSite"] == "Lax"

        cookie_calls = [c for c in fake.calls if c[0].startswith("setCookie") or c[0].startswith("getCookies")]
        assert any(c[0] == "setCookieJson_json_" for c in cookie_calls)
        assert any(c[0] == "getCookiesJson_" for c in cookie_calls)

    def test_find_cookie_filters_by_name_and_domain(self) -> None:
        from luvatrix_core.platform.ios.native_controls import UIKitNativeControlBridge

        fake = _FakeSwiftWebViewBridge()
        bridge = UIKitNativeControlBridge(native_bridge=fake)
        view = bridge.create_web_view(x=0, y=0, width=100, height=100)
        view.set_cookie(
            {
                "name": "wos-session",
                "value": "keep-me",
                "domain": "alec.drive-research.nomic.ai",
                "path": "/",
            }
        )
        view.set_cookie(
            {
                "name": "other",
                "value": "nope",
                "domain": "alec.drive-research.nomic.ai",
                "path": "/",
            }
        )
        view.set_cookie(
            {
                "name": "wos-session",
                "value": "wrong-host",
                "domain": "evil.example",
                "path": "/",
            }
        )

        found = view.find_cookie(
            "wos-session",
            domain="alec.drive-research.nomic.ai",
        )
        assert found is not None
        assert found["value"] == "keep-me"
        assert view.find_cookie("missing") is None

    def test_destroyed_webview_cookie_ops_are_safe(self) -> None:
        from luvatrix_core.platform.ios.native_controls import UIKitNativeControlBridge

        fake = _FakeSwiftWebViewBridge()
        bridge = UIKitNativeControlBridge(native_bridge=fake)
        view = bridge.create_web_view(x=0, y=0, width=100, height=100)
        view.destroy()
        assert view.get_cookies() == []
        assert view.set_cookie({"name": "wos-session", "value": "x"}) is False
        assert view.find_cookie("wos-session") is None

    def test_set_cookie_rejects_empty_name(self) -> None:
        from luvatrix_core.platform.ios.native_controls import UIKitNativeControlBridge

        fake = _FakeSwiftWebViewBridge()
        bridge = UIKitNativeControlBridge(native_bridge=fake)
        view = bridge.create_web_view(x=0, y=0, width=100, height=100)
        assert view.set_cookie({"name": "  ", "value": "x"}) is False
        assert view.get_cookies() == []


class TestIOSWebViewCookieSwiftContract:
    def test_swift_bridge_declares_cookie_objc_selectors(self) -> None:
        repo_swift = (IOS_DIR / "Luvatrix" / "LuvatrixWebViewBridge.swift").read_text(
            encoding="utf-8"
        )
        tmpl_swift = (
            TEMPLATE_IOS_DIR / "Luvatrix" / "LuvatrixWebViewBridge.swift"
        ).read_text(encoding="utf-8")
        assert repo_swift == tmpl_swift

        for token in (
            "httpCookieStore",
            "getAllCookies",
            "@objc(getCookiesJson:)",
            "@objc(setCookieJson:json:)",
            "HTTPCookie",
            "HTTPCookiePropertyKey",
            ".sameSiteLax",
            ".sameSiteStrict",
            "MainActor.assumeIsolated",
        ):
            assert token in repo_swift, f"expected {token!r} in LuvatrixWebViewBridge.swift"
        assert "case .lax:" not in repo_swift
        assert "private func refreshCookieCache" in repo_swift


class TestSecureStringStoreForSessionCookie:
    def test_secure_string_store_round_trip_and_clear(self) -> None:
        from luvatrix.auth import SecureStringStore

        memory: dict[str, str] = {}

        store = SecureStringStore(
            read_secret=memory.get,
            write_secret=memory.__setitem__,
            delete_secret=lambda key: memory.pop(key, None) is not None,
            key="wos-session",
        )
        assert store.load() is None
        store.save("sealed-cookie-value")
        assert store.load() == "sealed-cookie-value"
        assert memory["wos-session"] == "sealed-cookie-value"
        store.clear()
        assert store.load() is None
        assert "wos-session" not in memory

    def test_secure_string_store_from_secrets_and_public_export(self) -> None:
        import luvatrix.auth as auth_api
        from luvatrix.auth import SecureStringStore

        assert "SecureStringStore" in auth_api.__all__

        class _Secrets:
            def __init__(self) -> None:
                self.data: dict[str, str] = {}

            def get(self, key: str) -> str | None:
                return self.data.get(key)

            def set(self, key: str, value: str) -> None:
                self.data[key] = value

            def delete(self, key: str) -> bool:
                return self.data.pop(key, None) is not None

        secrets = _Secrets()
        store = SecureStringStore.from_secrets(secrets, key="wos-session")
        store.save("abc")
        assert secrets.get("wos-session") == "abc"

    def test_secure_string_store_from_keychain_ios_inmemory(self) -> None:
        from luvatrix.auth import SecureStringStore
        from luvatrix_core.platform.ios.storage_secrets_bridge import (
            InMemoryIOSKeychainBackend,
        )
        from luvatrix_core.platform.mobile_storage_contract import SECRETS_CAPABILITY

        backend = InMemoryIOSKeychainBackend()
        store = SecureStringStore.from_keychain(
            app_id="ai.nomic.drive.assistant.native",
            key="wos-session",
            platform="ios",
            backend=backend,
            granted_capabilities={SECRETS_CAPABILITY},
        )
        store.save("native-session")
        assert store.load() == "native-session"
        store.clear()
        assert store.load() is None

    def test_from_keychain_ios_round_trip_across_new_store_instance(
        self, tmp_path, monkeypatch
    ) -> None:
        """Relaunch simulation: save with one store, load with a fresh store.

        Production bug: ``from_keychain(platform="ios")`` used ``mkdtemp`` and/or
        failed to resolve Rubicon ObjC selectors, so ``wos-session`` never survived
        process restart.
        """
        import tempfile
        from pathlib import Path

        from luvatrix.auth import SecureStringStore
        from luvatrix_core.platform.ios.storage_secrets_bridge import (
            InMemoryIOSKeychainBackend,
            NativeIOSKeychainBackend,
            ios_storage_base_dir,
        )
        from luvatrix_core.platform.mobile_storage_contract import SECRETS_CAPABILITY

        monkeypatch.setenv("LUVATRIX_IOS_APP_SUPPORT_DIR", str(tmp_path / "AppSupport"))
        caps = {SECRETS_CAPABILITY}
        app_id = "ai.nomic.drive.assistant.native"

        # Shared Keychain backend = same Keychain Services across "process" restarts.
        backend = InMemoryIOSKeychainBackend()
        before_tmp = set(Path(tempfile.gettempdir()).glob("luvatrix-ios-secrets-*"))

        writer = SecureStringStore.from_keychain(
            app_id=app_id,
            key="wos-session",
            platform="ios",
            backend=backend,
            granted_capabilities=caps,
        )
        writer.save("sealed-wos-across-relaunch")

        reader = SecureStringStore.from_keychain(
            app_id=app_id,
            key="wos-session",
            platform="ios",
            backend=backend,
            granted_capabilities=caps,
        )
        assert reader.load() == "sealed-wos-across-relaunch"

        after_tmp = set(Path(tempfile.gettempdir()).glob("luvatrix-ios-secrets-*"))
        assert after_tmp == before_tmp, (
            "from_keychain(platform='ios') must not create orphan "
            f"luvatrix-ios-secrets-* dirs; new={after_tmp - before_tmp}"
        )
        # Default base_dir must be the stable App Support root, not a temp folder.
        expected_root = ios_storage_base_dir(
            env={"LUVATRIX_IOS_APP_SUPPORT_DIR": str(tmp_path / "AppSupport")}
        )
        assert expected_root == tmp_path / "AppSupport" / "Luvatrix" / "apps"

        # Rubicon-style ObjC selectors (keychainSet:account:value:) must round-trip
        # across a new SecureStringStore / NativeIOSKeychainBackend instance.
        class _RubiconStyleBridge:
            def __init__(self) -> None:
                self.store: dict[tuple[str, str], str] = {}

            def keychainSet_account_value_(
                self, service: str, account: str, value: str
            ) -> bool:
                self.store[(service, account)] = value
                return True

            def keychainGet_account_(self, service: str, account: str) -> str | None:
                return self.store.get((service, account))

            def keychainDelete_account_(self, service: str, account: str) -> bool:
                return self.store.pop((service, account), None) is not None

            def keychainListKeys_(self, service: str) -> list[str]:
                return sorted(a for svc, a in self.store if svc == service)

        native = _RubiconStyleBridge()
        rubicon_backend = NativeIOSKeychainBackend(native)
        rubicon_writer = SecureStringStore.from_keychain(
            app_id=app_id,
            key="wos-session",
            platform="ios",
            backend=rubicon_backend,
            granted_capabilities=caps,
        )
        rubicon_writer.save("rubicon-persisted-session")

        rubicon_reader = SecureStringStore.from_keychain(
            app_id=app_id,
            key="wos-session",
            platform="ios",
            backend=NativeIOSKeychainBackend(native),
            granted_capabilities=caps,
        )
        assert rubicon_reader.load() == "rubicon-persisted-session"

    def test_from_keychain_ios_cleans_mkdtemp_on_construction_failure(
        self, tmp_path, monkeypatch
    ) -> None:
        """If construction fails after creating a temp root, remove the empty dir."""
        import tempfile
        from pathlib import Path

        import pytest

        from luvatrix.auth import SecureStringStore

        monkeypatch.setenv("LUVATRIX_IOS_APP_SUPPORT_DIR", str(tmp_path / "AppSupport"))
        before = set(Path(tempfile.gettempdir()).glob("luvatrix-ios-secrets-*"))

        class _BoomBackend:
            def get_secret(self, app_id: str, key: str) -> str | None:
                raise RuntimeError("boom")

            def set_secret(self, app_id: str, key: str, value: str) -> None:
                raise RuntimeError("boom")

            def delete_secret(self, app_id: str, key: str) -> bool:
                raise RuntimeError("boom")

            def list_secret_keys(self, app_id: str, *, prefix: str | None = None) -> list[str]:
                raise RuntimeError("boom")

        # Force the legacy mkdtemp path via an explicit sentinel if still supported,
        # otherwise construction with a broken backend must not leave orphans either.
        with pytest.raises(Exception):
            store = SecureStringStore.from_keychain(
                app_id="not a valid app id!!",
                key="wos-session",
                platform="ios",
                backend=_BoomBackend(),
                granted_capabilities={"secrets.app"},
            )
            # Probe that matches _make_session_store
            _ = store.load()

        after = set(Path(tempfile.gettempdir()).glob("luvatrix-ios-secrets-*"))
        assert after == before
