from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor

import pytest

from luvatrix.auth import (
    GoogleAuthError,
    GoogleOAuthClient,
    GoogleOAuthConfig,
    GoogleOAuthToken,
    SecureTokenStore,
)
from luvatrix_core.core.app_storage import (
    InvalidAppIdError,
    app_storage_dir_name,
)
from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.platform.macos.keychain import (
    KEYCHAIN_SERVICE_PREFIX,
    SECRETS_CAPABILITY,
    AppScopedSecrets,
    AppSecretsService,
    InMemoryKeychainBackend,
    KeychainBackendError,
    KeychainUnavailableError,
    MacOSKeychainBackend,
    SecretsPermissionDeniedError,
    SecretsResult,
    keychain_service_name,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _allow_secrets(_app_id: str, capability: str) -> bool:
    return capability == SECRETS_CAPABILITY


def _deny_all(_app_id: str, _capability: str) -> bool:
    return False


class TestNamespaceIsolationAndCaseCollision:
    def test_keychain_service_name_uses_app_storage_dir_name(self) -> None:
        app_id = "dev.alec.spotify-light"
        expected = f"{KEYCHAIN_SERVICE_PREFIX}{app_storage_dir_name(app_id)}"
        assert keychain_service_name(app_id) == expected
        assert keychain_service_name(app_id).startswith("com.luvatrix.app.")

    @pytest.mark.parametrize(
        "invalid_id",
        [
            "",
            "   ",
            ".hidden",
            "trailing.",
            "-leading",
            "..",
            "../escape",
            "a/b",
            "a\\b",
            "app\x00id",
            "app\nid",
            "CON",
            "nul",
            "a" * 129,
        ],
    )
    def test_invalid_app_ids_rejected(self, invalid_id: str) -> None:
        with pytest.raises(InvalidAppIdError):
            keychain_service_name(invalid_id)

    def test_case_only_app_ids_never_collide(self) -> None:
        svc_upper = keychain_service_name("com.example.App")
        svc_lower = keychain_service_name("com.example.app")
        assert svc_upper != svc_lower

        backend = InMemoryKeychainBackend()
        service = AppSecretsService(backend=backend, capability_gate=_allow_secrets)

        service.set("com.example.App", "api_key", "upper-secret")
        assert service.get("com.example.app", "api_key") is None
        assert service.list_keys("com.example.app") == []
        assert service.delete("com.example.app", "api_key") is False

        service.set("com.example.app", "api_key", "lower-secret")
        assert service.get("com.example.App", "api_key") == "upper-secret"
        assert service.get("com.example.app", "api_key") == "lower-secret"

    def test_per_app_secret_isolation(self) -> None:
        backend = InMemoryKeychainBackend()
        service = AppSecretsService(backend=backend, capability_gate=_allow_secrets)

        service.set("com.example.alpha", "token", "alpha-token")
        service.set("com.example.alpha", "refresh", "alpha-refresh")

        assert service.get("com.example.beta", "token") is None
        assert service.exists("com.example.beta", "token") is False
        assert service.list_keys("com.example.beta") == []
        assert service.delete("com.example.beta", "token") is False

        service.set("com.example.beta", "token", "beta-token")
        assert service.get("com.example.alpha", "token") == "alpha-token"
        assert service.get("com.example.beta", "token") == "beta-token"
        assert service.list_keys("com.example.alpha") == ["refresh", "token"]
        assert service.list_keys("com.example.beta") == ["token"]

        assert service.delete("com.example.alpha", "token") is True
        assert service.get("com.example.alpha", "token") is None
        assert service.get("com.example.beta", "token") == "beta-token"


class TestSecretsCRUDAndValidation:
    def test_crud_prefix_overwrite_and_special_values(self) -> None:
        backend = InMemoryKeychainBackend()
        service = AppSecretsService(backend=backend, capability_gate=_allow_secrets)
        app_id = "dev.alec.secrets_demo"

        assert service.get(app_id, "missing") is None
        assert service.get(app_id, "missing", default="fallback") == "fallback"
        assert service.exists(app_id, "missing") is False

        multiline = 'line1\n"quoted" \'single\' \\slash\\ emoji-key\n  spaces  '
        service.set(app_id, "oauth/google", multiline)
        service.set(app_id, "oauth/github", "ghp_secret_token")
        service.set(app_id, "empty_val", "")
        service.set(app_id, "other/item", "val")

        assert service.exists(app_id, "oauth/google") is True
        assert service.get(app_id, "oauth/google") == multiline
        assert service.exists(app_id, "empty_val") is True
        assert service.get(app_id, "empty_val", default="fallback") == ""

        # list_keys returns ONLY keys (sorted), never values
        all_keys = service.list_keys(app_id)
        assert all_keys == ["empty_val", "oauth/github", "oauth/google", "other/item"]
        assert all("ghp_secret_token" not in k and "line1" not in k for k in all_keys)
        assert service.list_keys(app_id, prefix="oauth/") == ["oauth/github", "oauth/google"]
        assert service.list_keys(app_id, prefix="nonexistent/") == []

        # Overwrite existing secret
        service.set(app_id, "oauth/github", "ghp_rotated_token")
        assert service.get(app_id, "oauth/github") == "ghp_rotated_token"

        # Delete returns True once, then False
        assert service.delete(app_id, "oauth/github") is True
        assert service.delete(app_id, "oauth/github") is False
        assert service.get(app_id, "oauth/github") is None

    @pytest.mark.parametrize(
        "bad_key",
        ["", "key\x00bad", "key\nbad", "key\rbad", "k" * 1025],
    )
    def test_invalid_secret_keys_rejected(self, bad_key: str) -> None:
        service = AppSecretsService(
            backend=InMemoryKeychainBackend(),
            capability_gate=_allow_secrets,
        )
        with pytest.raises(ValueError):
            service.set("dev.alec.keys", bad_key, "secret-value")

    def test_non_string_secret_value_rejected_without_leaking_value(self) -> None:
        service = AppSecretsService(
            backend=InMemoryKeychainBackend(),
            capability_gate=_allow_secrets,
        )
        sensitive_obj = {"password": "do-not-leak-this-secret-999"}
        with pytest.raises(TypeError) as exc_info:
            service.set("dev.alec.types", "k", sensitive_obj)  # type: ignore[arg-type]
        assert "do-not-leak-this-secret-999" not in str(exc_info.value)

    def test_concurrent_in_memory_backend_operations(self) -> None:
        backend = InMemoryKeychainBackend()
        service = AppSecretsService(backend=backend, capability_gate=_allow_secrets)
        app_id = "dev.alec.concurrent_secrets"

        def worker(idx: int) -> None:
            service.set(app_id, f"item/{idx}", f"secret-{idx}")
            assert service.get(app_id, f"item/{idx}") == f"secret-{idx}"

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(32)))

        assert len(service.list_keys(app_id, prefix="item/")) == 32


