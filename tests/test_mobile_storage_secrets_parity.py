from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
from typing import Any

import pytest

from luvatrix.auth.google import GoogleOAuthToken
from luvatrix.auth.sign_in import SecureTokenStore
from luvatrix_core.core.app_storage import (
    STORAGE_CAPABILITY,
    AppStorageService,
    InvalidAppIdError,
    StoragePathEscapeError,
    StoragePermissionDeniedError,
    StorageResult,
    app_storage_dir_name,
    sanitize_app_id,
)
from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.platform.android.storage_secrets_bridge import (
    ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME,
    AndroidStorageSecretsBridge,
    InMemoryAndroidKeystoreBackend,
    NativeAndroidKeystoreBackend,
    android_keystore_alias,
    android_secrets_prefs_name,
    android_storage_base_dir,
    render_android_storage_secrets_kotlin_bridge,
    write_android_storage_secrets_bridge,
)
from luvatrix_core.platform.ios.storage_secrets_bridge import (
    IOS_STORAGE_SECRETS_BRIDGE_FILENAME,
    IOSStorageSecretsBridge,
    InMemoryIOSKeychainBackend,
    NativeIOSKeychainBackend,
    ios_keychain_service_name,
    ios_storage_base_dir,
    render_ios_storage_secrets_swift_bridge,
    write_ios_storage_secrets_bridge,
)
from luvatrix_core.platform.mobile_storage_contract import (
    BRIDGE_ERROR_CODES,
    MOBILE_BRIDGE_METHODS,
    SECRETS_CAPABILITY,
    BridgeResult,
    SecretsPermissionDeniedError,
    SecretsUnavailableError,
)
from luvatrix_core.platform.package_sync import copy_package_tree_for_target
from luvatrix_core.scaffold import init_native_project


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]

CANONICAL_METHODS = frozenset(
    {
        "storage.kv.get",
        "storage.kv.set",
        "storage.kv.delete",
        "storage.kv.list",
        "storage.file.read",
        "storage.file.write",
        "storage.file.delete",
        "storage.file.list",
        "secrets.get",
        "secrets.set",
        "secrets.delete",
        "secrets.list_keys",
    }
)

CANONICAL_ERROR_CODES = frozenset(
    {
        "DENIED",
        "INVALID_PARAM",
        "NOT_FOUND",
        "PATH_ESCAPE",
        "UNAVAILABLE",
    }
)


def _allow_caps(*allowed: str):
    allowed_set = frozenset(allowed)

    def _gate(_app_id: str, capability: str) -> bool:
        return capability in allowed_set

    return _gate


def _make_bridge(
    platform_name: str,
    tmp_path: Path,
    *,
    capability_gate=None,
    audit_logger=None,
    secrets_backend=None,
    use_default_secrets_backend: bool = False,
):
    if platform_name == "ios":
        backend = (
            None
            if use_default_secrets_backend
            else (secrets_backend if secrets_backend is not None else InMemoryIOSKeychainBackend())
        )
        return IOSStorageSecretsBridge(
            app_support_dir=tmp_path / "ios_app_support",
            keychain_backend=backend,
            capability_gate=capability_gate,
            audit_logger=audit_logger,
        )
    if platform_name == "android":
        backend = (
            None
            if use_default_secrets_backend
            else (secrets_backend if secrets_backend is not None else InMemoryAndroidKeystoreBackend())
        )
        return AndroidStorageSecretsBridge(
            files_dir=tmp_path / "android_files",
            keystore_backend=backend,
            capability_gate=capability_gate,
            audit_logger=audit_logger,
        )
    raise AssertionError(f"unexpected platform: {platform_name}")


class TestContractConstantsAndPaths:
    def test_canonical_methods_and_error_codes_match_spec(self) -> None:
        assert STORAGE_CAPABILITY == "storage.app"
        assert SECRETS_CAPABILITY == "secrets.app"
        assert MOBILE_BRIDGE_METHODS == CANONICAL_METHODS
        assert BRIDGE_ERROR_CODES == CANONICAL_ERROR_CODES

    def test_ios_and_android_base_dir_and_namespace_helpers(self, tmp_path: Path) -> None:
        app_id = "com.example.DemoApp"
        dir_name = app_storage_dir_name(app_id)

        ios_base = ios_storage_base_dir(app_support_dir=tmp_path / "AppSupport")
        assert ios_base == tmp_path / "AppSupport" / "Luvatrix" / "apps"
        assert ios_storage_base_dir(env={"LUVATRIX_IOS_APP_SUPPORT_DIR": str(tmp_path / "EnvSupport")}) == (
            tmp_path / "EnvSupport" / "Luvatrix" / "apps"
        )
        assert ios_keychain_service_name(app_id) == f"dev.luvatrix.secrets.{dir_name}"

        android_base = android_storage_base_dir(files_dir=tmp_path / "filesDir")
        assert android_base == tmp_path / "filesDir" / "luvatrix" / "apps"
        assert android_storage_base_dir(env={"LUVATRIX_ANDROID_FILES_DIR": str(tmp_path / "EnvFiles")}) == (
            tmp_path / "EnvFiles" / "luvatrix" / "apps"
        )
        assert android_secrets_prefs_name(app_id) == f"luvatrix_secrets_{dir_name}"
        assert android_keystore_alias(app_id) == f"luvatrix_master_key_{dir_name}"

    def test_case_colliding_app_ids_produce_distinct_mobile_namespaces(self) -> None:
        upper = "com.example.Alpha"
        lower = "com.example.alpha"
        assert ios_keychain_service_name(upper) != ios_keychain_service_name(lower)
        assert android_secrets_prefs_name(upper) != android_secrets_prefs_name(lower)
        assert android_keystore_alias(upper) != android_keystore_alias(lower)


