"""Rubicon resolves Swift ``static let shared`` as a property, not ``shared()``."""

from __future__ import annotations

import sys
from types import SimpleNamespace


def test_rubicon_backend_uses_shared_property_not_call(monkeypatch) -> None:
    """Production bug: ``bridge_cls.shared()`` TypeErrors on Rubicon ObjCInstance.

    Swift exposes ``@objc public static let shared = ...``. Rubicon surfaces that
    as a non-callable ``ObjCInstance`` attribute. Calling it raised, so
    ``_make_session_store`` fell through to ``_MemorySessionStore`` and
    ``wos-session`` never survived terminate/relaunch.
    """
    from luvatrix_core.platform.ios import storage_secrets_bridge as bridge

    class _BridgeInstance:
        def __init__(self) -> None:
            self.items: dict[tuple[str, str], str] = {}

        def keychainSet_account_value_(self, service: str, account: str, value: str) -> bool:
            self.items[(service, account)] = value
            return True

        def keychainGet_account_(self, service: str, account: str) -> str | None:
            return self.items.get((service, account))

        def keychainDelete_account_(self, service: str, account: str) -> bool:
            return self.items.pop((service, account), None) is not None

        def keychainListKeys_(self, service: str) -> list[str]:
            return sorted(account for svc, account in self.items if svc == service)

    shared_instance = _BridgeInstance()

    class _BridgeClass:
        # Mimic Rubicon: attribute is the instance, not a zero-arg factory.
        shared = shared_instance

    class _ObjCClass:
        def __call__(self, name: str):
            assert name == "LuvatrixStorageSecretsBridge"
            return _BridgeClass

    fake_rubicon = SimpleNamespace(ObjCClass=_ObjCClass())
    monkeypatch.setitem(sys.modules, "rubicon", SimpleNamespace(objc=fake_rubicon))
    monkeypatch.setitem(sys.modules, "rubicon.objc", fake_rubicon)
    monkeypatch.setattr(bridge.sys, "platform", "ios")

    backend = bridge.RubiconIOSKeychainBackend()
    backend.set_secret("ai.nomic.drive.assistant.native", "wos-session", "persist-me")
    assert (
        backend.get_secret("ai.nomic.drive.assistant.native", "wos-session") == "persist-me"
    )


def test_resolve_shared_instance_prefers_property_over_call() -> None:
    from luvatrix_core.platform.ios.storage_secrets_bridge import _resolve_objc_shared_instance

    class _Cls:
        shared = object()

    inst = _resolve_objc_shared_instance(_Cls)
    assert inst is _Cls.shared

    class _CallableShared:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self):
            self.calls += 1
            return "factory"

    factory = _CallableShared()

    class _Cls2:
        shared = factory

    assert _resolve_objc_shared_instance(_Cls2) == "factory"
    assert factory.calls == 1


def test_native_backend_treats_objc_zero_as_write_failure() -> None:
    """Rubicon may surface Swift ``false`` as ``0`` rather than ``False``."""
    from luvatrix_core.platform.ios.storage_secrets_bridge import NativeIOSKeychainBackend
    from luvatrix_core.platform.mobile_storage_contract import SecretsUnavailableError

    class _ZeroBridge:
        keychainLastStatus = -50  # errSecParam

        def keychainSet_account_value_(self, service: str, account: str, value: str) -> int:
            _ = service, account, value
            return 0

        def keychainGet_account_(self, service: str, account: str) -> str | None:
            _ = service, account
            return None

        def keychainDelete_account_(self, service: str, account: str) -> bool:
            _ = service, account
            return False

        def keychainListKeys_(self, service: str) -> list[str]:
            _ = service
            return []

    backend = NativeIOSKeychainBackend(_ZeroBridge())
    try:
        backend.set_secret("ai.nomic.drive.assistant.native", "wos-session", "x")
        raise AssertionError("expected SecretsUnavailableError")
    except SecretsUnavailableError as exc:
        assert "status=-50" in str(exc)


def test_native_backend_prefers_full_rubicon_selector_names() -> None:
    """Rubicon also exposes a bare ``keychainSet`` that is not the 3-arg SecItem API.

    Preferring the bare name first made production call the wrong method, raise
    ``iOS Keychain write failed``, and fall back to in-memory session storage.
    """
    from luvatrix_core.platform.ios.storage_secrets_bridge import NativeIOSKeychainBackend

    class _AmbiguousBridge:
        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}
            self.bare_set_calls = 0
            self.full_set_calls = 0

        def keychainSet(self, *args):  # noqa: N802 — ObjC-style
            self.bare_set_calls += 1
            raise AssertionError("bare keychainSet must not be preferred")

        def keychainGet(self, *args):  # noqa: N802
            raise AssertionError("bare keychainGet must not be preferred")

        def keychainSet_account_value_(self, service: str, account: str, value: str) -> bool:
            self.full_set_calls += 1
            self.store[(service, account)] = value
            return True

        def keychainGet_account_(self, service: str, account: str) -> str | None:
            return self.store.get((service, account))

        def keychainDelete_account_(self, service: str, account: str) -> bool:
            return self.store.pop((service, account), None) is not None

        def keychainListKeys_(self, service: str) -> list[str]:
            return sorted(a for svc, a in self.store if svc == service)

    native = _AmbiguousBridge()
    backend = NativeIOSKeychainBackend(native)
    backend.set_secret("ai.nomic.drive.assistant.native", "wos-session", "ok")
    assert backend.get_secret("ai.nomic.drive.assistant.native", "wos-session") == "ok"
    assert native.full_set_calls == 1
    assert native.bare_set_calls == 0