class TestCapabilityGatingAndDispatch:
    def test_fail_closed_when_no_gate_and_no_grants(self) -> None:
        backend = InMemoryKeychainBackend()
        service = AppSecretsService(backend=backend)
        with pytest.raises(SecretsPermissionDeniedError) as exc_info:
            service.set("dev.alec.ungranted", "k", "secret-val")

        err = exc_info.value
        assert isinstance(err, PermissionError)
        assert err.status == "DENIED"
        assert err.capability == SECRETS_CAPABILITY
        assert err.to_result().status == "DENIED"
        assert backend.list_keys(keychain_service_name("dev.alec.ungranted")) == []

    def test_capability_gate_denial_blocks_all_operations_without_touching_backend(self) -> None:
        audit_events: list[dict[str, object]] = []
        backend = InMemoryKeychainBackend()
        app_id = "dev.alec.denied"
        backend.set_secret(keychain_service_name(app_id), "existing", "super-secret")

        service = AppSecretsService(
            backend=backend,
            capability_gate=_deny_all,
            audit_logger=audit_events.append,
        )
        ops = [
            lambda: service.get(app_id, "existing"),
            lambda: service.exists(app_id, "existing"),
            lambda: service.set(app_id, "new", "new-secret-value"),
            lambda: service.delete(app_id, "existing"),
            lambda: service.list_keys(app_id),
        ]
        for fn in ops:
            with pytest.raises(SecretsPermissionDeniedError):
                fn()

        # Backend untouched
        assert backend.get_secret(keychain_service_name(app_id), "existing") == "super-secret"
        assert backend.get_secret(keychain_service_name(app_id), "new") is None
        assert len(audit_events) == len(ops)
        assert all(ev["status"] == "DENIED" for ev in audit_events)
        assert all(ev["capability"] == SECRETS_CAPABILITY for ev in audit_events)
        assert all(ev["app_id"] == app_id for ev in audit_events)
        serialized = json.dumps(audit_events)
        assert "super-secret" not in serialized
        assert "new-secret-value" not in serialized

    def test_defense_in_depth_requires_both_grants_and_gate(self) -> None:
        revoked = False

        def dynamic_gate(_app_id: str, cap: str) -> bool:
            return cap == SECRETS_CAPABILITY and not revoked

        service = AppSecretsService(
            backend=InMemoryKeychainBackend(),
            capability_gate=dynamic_gate,
        )
        app_id = "dev.alec.dynamic_secrets"

        with pytest.raises(SecretsPermissionDeniedError):
            service.set(app_id, "k", "v", granted_capabilities={"storage.app"})

        service.set(app_id, "k", "v", granted_capabilities={SECRETS_CAPABILITY})
        assert service.get(app_id, "k", granted_capabilities={SECRETS_CAPABILITY}) == "v"

        revoked = True
        with pytest.raises(SecretsPermissionDeniedError):
            service.get(app_id, "k", granted_capabilities={SECRETS_CAPABILITY})

    def test_dispatch_enforces_denied_before_param_validation_and_handles_crud(self) -> None:
        service = AppSecretsService(backend=InMemoryKeychainBackend())
        app_id = "dev.alec.rpc_secrets"

        # Fail-closed DENIED must precede parameter validation on every method
        malformed_calls = [
            ("secrets.get", {"key": ""}),
            ("secrets.set", {"key": "tok"}),  # missing 'value'
            ("secrets.set", {"key": "", "value": 12345}),
            ("secrets.delete", {}),  # missing 'key'
            ("secrets.list_keys", {"prefix": 999}),
            ("secrets.unknown_op", {}),
        ]
        for method, params in malformed_calls:
            res = service.dispatch(app_id, method, params, granted_capabilities=set())
            assert isinstance(res, SecretsResult)
            assert res.status == "DENIED", f"expected DENIED for {method}"
            assert res.capability == SECRETS_CAPABILITY
            assert res.value is None
            assert res.to_dict()["status"] == "DENIED"

        grants = {SECRETS_CAPABILITY}

        missing = service.dispatch(app_id, "secrets.get", {"key": "api"}, granted_capabilities=grants)
        assert missing.status == "NOT_FOUND"
        assert missing.value is None

        set_res = service.dispatch(
            app_id,
            "secrets.set",
            {"key": "api", "value": "top-secret-api-key"},
            granted_capabilities=grants,
        )
        assert set_res.status == "OK"
        assert set_res.value == {"key": "api"}
        # Never echo secret values in set result
        assert "top-secret-api-key" not in json.dumps(set_res.to_dict())

        get_res = service.dispatch(app_id, "secrets.get", {"key": "api"}, granted_capabilities=grants)
        assert get_res.status == "OK"
        assert get_res.value == "top-secret-api-key"

        list_res = service.dispatch(app_id, "secrets.list_keys", {}, granted_capabilities=grants)
        assert list_res.status == "OK"
        assert list_res.value == {"keys": ["api"]}
        assert "top-secret-api-key" not in json.dumps(list_res.to_dict())

        del_res = service.dispatch(app_id, "secrets.delete", {"key": "api"}, granted_capabilities=grants)
        assert del_res.status == "OK"
        assert del_res.value == {"deleted": True}

        # When granted, missing required params return structured ERROR
        bad_set = service.dispatch(app_id, "secrets.set", {"key": "api"}, granted_capabilities=grants)
        assert bad_set.status == "ERROR"
        assert bad_set.error is not None

        bad_op = service.dispatch(app_id, "secrets.unknown_op", {}, granted_capabilities=grants)
        assert bad_op.status == "ERROR"

    def test_app_scoped_secrets_facade(self) -> None:
        service = AppSecretsService(backend=InMemoryKeychainBackend())
        scoped = service.for_app("dev.alec.scoped", granted_capabilities={SECRETS_CAPABILITY})
        assert isinstance(scoped, AppScopedSecrets)
        assert scoped.app_id == "dev.alec.scoped"
        assert scoped.service_name == keychain_service_name("dev.alec.scoped")

        scoped.set("k1", "v1")
        assert scoped.get("k1") == "v1"
        assert scoped.exists("k1") is True
        assert scoped.list_keys() == ["k1"]
        assert scoped.dispatch("secrets.get", {"key": "k1"}).value == "v1"
        assert scoped.delete("k1") is True

        denied_scoped = service.for_app("dev.alec.scoped", granted_capabilities=set())
        with pytest.raises(SecretsPermissionDeniedError):
            denied_scoped.get("k1")
        assert denied_scoped.dispatch("secrets.get", {"key": "k1"}).status == "DENIED"