@pytest.mark.parametrize("platform_name", ["ios", "android"])
class TestStorageAndSecretsParity:
    def test_kv_and_file_dispatch_matches_desktop_app_storage_service(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        app_id = "dev.alec.notes"
        caps = frozenset({STORAGE_CAPABILITY, SECRETS_CAPABILITY})

        with (
            AppStorageService(base_dir=tmp_path / "desktop") as desktop,
            _make_bridge(platform_name, tmp_path) as mobile,
        ):
            # Missing KV key -> NOT_FOUND on both
            d_miss = desktop.dispatch(app_id, "storage.get", {"key": "missing"}, granted_capabilities=caps)
            m_miss = mobile.dispatch(app_id, "storage.kv.get", {"key": "missing"}, granted_capabilities=caps)
            assert m_miss.status == d_miss.status == "NOT_FOUND"
            assert m_miss.error_code == "NOT_FOUND"
            assert m_miss.to_storage_result() == StorageResult(
                status="NOT_FOUND",
                value=None,
                error=m_miss.error,
                capability=STORAGE_CAPABILITY,
            )

            # KV set / get / list / delete parity
            payload = {"theme": "dark", "count": 42, "tags": ["a", "b"], "nested": {"ok": True}}
            d_set = desktop.dispatch(
                app_id, "storage.set", {"key": "prefs/ui", "value": payload}, granted_capabilities=caps
            )
            m_set = mobile.dispatch(
                app_id, "storage.kv.set", {"key": "prefs/ui", "value": payload}, granted_capabilities=caps
            )
            assert m_set.status == d_set.status == "OK"
            assert m_set.error_code is None
            assert m_set.value == d_set.value == {"key": "prefs/ui"}

            d_get = desktop.dispatch(app_id, "storage.get", {"key": "prefs/ui"}, granted_capabilities=caps)
            m_get = mobile.dispatch(app_id, "storage.kv.get", {"key": "prefs/ui"}, granted_capabilities=caps)
            assert m_get.status == d_get.status == "OK"
            assert m_get.value == d_get.value == payload

            mobile.dispatch(app_id, "storage.kv.set", {"key": "cache/a", "value": 1}, granted_capabilities=caps)
            desktop.dispatch(app_id, "storage.set", {"key": "cache/a", "value": 1}, granted_capabilities=caps)
            d_list = desktop.dispatch(app_id, "storage.list", {"prefix": "prefs/"}, granted_capabilities=caps)
            m_list = mobile.dispatch(app_id, "storage.kv.list", {"prefix": "prefs/"}, granted_capabilities=caps)
            assert m_list.status == d_list.status == "OK"
            assert m_list.value == d_list.value == {"keys": ["prefs/ui"]}

            d_del = desktop.dispatch(app_id, "storage.delete", {"key": "prefs/ui"}, granted_capabilities=caps)
            m_del = mobile.dispatch(app_id, "storage.kv.delete", {"key": "prefs/ui"}, granted_capabilities=caps)
            assert m_del.status == d_del.status == "OK"
            assert m_del.value == d_del.value == {"deleted": True}

            # File write / read (utf-8 and base64) / list / delete parity
            raw_bytes = b"\x00\x01\x02hello-mobile\xff"
            b64_data = base64.b64encode(raw_bytes).decode("ascii")
            d_fw = desktop.dispatch(
                app_id,
                "storage.file_write",
                {"path": "docs/bin.dat", "data": b64_data, "encoding": "base64"},
                granted_capabilities=caps,
            )
            m_fw = mobile.dispatch(
                app_id,
                "storage.file.write",
                {"path": "docs/bin.dat", "data": b64_data, "encoding": "base64"},
                granted_capabilities=caps,
            )
            assert m_fw.status == d_fw.status == "OK"
            assert m_fw.value == d_fw.value == {"path": "docs/bin.dat", "bytes_written": len(raw_bytes)}

            d_fr = desktop.dispatch(
                app_id,
                "storage.file_read",
                {"path": "docs/bin.dat", "encoding": "base64"},
                granted_capabilities=caps,
            )
            m_fr = mobile.dispatch(
                app_id,
                "storage.file.read",
                {"path": "docs/bin.dat", "encoding": "base64"},
                granted_capabilities=caps,
            )
            assert m_fr.status == d_fr.status == "OK"
            assert m_fr.value == d_fr.value
            assert base64.b64decode(m_fr.value["data"]) == raw_bytes

            d_fl = desktop.dispatch(app_id, "storage.file_list", {"prefix": "docs"}, granted_capabilities=caps)
            m_fl = mobile.dispatch(app_id, "storage.file.list", {"prefix": "docs"}, granted_capabilities=caps)
            assert m_fl.status == d_fl.status == "OK"
            assert m_fl.value == d_fl.value == {"files": ["docs/bin.dat"]}

            d_fd = desktop.dispatch(app_id, "storage.file_delete", {"path": "docs/bin.dat"}, granted_capabilities=caps)
            m_fd = mobile.dispatch(app_id, "storage.file.delete", {"path": "docs/bin.dat"}, granted_capabilities=caps)
            assert m_fd.status == d_fd.status == "OK"
            assert m_fd.value == d_fd.value == {"deleted": True}

            m_fr_miss = mobile.dispatch(app_id, "storage.file.read", {"path": "docs/bin.dat"}, granted_capabilities=caps)
            assert m_fr_miss.status == "NOT_FOUND"
            assert m_fr_miss.error_code == "NOT_FOUND"

            # Desktop P2-PR1 alias method names also work on mobile
            alias_set = mobile.dispatch(
                app_id, "storage.set", {"key": "compat", "value": "ok"}, granted_capabilities=caps
            )
            alias_get = mobile.dispatch(app_id, "storage.get", {"key": "compat"}, granted_capabilities=caps)
            assert alias_set.status == "OK"
            assert alias_get.status == "OK"
            assert alias_get.value == "ok"

    def test_secrets_crud_and_secure_token_store_integration(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        app_id = "dev.alec.auth_app"
        caps = frozenset({SECRETS_CAPABILITY})

        with _make_bridge(platform_name, tmp_path) as bridge:
            miss = bridge.dispatch(app_id, "secrets.get", {"key": "oauth/google"}, granted_capabilities=caps)
            assert miss.status == "NOT_FOUND"
            assert miss.error_code == "NOT_FOUND"
            assert miss.capability == SECRETS_CAPABILITY

            res_set = bridge.dispatch(
                app_id,
                "secrets.set",
                {"key": "oauth/google", "value": "tok_secret_123"},
                granted_capabilities=caps,
            )
            assert res_set.status == "OK"
            assert res_set.error_code is None
            assert res_set.capability == SECRETS_CAPABILITY
            assert res_set.value == {"key": "oauth/google"}

            res_get = bridge.dispatch(app_id, "secrets.get", {"key": "oauth/google"}, granted_capabilities=caps)
            assert res_get.status == "OK"
            assert res_get.value == "tok_secret_123"

            bridge.dispatch(
                app_id,
                "secrets.set",
                {"key": "api/openai", "value": "sk-test-xyz"},
                granted_capabilities=caps,
            )
            res_list = bridge.dispatch(app_id, "secrets.list_keys", {}, granted_capabilities=caps)
            assert res_list.status == "OK"
            assert res_list.value == {"keys": ["api/openai", "oauth/google"]}

            res_prefix = bridge.dispatch(app_id, "secrets.list_keys", {"prefix": "oauth/"}, granted_capabilities=caps)
            assert res_prefix.status == "OK"
            assert res_prefix.value == {"keys": ["oauth/google"]}

            res_del = bridge.dispatch(app_id, "secrets.delete", {"key": "oauth/google"}, granted_capabilities=caps)
            assert res_del.status == "OK"
            assert res_del.value == {"deleted": True}

            res_del_again = bridge.dispatch(app_id, "secrets.delete", {"key": "oauth/google"}, granted_capabilities=caps)
            assert res_del_again.status == "OK"
            assert res_del_again.value == {"deleted": False}

            # SecureTokenStore integration via app-scoped secrets facade
            scoped_secrets = bridge.secrets_for_app(app_id, granted_capabilities=caps)
            token_store = SecureTokenStore(
                read_secret=scoped_secrets.get,
                write_secret=scoped_secrets.set,
                delete_secret=scoped_secrets.delete,
                key="google.oauth",
            )
            token = GoogleOAuthToken(
                access_token="access-abc",
                token_type="Bearer",
                expires_at=1234567890.0,
                refresh_token="refresh-def",
                scope="openid email",
            )
            token_store.save(token)
            assert token_store.load() == token
            token_store.clear()
            assert token_store.load() is None

    def test_dispatch_json_envelope_round_trip(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        caps = frozenset({STORAGE_CAPABILITY, SECRETS_CAPABILITY})
        with _make_bridge(platform_name, tmp_path) as bridge:
            set_json = bridge.dispatch_json(
                json.dumps(
                    {
                        "app_id": "dev.alec.wire",
                        "method": "storage.kv.set",
                        "params": {"key": "k1", "value": {"v": 9}},
                    }
                ),
                granted_capabilities=caps,
            )
            parsed_set = json.loads(set_json)
            assert parsed_set["status"] == "OK"
            assert parsed_set["value"] == {"key": "k1"}

            bad_json = json.loads(bridge.dispatch_json("{not valid json", granted_capabilities=caps))
            assert bad_json["status"] == "ERROR"
            assert bad_json["error_code"] == "INVALID_PARAM"

    def test_invalid_params_and_closed_bridge_map_to_canonical_error_codes(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        caps = frozenset({STORAGE_CAPABILITY, SECRETS_CAPABILITY})
        bridge = _make_bridge(platform_name, tmp_path)
        try:
            unknown = bridge.dispatch("dev.alec.err", "storage.unknown", {}, granted_capabilities=caps)
            assert unknown.status == "ERROR"
            assert unknown.error_code == "INVALID_PARAM"

            bad_nan = bridge.dispatch(
                "dev.alec.err", "storage.kv.set", {"key": "k", "value": float("nan")}, granted_capabilities=caps
            )
            assert bad_nan.status == "ERROR"
            assert bad_nan.error_code == "INVALID_PARAM"

            bad_b64 = bridge.dispatch(
                "dev.alec.err",
                "storage.file.write",
                {"path": "a.bin", "data": "!!!not-base64!!!", "encoding": "base64"},
                granted_capabilities=caps,
            )
            assert bad_b64.status == "ERROR"
            assert bad_b64.error_code == "INVALID_PARAM"

            bad_secret = bridge.dispatch(
                "dev.alec.err", "secrets.set", {"key": "k", "value": 12345}, granted_capabilities=caps
            )
            assert bad_secret.status == "ERROR"
            assert bad_secret.error_code == "INVALID_PARAM"
            assert bad_secret.capability == SECRETS_CAPABILITY
        finally:
            bridge.close()

        closed_res = bridge.dispatch(
            "dev.alec.err", "storage.kv.set", {"key": "after_close", "value": 1}, granted_capabilities=caps
        )
        assert closed_res.status == "ERROR"
        assert closed_res.error_code == "UNAVAILABLE"


@pytest.mark.parametrize("platform_name", ["ios", "android"])
class TestFailClosedCapabilityGating:
    @pytest.mark.parametrize(
        ("method", "params", "expected_cap"),
        [
            ("storage.kv.get", {"key": "k"}, STORAGE_CAPABILITY),
            ("storage.kv.set", {"key": "k", "value": 1}, STORAGE_CAPABILITY),
            ("storage.kv.delete", {"key": "k"}, STORAGE_CAPABILITY),
            ("storage.kv.list", {}, STORAGE_CAPABILITY),
            ("storage.file.read", {"path": "a.txt"}, STORAGE_CAPABILITY),
            ("storage.file.write", {"path": "a.txt", "data": "hi"}, STORAGE_CAPABILITY),
            ("storage.file.delete", {"path": "a.txt"}, STORAGE_CAPABILITY),
            ("storage.file.list", {}, STORAGE_CAPABILITY),
            ("secrets.get", {"key": "k"}, SECRETS_CAPABILITY),
            ("secrets.set", {"key": "k", "value": "v"}, SECRETS_CAPABILITY),
            ("secrets.delete", {"key": "k"}, SECRETS_CAPABILITY),
            ("secrets.list_keys", {}, SECRETS_CAPABILITY),
        ],
    )
    def test_fail_closed_when_no_gate_or_grants_configured(
        self,
        platform_name: str,
        tmp_path: Path,
        method: str,
        params: dict[str, Any],
        expected_cap: str,
    ) -> None:
        with _make_bridge(platform_name, tmp_path) as bridge:
            res = bridge.dispatch("dev.alec.locked", method, params)
            assert res.status == "DENIED"
            assert res.error_code == "DENIED"
            assert res.capability == expected_cap
            assert res.value is None

    def test_storage_and_secrets_capabilities_are_strictly_separate(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        with _make_bridge(platform_name, tmp_path) as bridge:
            only_storage = frozenset({STORAGE_CAPABILITY})
            only_secrets = frozenset({SECRETS_CAPABILITY})

            assert bridge.dispatch(
                "dev.alec.sep", "storage.kv.set", {"key": "a", "value": 1}, granted_capabilities=only_storage
            ).status == "OK"
            denied_secret = bridge.dispatch(
                "dev.alec.sep", "secrets.set", {"key": "s", "value": "topsecret"}, granted_capabilities=only_storage
            )
            assert denied_secret.status == "DENIED"
            assert denied_secret.error_code == "DENIED"
            assert denied_secret.capability == SECRETS_CAPABILITY

            assert bridge.dispatch(
                "dev.alec.sep", "secrets.set", {"key": "s", "value": "topsecret"}, granted_capabilities=only_secrets
            ).status == "OK"
            denied_storage = bridge.dispatch(
                "dev.alec.sep", "storage.kv.get", {"key": "a"}, granted_capabilities=only_secrets
            )
            assert denied_storage.status == "DENIED"
            assert denied_storage.error_code == "DENIED"
            assert denied_storage.capability == STORAGE_CAPABILITY

            with pytest.raises(SecretsPermissionDeniedError) as exc_info:
                bridge.secrets_for_app("dev.alec.sep", granted_capabilities=only_storage).get("s")
            assert exc_info.value.status == "DENIED"
            assert exc_info.value.error_code == "DENIED"

            with pytest.raises(StoragePermissionDeniedError):
                bridge.storage_for_app("dev.alec.sep", granted_capabilities=only_secrets).get("a")

    def test_both_gate_and_granted_capabilities_must_allow(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        with _make_bridge(
            platform_name,
            tmp_path,
            capability_gate=_allow_caps(STORAGE_CAPABILITY),
        ) as bridge:
            # Gate allows storage.app, but granted_capabilities omits it -> DENIED
            res1 = bridge.dispatch(
                "dev.alec.dual",
                "storage.kv.set",
                {"key": "k", "value": 1},
                granted_capabilities=frozenset(),
            )
            assert res1.status == "DENIED"
            assert res1.error_code == "DENIED"

            # granted_capabilities includes secrets.app, but gate denies it -> DENIED
            res2 = bridge.dispatch(
                "dev.alec.dual",
                "secrets.set",
                {"key": "k", "value": "v"},
                granted_capabilities=frozenset({SECRETS_CAPABILITY}),
            )
            assert res2.status == "DENIED"
            assert res2.error_code == "DENIED"

    def test_capability_checked_before_parameter_validation(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        with _make_bridge(platform_name, tmp_path) as bridge:
            for method in ("storage.kv.set", "storage.file.write", "secrets.set"):
                res = bridge.dispatch("dev.alec.order", method, {}, granted_capabilities=frozenset())
                assert res.status == "DENIED"
                assert res.error_code == "DENIED"


@pytest.mark.parametrize("platform_name", ["ios", "android"])
class TestNamespaceIsolationAndPathTraversal:
    def test_per_app_and_case_collision_isolation(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        caps = frozenset({STORAGE_CAPABILITY, SECRETS_CAPABILITY})
        with _make_bridge(platform_name, tmp_path) as bridge:
            app_a = "com.example.Alpha"
            app_b = "com.example.alpha"
            app_c = "com.example.beta"

            for app_id, val in ((app_a, "A"), (app_b, "a"), (app_c, "B")):
                assert bridge.dispatch(
                    app_id, "storage.kv.set", {"key": "shared", "value": val}, granted_capabilities=caps
                ).status == "OK"
                assert bridge.dispatch(
                    app_id,
                    "storage.file.write",
                    {"path": "note.txt", "data": f"file-{val}"},
                    granted_capabilities=caps,
                ).status == "OK"
                assert bridge.dispatch(
                    app_id, "secrets.set", {"key": "token", "value": f"secret-{val}"}, granted_capabilities=caps
                ).status == "OK"

            for app_id, val in ((app_a, "A"), (app_b, "a"), (app_c, "B")):
                assert bridge.dispatch(
                    app_id, "storage.kv.get", {"key": "shared"}, granted_capabilities=caps
                ).value == val
                file_res = bridge.dispatch(
                    app_id, "storage.file.read", {"path": "note.txt", "encoding": "utf-8"}, granted_capabilities=caps
                )
                assert file_res.value["data"] == f"file-{val}"
                assert bridge.dispatch(
                    app_id, "secrets.get", {"key": "token"}, granted_capabilities=caps
                ).value == f"secret-{val}"

            # Deleting in app_a does not affect app_b or app_c
            bridge.dispatch(app_a, "secrets.delete", {"key": "token"}, granted_capabilities=caps)
            assert bridge.dispatch(app_a, "secrets.get", {"key": "token"}, granted_capabilities=caps).status == "NOT_FOUND"
            assert bridge.dispatch(app_b, "secrets.get", {"key": "token"}, granted_capabilities=caps).value == "secret-a"
            assert bridge.dispatch(app_c, "secrets.get", {"key": "token"}, granted_capabilities=caps).value == "secret-B"

    @pytest.mark.parametrize(
        "bad_path",
        [
            "../outside.txt",
            "a/../../outside.txt",
            "/etc/passwd",
            "sub\\file.txt",
            "C:secret.txt",
            "bad\x00.txt",
            "nested/",
            ".",
            "",
        ],
    )
    def test_path_traversal_returns_path_escape_error_code(
        self,
        platform_name: str,
        tmp_path: Path,
        bad_path: str,
    ) -> None:
        caps = frozenset({STORAGE_CAPABILITY})
        with _make_bridge(platform_name, tmp_path) as bridge:
            for method, params in (
                ("storage.file.write", {"path": bad_path, "data": "x"}),
                ("storage.file.read", {"path": bad_path}),
                ("storage.file.delete", {"path": bad_path}),
            ):
                res = bridge.dispatch("dev.alec.escape", method, params, granted_capabilities=caps)
                assert res.status == "ERROR"
                assert res.error_code == "PATH_ESCAPE"

    def test_symlink_and_symlink_loop_rejected_with_path_escape(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        caps = frozenset({STORAGE_CAPABILITY})
        with _make_bridge(platform_name, tmp_path) as bridge:
            app_id = "dev.alec.symlink"
            bridge.dispatch(
                app_id, "storage.file.write", {"path": "ok.txt", "data": "safe"}, granted_capabilities=caps
            )
            outside = tmp_path / "outside_secret.txt"
            outside.write_text("host-secret", encoding="utf-8")

            files_dir = bridge.app_root(app_id) / "files"
            os.symlink(outside, files_dir / "escape_link.txt")
            os.symlink(files_dir / "loop_link.txt", files_dir / "loop_link.txt")

            for bad_name in ("escape_link.txt", "loop_link.txt"):
                read_res = bridge.dispatch(app_id, "storage.file.read", {"path": bad_name}, granted_capabilities=caps)
                assert read_res.status == "ERROR"
                assert read_res.error_code == "PATH_ESCAPE"
                write_res = bridge.dispatch(
                    app_id, "storage.file.write", {"path": bad_name, "data": "pwn"}, granted_capabilities=caps
                )
                assert write_res.status == "ERROR"
                assert write_res.error_code == "PATH_ESCAPE"

            with pytest.raises(StoragePathEscapeError):
                bridge.storage_for_app(app_id, granted_capabilities=caps).read_text("escape_link.txt")

    @pytest.mark.parametrize("bad_app_id", ["", "../evil", "a/b", "CON", "bad\x00id", "a" * 129])
    def test_invalid_app_id_returns_invalid_param(
        self,
        platform_name: str,
        tmp_path: Path,
        bad_app_id: str,
    ) -> None:
        caps = frozenset({STORAGE_CAPABILITY, SECRETS_CAPABILITY})
        with _make_bridge(platform_name, tmp_path) as bridge:
            res = bridge.dispatch(bad_app_id, "secrets.get", {"key": "k"}, granted_capabilities=caps)
            assert res.status == "ERROR"
            assert res.error_code == "INVALID_PARAM"
            with pytest.raises(InvalidAppIdError):
                sanitize_app_id(bad_app_id)


@pytest.mark.parametrize("platform_name", ["ios", "android"])
class TestAuditAndSecretRedaction:
    def test_audit_logs_and_exceptions_never_leak_secret_values(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        secret_sentinel = "LUVATRIX_SUPER_SECRET_SENTINEL_9f8e7d6c5b4a"
        events: list[dict[str, object]] = []
        jsonl_path = tmp_path / f"audit_{platform_name}.jsonl"
        sqlite_path = tmp_path / f"audit_{platform_name}.sqlite3"
        jsonl_sink = JsonlAuditSink(jsonl_path)
        sqlite_sink = SQLiteAuditSink(sqlite_path)

        def _audit(entry: dict[str, object]) -> None:
            events.append(entry)
            jsonl_sink.log(entry)
            sqlite_sink.log(entry)

        caps = frozenset({STORAGE_CAPABILITY, SECRETS_CAPABILITY})
        with _make_bridge(platform_name, tmp_path, audit_logger=_audit) as bridge:
            bridge.dispatch(
                "dev.alec.audit",
                "secrets.set",
                {"key": "prod/api_key", "value": secret_sentinel},
                granted_capabilities=caps,
            )
            bridge.dispatch("dev.alec.audit", "secrets.get", {"key": "prod/api_key"}, granted_capabilities=caps)
            bridge.dispatch("dev.alec.audit", "secrets.list_keys", {}, granted_capabilities=caps)
            bridge.dispatch("dev.alec.audit", "secrets.delete", {"key": "prod/api_key"}, granted_capabilities=caps)
            # Denied call carrying secret value
            bridge.dispatch(
                "dev.alec.audit",
                "secrets.set",
                {"key": "prod/api_key", "value": secret_sentinel},
                granted_capabilities=frozenset(),
            )
            # Storage write carrying sensitive payload
            bridge.dispatch(
                "dev.alec.audit",
                "storage.kv.set",
                {"key": "doc", "value": {"body": secret_sentinel}},
                granted_capabilities=caps,
            )

        assert len(events) == 6
        assert all(event["platform"] == platform_name for event in events)
        serialized_events = json.dumps(events)
        assert secret_sentinel not in serialized_events
        assert secret_sentinel not in jsonl_path.read_text(encoding="utf-8")
        assert sqlite_sink.summarize()["total"] == 6

    def test_faulty_backend_exception_is_scrubbed_and_mapped_to_unavailable(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        secret_sentinel = "LUVATRIX_LEAKED_BACKEND_SECRET_00112233"
        events: list[dict[str, object]] = []

        class _LeakyFailingBackend:
            def get_secret(self, app_id: str, key: str) -> str | None:
                raise RuntimeError(f"native error while reading {secret_sentinel}")

            def set_secret(self, app_id: str, key: str, value: str) -> None:
                raise RuntimeError(f"keychain/keystore write failed for value={value!r}")

            def delete_secret(self, app_id: str, key: str) -> bool:
                raise RuntimeError(f"delete failed for {secret_sentinel}")

            def list_secret_keys(self, app_id: str, *, prefix: str | None = None) -> list[str]:
                raise RuntimeError(f"list failed exposing {secret_sentinel}")

        caps = frozenset({SECRETS_CAPABILITY})
        with _make_bridge(
            platform_name,
            tmp_path,
            secrets_backend=_LeakyFailingBackend(),
            audit_logger=events.append,
        ) as bridge:
            res = bridge.dispatch(
                "dev.alec.leaky",
                "secrets.set",
                {"key": "token", "value": secret_sentinel},
                granted_capabilities=caps,
            )
            assert res.status == "ERROR"
            assert res.error_code == "UNAVAILABLE"
            assert res.error is not None
            assert secret_sentinel not in res.error
            assert secret_sentinel not in json.dumps(events)

            with pytest.raises(SecretsUnavailableError) as exc_info:
                bridge.set_secret("dev.alec.leaky", "token", secret_sentinel, granted_capabilities=caps)
            assert secret_sentinel not in str(exc_info.value)

    def test_default_native_secrets_backend_degrades_gracefully_without_sdk(
        self,
        platform_name: str,
        tmp_path: Path,
    ) -> None:
        caps = frozenset({SECRETS_CAPABILITY})
        with _make_bridge(platform_name, tmp_path, use_default_secrets_backend=True) as bridge:
            res = bridge.dispatch("dev.alec.nosdk", "secrets.get", {"key": "k"}, granted_capabilities=caps)
            assert res.status == "ERROR"
            assert res.error_code == "UNAVAILABLE"


class TestNativeBridgeAdapters:
    def test_ios_native_bridge_adapter_round_trips_with_mock_swift_bridge(self, tmp_path: Path) -> None:
        class _MockSwiftKeychainBridge:
            def __init__(self) -> None:
                self.store: dict[tuple[str, str], str] = {}

            def keychainSet(self, service: str, account: str, value: str) -> None:
                self.store[(service, account)] = value

            def keychainGet(self, service: str, account: str) -> str | None:
                return self.store.get((service, account))

            def keychainDelete(self, service: str, account: str) -> bool:
                return self.store.pop((service, account), None) is not None

            def keychainListKeys(self, service: str) -> list[str]:
                return sorted(account for svc, account in self.store if svc == service)

        native = _MockSwiftKeychainBridge()
        backend = NativeIOSKeychainBackend(native)
        caps = frozenset({SECRETS_CAPABILITY})
        with IOSStorageSecretsBridge(
            app_support_dir=tmp_path / "ios",
            keychain_backend=backend,
        ) as bridge:
            assert bridge.dispatch(
                "com.example.iosapp", "secrets.set", {"key": "k1", "value": "v1"}, granted_capabilities=caps
            ).status == "OK"
            expected_service = ios_keychain_service_name("com.example.iosapp")
            assert (expected_service, "k1") in native.store
            assert bridge.dispatch(
                "com.example.iosapp", "secrets.get", {"key": "k1"}, granted_capabilities=caps
            ).value == "v1"
            assert bridge.dispatch(
                "com.example.iosapp", "secrets.list_keys", {}, granted_capabilities=caps
            ).value == {"keys": ["k1"]}
            assert bridge.dispatch(
                "com.example.iosapp", "secrets.delete", {"key": "k1"}, granted_capabilities=caps
            ).value == {"deleted": True}

    def test_android_native_bridge_adapter_supports_dedicated_and_legacy_vulkan_view(self, tmp_path: Path) -> None:
        # 1) Full dedicated Kotlin bridge (per-app prefs_name + keystore_alias)
        class _MockKotlinSecretsBridge:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str, str]] = []
                self.store: dict[tuple[str, str], str] = {}

            def setSecret(self, prefs_name: str, key_alias: str, key: str, value: str) -> None:
                self.calls.append((prefs_name, key_alias, key))
                self.store[(prefs_name, key)] = value

            def getSecret(self, prefs_name: str, key_alias: str, key: str) -> str | None:
                _ = key_alias
                return self.store.get((prefs_name, key))

            def deleteSecret(self, prefs_name: str, key_alias: str, key: str) -> bool:
                _ = key_alias
                return self.store.pop((prefs_name, key), None) is not None

            def listSecretKeys(self, prefs_name: str, key_alias: str) -> list[str]:
                _ = key_alias
                return sorted(k for p, k in self.store if p == prefs_name)

        kotlin_bridge = _MockKotlinSecretsBridge()
        caps = frozenset({SECRETS_CAPABILITY})
        with AndroidStorageSecretsBridge(
            files_dir=tmp_path / "android1",
            keystore_backend=NativeAndroidKeystoreBackend(kotlin_bridge),
        ) as bridge:
            assert bridge.dispatch(
                "com.example.droid", "secrets.set", {"key": "refresh", "value": "r-1"}, granted_capabilities=caps
            ).status == "OK"
            assert kotlin_bridge.calls == [
                (
                    android_secrets_prefs_name("com.example.droid"),
                    android_keystore_alias("com.example.droid"),
                    "refresh",
                )
            ]
            assert bridge.dispatch(
                "com.example.droid", "secrets.get", {"key": "refresh"}, granted_capabilities=caps
            ).value == "r-1"
            assert bridge.dispatch(
                "com.example.droid", "secrets.list_keys", {}, granted_capabilities=caps
            ).value == {"keys": ["refresh"]}
            assert bridge.dispatch(
                "com.example.droid", "secrets.delete", {"key": "refresh"}, granted_capabilities=caps
            ).value == {"deleted": True}

        # 2) Legacy LuvatrixVulkanView adapter (writeSecureSecret / readSecureSecret / deleteSecureSecret)
        class _LegacyVulkanView:
            def __init__(self) -> None:
                self.store: dict[str, str] = {}

            def writeSecureSecret(self, key: str, value: str) -> None:
                self.store[key] = value

            def readSecureSecret(self, key: str) -> str | None:
                return self.store.get(key)

            def deleteSecureSecret(self, key: str) -> None:
                self.store.pop(key, None)

        legacy_view = _LegacyVulkanView()
        with AndroidStorageSecretsBridge(
            files_dir=tmp_path / "android2",
            keystore_backend=NativeAndroidKeystoreBackend(legacy_view),
        ) as bridge:
            assert bridge.dispatch(
                "com.example.app_one", "secrets.set", {"key": "tok", "value": "v-one"}, granted_capabilities=caps
            ).status == "OK"
            assert bridge.dispatch(
                "com.example.app_two", "secrets.set", {"key": "tok", "value": "v-two"}, granted_capabilities=caps
            ).status == "OK"
            assert bridge.dispatch(
                "com.example.app_one", "secrets.get", {"key": "tok"}, granted_capabilities=caps
            ).value == "v-one"
            assert bridge.dispatch(
                "com.example.app_two", "secrets.get", {"key": "tok"}, granted_capabilities=caps
            ).value == "v-two"
            assert bridge.dispatch(
                "com.example.app_one", "secrets.list_keys", {}, granted_capabilities=caps
            ).value == {"keys": ["tok"]}
            assert bridge.dispatch(
                "com.example.app_one", "secrets.delete", {"key": "tok"}, granted_capabilities=caps
            ).value == {"deleted": True}
            assert bridge.dispatch(
                "com.example.app_one", "secrets.get", {"key": "tok"}, granted_capabilities=caps
            ).status == "NOT_FOUND"
            assert bridge.dispatch(
                "com.example.app_two", "secrets.get", {"key": "tok"}, granted_capabilities=caps
            ).value == "v-two"


class TestScaffoldAndNativeBridgeContracts:
    def test_ios_swift_bridge_template_and_scaffold_parity(self, tmp_path: Path) -> None:
        rendered = render_ios_storage_secrets_swift_bridge()
        template_file = (
            REPOSITORY_ROOT
            / "luvatrix_core"
            / "templates"
            / "native"
            / "ios"
            / "Luvatrix"
            / IOS_STORAGE_SECRETS_BRIDGE_FILENAME
        )
        repo_ios_file = REPOSITORY_ROOT / "ios" / "Luvatrix" / IOS_STORAGE_SECRETS_BRIDGE_FILENAME

        assert template_file.is_file()
        assert repo_ios_file.is_file()
        assert template_file.read_text(encoding="utf-8") == rendered
        assert repo_ios_file.read_text(encoding="utf-8") == rendered

        for method in CANONICAL_METHODS:
            assert f'"{method}"' in rendered
        for code in CANONICAL_ERROR_CODES:
            assert f'"{code}"' in rendered
        assert '"storage.app"' in rendered
        assert '"secrets.app"' in rendered
        assert "applicationSupportDirectory" in rendered
        assert "SecItemCopyMatching" in rendered
        assert "SecItemAdd" in rendered
        assert "SecItemUpdate" in rendered
        assert "SecItemDelete" in rendered
        assert "kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly" in rendered

        # init_native_project copies the Swift bridge automatically
        app_dir = tmp_path / "ios_app"
        app_dir.mkdir()
        scaffold = init_native_project(app_dir, target="ios", out=app_dir / "ios")
        assert (scaffold.path / "Luvatrix" / IOS_STORAGE_SECRETS_BRIDGE_FILENAME).is_file()

        # Explicit writer helper also writes cleanly
        custom_proj = tmp_path / "custom_ios"
        written = write_ios_storage_secrets_bridge(custom_proj)
        assert written == custom_proj / "Luvatrix" / IOS_STORAGE_SECRETS_BRIDGE_FILENAME
        assert written.read_text(encoding="utf-8") == rendered

    def test_android_kotlin_bridge_template_and_scaffold_parity(self, tmp_path: Path) -> None:
        rendered = render_android_storage_secrets_kotlin_bridge()
        template_file = (
            REPOSITORY_ROOT
            / "luvatrix_core"
            / "templates"
            / "native"
            / "android"
            / "app"
            / "src"
            / "main"
            / "java"
            / "com"
            / "luvatrix"
            / "app"
            / ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME
        )
        repo_android_file = (
            REPOSITORY_ROOT
            / "android"
            / "app"
            / "src"
            / "main"
            / "java"
            / "com"
            / "luvatrix"
            / "app"
            / ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME
        )

        assert template_file.is_file()
        assert repo_android_file.is_file()
        assert template_file.read_text(encoding="utf-8") == rendered
        assert repo_android_file.read_text(encoding="utf-8") == rendered

        for method in CANONICAL_METHODS:
            assert f'"{method}"' in rendered
        for code in CANONICAL_ERROR_CODES:
            assert f'"{code}"' in rendered
        assert '"storage.app"' in rendered
        assert '"secrets.app"' in rendered
        assert "context.filesDir" in rendered
        assert "AndroidKeyStore" in rendered
        assert "AES/GCM/NoPadding" in rendered
        assert "KeyProperties.BLOCK_MODE_GCM" in rendered
        assert "EncryptedSharedPreferences" in rendered

        # init_native_project copies the Kotlin bridge automatically
        app_dir = tmp_path / "android_app"
        app_dir.mkdir()
        scaffold = init_native_project(app_dir, target="android", out=app_dir / "android")
        assert (
            scaffold.path
            / "app"
            / "src"
            / "main"
            / "java"
            / "com"
            / "luvatrix"
            / "app"
            / ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME
        ).is_file()

        # Custom package name writer works and rejects unsafe package names
        custom_proj = tmp_path / "custom_android"
        written = write_android_storage_secrets_bridge(custom_proj, package_name="dev.alec.demo")
        assert written == custom_proj / "app" / "src" / "main" / "java" / "dev" / "alec" / "demo" / ANDROID_STORAGE_SECRETS_BRIDGE_FILENAME
        assert "package dev.alec.demo" in written.read_text(encoding="utf-8")

        with pytest.raises(ValueError):
            write_android_storage_secrets_bridge(custom_proj, package_name="../bad.pkg")


class TestLazyImportAndPackagingIsolation:
    def _run_import_probe(self, source: str) -> list[str]:
        script = textwrap.dedent(
            f"""
            import json
            import sys

            {source}

            print(json.dumps(sorted(sys.modules)))
            """
        )
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPOSITORY_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(completed.stdout)

    def test_platform_packages_keep_storage_bridges_lazy(self) -> None:
        ios_modules = self._run_import_probe("import luvatrix_core.platform.ios")
        assert "luvatrix_core.platform.ios.storage_secrets_bridge" not in ios_modules
        assert not any(m.startswith("luvatrix_core.platform.android") for m in ios_modules)
        assert not any(m == "rubicon" or m.startswith("rubicon.") for m in ios_modules)
        assert not any(m == "torch" or m.startswith("torch.") for m in ios_modules)

        android_modules = self._run_import_probe("import luvatrix_core.platform.android")
        assert "luvatrix_core.platform.android.storage_secrets_bridge" not in android_modules
        assert not any(m.startswith("luvatrix_core.platform.ios") for m in android_modules)
        assert not any(m == "torch" or m.startswith("torch.") for m in android_modules)

    def test_lazy_reexports_preserve_identity_and_cross_platform_isolation(self) -> None:
        ios_modules = self._run_import_probe(
            """
            from luvatrix_core.platform.ios import IOSStorageSecretsBridge
            from luvatrix_core.platform.ios.storage_secrets_bridge import (
                IOSStorageSecretsBridge as DirectIOSBridge,
            )
            assert IOSStorageSecretsBridge is DirectIOSBridge
            """
        )
        assert "luvatrix_core.platform.ios.storage_secrets_bridge" in ios_modules
        assert not any(m.startswith("luvatrix_core.platform.android") for m in ios_modules)
        assert not any(m == "rubicon" or m.startswith("rubicon.") for m in ios_modules)
        assert not any(m == "torch" or m.startswith("torch.") for m in ios_modules)

        android_modules = self._run_import_probe(
            """
            from luvatrix_core.platform.android import AndroidStorageSecretsBridge
            from luvatrix_core.platform.android.storage_secrets_bridge import (
                AndroidStorageSecretsBridge as DirectAndroidBridge,
            )
            assert AndroidStorageSecretsBridge is DirectAndroidBridge
            """
        )
        assert "luvatrix_core.platform.android.storage_secrets_bridge" in android_modules
        assert not any(m.startswith("luvatrix_core.platform.ios") for m in android_modules)
        assert not any(m == "torch" or m.startswith("torch.") for m in android_modules)

    def test_package_sync_preserves_shared_contract_and_prunes_sibling_mobile_platform(
        self,
        tmp_path: Path,
    ) -> None:
        src = REPOSITORY_ROOT / "luvatrix_core"

        ios_dst = tmp_path / "ios_pkg" / "luvatrix_core"
        copy_package_tree_for_target(src, ios_dst, target_platform="ios")
        assert (ios_dst / "platform" / "mobile_storage_contract.py").is_file()
        assert (ios_dst / "platform" / "ios" / "storage_secrets_bridge.py").is_file()
        assert not (ios_dst / "platform" / "android").exists()

        android_dst = tmp_path / "android_pkg" / "luvatrix_core"
        copy_package_tree_for_target(src, android_dst, target_platform="android")
        assert (android_dst / "platform" / "mobile_storage_contract.py").is_file()
        assert (android_dst / "platform" / "android" / "storage_secrets_bridge.py").is_file()
        assert not (android_dst / "platform" / "ios").exists()