class TestAuditLoggingZeroSecretLeaks:
    def test_audit_sinks_log_metadata_and_never_leak_secret_values(self, tmp_path: Path) -> None:
        sqlite_sink = SQLiteAuditSink(tmp_path / "audit.db")
        jsonl_sink = JsonlAuditSink(tmp_path / "audit.jsonl")
        entries: list[dict[str, object]] = []

        def combined_audit(entry: dict[str, object]) -> None:
            entries.append(entry)
            sqlite_sink.log(entry)
            jsonl_sink.log(entry)

        secret_one = "sk-live-SUPER-SECRET-TOKEN-1111"
        secret_two = "ghp_ANOTHER_SECRET_VALUE_2222"

        try:
            service = AppSecretsService(
                backend=InMemoryKeychainBackend(),
                capability_gate=_allow_secrets,
                audit_logger=combined_audit,
            )
            app_id = "dev.alec.audit_secrets"
            service.set(app_id, "openai_key", secret_one)
            assert service.get(app_id, "openai_key") == secret_one
            assert service.exists(app_id, "openai_key") is True
            assert service.list_keys(app_id) == ["openai_key"]
            assert service.delete(app_id, "openai_key") is True
            assert service.get(app_id, "openai_key") is None

            # Also test denied set never leaks attempted secret value
            with pytest.raises(SecretsPermissionDeniedError):
                service.set(app_id, "github_key", secret_two, granted_capabilities=set())

            assert sqlite_sink.summarize()["total"] == 7
            assert jsonl_sink.summarize()["total"] == 7

            raw_jsonl = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
            raw_entries = json.dumps(entries)
            for secret in (secret_one, secret_two):
                assert secret not in raw_jsonl
                assert secret not in raw_entries

            actions = [e["action"] for e in entries]
            assert actions == [
                "secrets.set",
                "secrets.get",
                "secrets.exists",
                "secrets.list_keys",
                "secrets.delete",
                "secrets.get",
                "secrets.set",
            ]
            assert entries[5]["status"] == "NOT_FOUND"
            assert entries[6]["status"] == "DENIED"
        finally:
            sqlite_sink.close()


class TestMacOSKeychainBackend:
    def test_non_macos_platform_raises_keychain_unavailable(self) -> None:
        backend = MacOSKeychainBackend(platform_name="linux")
        with pytest.raises(KeychainUnavailableError):
            backend.get_secret("com.luvatrix.app.test--000000000000", "k")

    def test_cli_mode_never_passes_secrets_on_argv_and_uses_stdin(self) -> None:
        invocations: list[tuple[list[str], str]] = []
        store: dict[tuple[str, str], str] = {}

        def fake_runner(argv: list[str], *, input: str) -> subprocess.CompletedProcess[str]:
            invocations.append((list(argv), input))
            line = input.strip()
            if line.startswith("add-generic-password"):
                # Parse -s, -a, and -X or -w
                assert "-U" in line
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if line.startswith("find-generic-password"):
                return subprocess.CompletedProcess(argv, 0, stdout="  spaced-secret  \n", stderr="")
            if line.startswith("delete-generic-password"):
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if line.startswith("dump-keychain"):
                assert "-d" not in line
                dump_out = textwrap.dedent(
                    """\
                    keychain: "/Users/test/Library/Keychains/login.keychain-db"
                    class: "genp"
                    attributes:
                        "acct"<blob>="oauth/google"
                        "svce"<blob>="com.luvatrix.app.alpha--111111111111"
                    class: "genp"
                    attributes:
                        "acct"<blob>=0x6170695F6B6579  "api_key"
                        "svce"<blob>="com.luvatrix.app.alpha--111111111111"
                    class: "genp"
                    attributes:
                        "acct"<blob>="other_app_key"
                        "svce"<blob>="com.luvatrix.app.beta--222222222222"
                    class: "inet"
                    attributes:
                        "acct"<blob>="ignored_inet"
                        "svce"<blob>="com.luvatrix.app.alpha--111111111111"
                    """
                )
                return subprocess.CompletedProcess(argv, 0, stdout=dump_out, stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unexpected")

        backend = MacOSKeychainBackend(
            mode="cli",
            runner=fake_runner,
            platform_name="darwin",
        )
        svc = "com.luvatrix.app.alpha--111111111111"
        secret_value = "ultra-secret-value-never-in-argv!"

        backend.set_secret(svc, "my-key", secret_value)
        backend.set_secret(svc, "empty-key", "")
        assert backend.get_secret(svc, "my-key") == "  spaced-secret  "
        assert backend.delete_secret(svc, "my-key") is True
        assert backend.list_keys(svc) == ["api_key", "oauth/google"]
        assert backend.list_keys(svc, prefix="oauth/") == ["oauth/google"]

        # Every invocation MUST use ["/usr/bin/security", "-i"] with ZERO secret values in argv
        assert len(invocations) == 6
        for argv, stdin_data in invocations:
            assert argv == ["/usr/bin/security", "-i"]
            assert all(secret_value not in arg for arg in argv)
        # First set used hex encoding (-X) on stdin
        assert f"-X {secret_value.encode('utf-8').hex()}" in invocations[0][1]
        assert secret_value not in invocations[0][1]
        # Empty secret used -w "" on stdin
        assert '-w ""' in invocations[1][1]

    def test_cli_mode_handles_not_found_and_scrubs_errors(self) -> None:
        secret_value = "top-secret-password-do-not-expose"

        def not_found_runner(argv: list[str], *, input: str) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(argv, 44, stdout="", stderr="item not found")

        backend_nf = MacOSKeychainBackend(mode="cli", runner=not_found_runner, platform_name="darwin")
        assert backend_nf.get_secret("com.luvatrix.app.x--000000000000", "missing") is None
        assert backend_nf.delete_secret("com.luvatrix.app.x--000000000000", "missing") is False

        def failing_runner(argv: list[str], *, input: str) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                argv,
                50,
                stdout=f"leaked stdout {secret_value}",
                stderr=f"leaked stderr {secret_value}",
            )

        backend_err = MacOSKeychainBackend(mode="cli", runner=failing_runner, platform_name="darwin")
        with pytest.raises(KeychainBackendError) as exc_info:
            backend_err.set_secret("com.luvatrix.app.x--000000000000", "k", secret_value)
        assert secret_value not in str(exc_info.value)
        assert "leaked stdout" not in str(exc_info.value)
        assert "leaked stderr" not in str(exc_info.value)

        def missing_binary_runner(argv: list[str], *, input: str) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError(f"missing binary with {secret_value}")

        backend_missing = MacOSKeychainBackend(
            mode="cli",
            runner=missing_binary_runner,
            platform_name="darwin",
        )
        with pytest.raises(KeychainUnavailableError) as exc_missing:
            backend_missing.set_secret("com.luvatrix.app.x--000000000000", "k", secret_value)
        assert secret_value not in str(exc_missing.value)

        # Verify AppSecretsService records ERROR audit without leaking secret value
        audit_events: list[dict[str, object]] = []
        service = AppSecretsService(
            backend=backend_err,
            capability_gate=_allow_secrets,
            audit_logger=audit_events.append,
        )
        res = service.dispatch(
            "dev.alec.err_audit",
            "secrets.set",
            {"key": "k", "value": secret_value},
        )
        assert res.status == "ERROR"
        assert secret_value not in (res.error or "")
        assert len(audit_events) == 1
        assert audit_events[0]["status"] == "ERROR"
        assert secret_value not in json.dumps(audit_events)

    def test_security_framework_mode_crud_and_attributes_only_list(self) -> None:
        class FakeSecurityFramework:
            kSecClass = "class"
            kSecClassGenericPassword = "genp"
            kSecAttrService = "svce"
            kSecAttrAccount = "acct"
            kSecValueData = "v_Data"
            kSecReturnData = "r_Data"
            kSecReturnAttributes = "r_Attributes"
            kSecMatchLimit = "m_Limit"
            kSecMatchLimitOne = "m_LimitOne"
            kSecMatchLimitAll = "m_LimitAll"
            errSecSuccess = 0
            errSecItemNotFound = -25300
            errSecDuplicateItem = -25299

            def __init__(self) -> None:
                self.items: dict[tuple[str, str], bytes] = {}
                self.last_queries: list[dict[str, object]] = []

            def SecItemAdd(self, query: dict[str, object], _result: object):
                self.last_queries.append(dict(query))
                key = (str(query[self.kSecAttrService]), str(query[self.kSecAttrAccount]))
                if key in self.items:
                    return (self.errSecDuplicateItem, None)
                self.items[key] = bytes(query[self.kSecValueData])  # type: ignore[arg-type]
                return (self.errSecSuccess, None)

            def SecItemUpdate(self, query: dict[str, object], attrs: dict[str, object]):
                self.last_queries.append(dict(query))
                key = (str(query[self.kSecAttrService]), str(query[self.kSecAttrAccount]))
                if key not in self.items:
                    return self.errSecItemNotFound
                self.items[key] = bytes(attrs[self.kSecValueData])  # type: ignore[arg-type]
                return self.errSecSuccess

            def SecItemCopyMatching(self, query: dict[str, object], _result: object):
                self.last_queries.append(dict(query))
                svc = str(query[self.kSecAttrService])
                if query.get(self.kSecReturnAttributes):
                    assert self.kSecReturnData not in query
                    matches = [
                        {self.kSecAttrService: s, self.kSecAttrAccount: a}
                        for (s, a) in self.items
                        if s == svc
                    ]
                    if not matches:
                        return (self.errSecItemNotFound, None)
                    return (self.errSecSuccess, matches)
                acct = str(query[self.kSecAttrAccount])
                data = self.items.get((svc, acct))
                if data is None:
                    return (self.errSecItemNotFound, None)
                return (self.errSecSuccess, data)

            def SecItemDelete(self, query: dict[str, object]):
                self.last_queries.append(dict(query))
                key = (str(query[self.kSecAttrService]), str(query[self.kSecAttrAccount]))
                if key not in self.items:
                    return self.errSecItemNotFound
                del self.items[key]
                return self.errSecSuccess

        fake_sec = FakeSecurityFramework()
        backend = MacOSKeychainBackend(
            mode="framework",
            security_framework=fake_sec,
            platform_name="darwin",
        )
        svc = "com.luvatrix.app.demo--abcdef012345"

        assert backend.get_secret(svc, "token") is None
        backend.set_secret(svc, "token", "initial-secret")
        assert backend.get_secret(svc, "token") == "initial-secret"
        # Update path on duplicate
        backend.set_secret(svc, "token", "rotated-secret")
        assert backend.get_secret(svc, "token") == "rotated-secret"
        backend.set_secret(svc, "other", "other-secret")
        assert backend.list_keys(svc) == ["other", "token"]
        assert backend.list_keys(svc, prefix="tok") == ["token"]
        assert backend.delete_secret(svc, "token") is True
        assert backend.delete_secret(svc, "token") is False
        assert backend.get_secret(svc, "token") is None


class TestLazyImportIsolation:
    def _probe_modules(self, snippet: str) -> list[str]:
        script = textwrap.dedent(
            f"""
            import json
            import sys
            {snippet}
            print(json.dumps(sorted(sys.modules)))
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPOSITORY_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(proc.stdout)

    def test_keychain_module_loads_zero_pyobjc_or_macos_frameworks(self) -> None:
        modules = self._probe_modules(
            "import luvatrix_core.platform.macos.keychain as kc; "
            "kc.MacOSKeychainBackend(); "
            "kc.AppSecretsService(backend=kc.InMemoryKeychainBackend())"
        )
        forbidden = (
            "objc",
            "Security",
            "Cocoa",
            "AppKit",
            "Foundation",
            "Quartz",
            "Metal",
            "CoreFoundation",
            "WebKit",
            "torch",
            "numpy",
            "PIL",
        )
        loaded = [
            prefix
            for prefix in forbidden
            if any(m == prefix or m.startswith(f"{prefix}.") for m in modules)
        ]
        assert loaded == [], f"unexpected eager imports: {loaded}"

    def test_auth_import_does_not_eagerly_load_keychain_or_pyobjc(self) -> None:
        modules = self._probe_modules("from luvatrix.auth import SecureTokenStore")
        forbidden = (
            "luvatrix_core.platform.macos.keychain",
            "objc",
            "Security",
            "Cocoa",
            "AppKit",
            "Foundation",
            "torch",
        )
        loaded = [
            prefix
            for prefix in forbidden
            if any(m == prefix or m.startswith(f"{prefix}.") for m in modules)
        ]
        assert loaded == [], f"unexpected eager imports: {loaded}"


class TestSecureTokenStoreIntegration:
    def test_secure_token_store_with_app_scoped_secrets_and_oauth_client(self) -> None:
        backend = InMemoryKeychainBackend()
        audit_events: list[dict[str, object]] = []
        service = AppSecretsService(
            backend=backend,
            capability_gate=_allow_secrets,
            audit_logger=audit_events.append,
        )
        scoped_a = service.for_app("com.example.App", granted_capabilities={SECRETS_CAPABILITY})
        scoped_b = service.for_app("com.example.app", granted_capabilities={SECRETS_CAPABILITY})

        store_a = SecureTokenStore(secrets=scoped_a, key="google-account")
        store_b = SecureTokenStore.from_secrets(scoped_b, key="google-account")

        token = GoogleOAuthToken(
            access_token="access-secret-123",
            token_type="Bearer",
            expires_at=5000.0,
            refresh_token="refresh-secret-456",
            scope="openid email",
        )
        store_a.save(token)

        # Case-distinct app cannot see store_a's token
        assert store_b.load() is None
        assert store_a.load() == token

        # Works directly inside GoogleOAuthClient
        client = GoogleOAuthClient(
            GoogleOAuthConfig("client-id", "com.example.app:/callback", ("openid", "email")),
            token_store=store_a,
            clock=lambda: 100.0,
        )
        assert client.current_token() == token

        store_a.clear()
        assert store_a.load() is None

        # Audit logs never contain tokens
        serialized = json.dumps(audit_events)
        assert "access-secret-123" not in serialized
        assert "refresh-secret-456" not in serialized

    def test_secure_token_store_from_keychain_round_trip_and_fail_closed(self) -> None:
        backend = InMemoryKeychainBackend()
        audit_events: list[dict[str, object]] = []

        # Fail-closed when neither gate nor granted_capabilities is supplied
        ungranted_store = SecureTokenStore.from_keychain(
            app_id="dev.alec.calendar",
            key="google-account",
            backend=backend,
            audit_logger=audit_events.append,
        )
        with pytest.raises(SecretsPermissionDeniedError):
            ungranted_store.load()

        # Granted store round-trips cleanly on Linux/headless using InMemoryKeychainBackend
        revoked = False

        def dynamic_gate(_app_id: str, cap: str) -> bool:
            return cap == SECRETS_CAPABILITY and not revoked

        store = SecureTokenStore.from_keychain(
            app_id="dev.alec.calendar",
            key="google-account",
            backend=backend,
            capability_gate=dynamic_gate,
            granted_capabilities={SECRETS_CAPABILITY},
            audit_logger=audit_events.append,
        )
        token = GoogleOAuthToken("ya29.secret-access", "Bearer", 9999.0, "1//secret-refresh", "openid")
        store.save(token)
        assert store.load() == token

        # Revoking the capability gate immediately denies further reads/writes/clears
        revoked = True
        with pytest.raises(SecretsPermissionDeniedError):
            store.load()
        with pytest.raises(SecretsPermissionDeniedError):
            store.save(token)
        with pytest.raises(SecretsPermissionDeniedError):
            store.clear()

        revoked = False
        store.clear()
        assert store.load() is None

        serialized = json.dumps(audit_events)
        assert "ya29.secret-access" not in serialized
        assert "1//secret-refresh" not in serialized

    def test_secure_token_store_rejects_ambiguous_or_incomplete_configuration(self) -> None:
        backend = InMemoryKeychainBackend()
        scoped = AppSecretsService(
            backend=backend,
            capability_gate=_allow_secrets,
        ).for_app("dev.alec.badcfg")

        with pytest.raises(ValueError):
            SecureTokenStore(key="google-account")

        with pytest.raises(ValueError):
            SecureTokenStore(
                secrets=scoped,
                read_secret=lambda _k: None,
                write_secret=lambda _k, _v: None,
                delete_secret=lambda _k: None,
                key="google-account",
            )

        with pytest.raises(ValueError):
            SecureTokenStore(
                read_secret=lambda _k: None,
                key="google-account",
            )

    def test_secure_token_store_corrupted_secret_raises_google_auth_error(self) -> None:
        backend = InMemoryKeychainBackend()
        service = AppSecretsService(backend=backend, capability_gate=_allow_secrets)
        scoped = service.for_app("dev.alec.corrupt")
        scoped.set("google-account", "{not-json")

        store = SecureTokenStore(secrets=scoped, key="google-account")
        with pytest.raises(GoogleAuthError, match="invalid"):
            store.load()
