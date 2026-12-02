from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from typing import Any, Mapping

from luvatrix_core.core.ai_providers import (
    AI_SAMPLE_CAPABILITY,
    HOST_BYOK_SERVICE_PREFIX,
    AiProviderConfigError,
    AiProviderInfo,
    AiProviderRegistry,
    AiProviderTransportError,
    AiProviderUnavailableError,
    AiProviderValidationError,
    AiSampleRequest,
    AiSampleResponse,
    AnthropicByokAdapter,
    CursorNativeSamplingAdapter,
    HostByokKeyStore,
    HttpJsonResponse,
    LmStudioLocalAdapter,
    OllamaLocalAdapter,
    OpenAiByokAdapter,
    OpenRouterByokAdapter,
    create_default_ai_provider_registry,
    host_byok_service_name,
    validate_https_endpoint,
    validate_loopback_url,
)
from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.core.capability_policy import (
    PermissionStore,
    PolicyCapabilityDecider,
)
from luvatrix_core.core.host_broker import (
    OUTBOUND_AI_RPC_METHODS,
    AiAppPolicy,
    AiCapabilityDeniedError,
    AiProviderExecutionError,
    AiProviderNotAllowedError,
    AiProviderUnavailableBrokerError,
    AiRateLimitExceededError,
    AiValidationError,
    HostBrokerContext,
    OutboundAiBroker,
    register_ai_sample_rpcs,
)
from luvatrix_core.core.process_ipc import (
    IPC_PROTOCOL_V3,
    AssetStore,
    RpcContext as IpcRpcContext,
    RpcDispatcher,
    RpcRequest as IpcRpcRequest,
    attach_rpc_registry,
    validate_envelope,
)
from luvatrix_core.core.rpc_registry import (
    RPC_ERROR_CAPABILITY_DENIED,
    RPC_ERROR_INTERNAL,
    RPC_ERROR_INVALID_PARAMS,
    RpcHandlerRegistry,
)
from luvatrix_core.platform.macos.keychain import (
    AppSecretsService,
    InMemoryKeychainBackend,
    MacOSKeychainBackend,
)


ANTHROPIC_KEY = "sk-ant-api03-super-secret-anthropic-key-987654"
OPENAI_KEY = "sk-proj-super-secret-openai-key-123456"
OPENROUTER_KEY = "sk-or-v1-super-secret-openrouter-key-556677"


class SpyKeychainBackend(InMemoryKeychainBackend):
    """InMemoryKeychainBackend that records all calls to prove zero-lookup on denial."""

    def __init__(self) -> None:
        super().__init__()
        self.get_calls: list[tuple[str, str]] = []
        self.set_calls: list[tuple[str, str]] = []
        self.delete_calls: list[tuple[str, str]] = []

    def get_secret(self, service: str, key: str) -> str | None:
        self.get_calls.append((service, key))
        return super().get_secret(service, key)

    def set_secret(self, service: str, key: str, value: str) -> None:
        self.set_calls.append((service, key))
        super().set_secret(service, key, value)

    def delete_secret(self, service: str, key: str) -> bool:
        self.delete_calls.append((service, key))
        return super().delete_secret(service, key)


class FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class HostByokKeyStoreIsolationTests(unittest.TestCase):
    def test_host_byok_namespace_is_strictly_isolated_from_app_secrets(self) -> None:
        shared_backend = InMemoryKeychainBackend()
        key_store = HostByokKeyStore(backend=shared_backend)
        app_secrets = AppSecretsService(
            backend=shared_backend,
            capability_gate=lambda _app_id, cap: cap == "secrets.app",
        )

        # Store host BYOK keys under com.luvatrix.host.byok.<provider>.
        key_store.set_key("anthropic", ANTHROPIC_KEY)
        key_store.set_key("openai", OPENAI_KEY)

        self.assertEqual(host_byok_service_name("anthropic"), f"{HOST_BYOK_SERVICE_PREFIX}anthropic")
        self.assertEqual(key_store.service_name("openai"), "com.luvatrix.host.byok.openai")
        self.assertFalse(key_store.service_name("anthropic").startswith("com.luvatrix.app."))

        self.assertTrue(key_store.has_key("anthropic"))
        self.assertEqual(key_store.get_key("anthropic"), ANTHROPIC_KEY)
        self.assertFalse(key_store.has_key("openrouter"))
        self.assertEqual(
            key_store.list_configured_providers(["anthropic", "openai", "openrouter"]),
            ["anthropic", "openai"],
        )

        # Sandboxed apps using secrets.get / secrets.list_keys can NEVER read host BYOK keys,
        # even if they craft adversarial app_ids matching the provider or host namespace.
        for candidate_app_id in (
            "anthropic",
            "openai",
            "host.byok.anthropic",
            "com.luvatrix.host.byok.anthropic",
            "dev.alec.app",
        ):
            self.assertIsNone(app_secrets.get(candidate_app_id, "api_key"))
            self.assertEqual(app_secrets.list_keys(candidate_app_id), [])
            dispatch_res = app_secrets.dispatch(
                candidate_app_id,
                "secrets.get",
                {"key": "api_key"},
            )
            self.assertEqual(dispatch_res.status, "NOT_FOUND")
            self.assertIsNone(dispatch_res.value)

        # App writing its own "api_key" never overwrites or collides with host BYOK key.
        app_secrets.set("anthropic", "api_key", "app-owned-value")
        self.assertEqual(key_store.get_key("anthropic"), ANTHROPIC_KEY)
        self.assertEqual(app_secrets.get("anthropic", "api_key"), "app-owned-value")

        # Key store repr never exposes stored keys.
        rendered = repr(key_store)
        self.assertNotIn(ANTHROPIC_KEY, rendered)
        self.assertNotIn(OPENAI_KEY, rendered)

        # Delete removes host key without touching app secrets.
        self.assertTrue(key_store.delete_key("anthropic"))
        self.assertFalse(key_store.delete_key("anthropic"))
        self.assertFalse(key_store.has_key("anthropic"))
        self.assertEqual(app_secrets.get("anthropic", "api_key"), "app-owned-value")

    def test_host_byok_rejects_invalid_provider_ids_and_keys(self) -> None:
        key_store = HostByokKeyStore(backend=InMemoryKeychainBackend())
        for bad_provider in ("", "   ", "../anthropic", "bad provider", "a/b", "app\x00id"):
            with self.assertRaises(AiProviderConfigError):
                host_byok_service_name(bad_provider)
            with self.assertRaises(AiProviderConfigError):
                key_store.set_key(bad_provider, "valid-key-1234")

        for bad_key in ("", "   ", "bad\nkey", "bad\x00key"):
            with self.assertRaises(AiProviderValidationError):
                key_store.set_key("anthropic", bad_key)

    def test_host_byok_works_with_macos_keychain_cli_backend_without_argv_leaks(self) -> None:
        recorded_argv: list[list[str]] = []
        stored: dict[tuple[str, str], str] = {}

        def _fake_runner(argv: list[str], *, input: str) -> subprocess.CompletedProcess[str]:
            recorded_argv.append(list(argv))
            cmd = input.strip()
            if cmd.startswith("add-generic-password"):
                stored[("com.luvatrix.host.byok.anthropic", "api_key")] = ANTHROPIC_KEY
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if cmd.startswith("find-generic-password"):
                val = stored.get(("com.luvatrix.host.byok.anthropic", "api_key"))
                if val is None:
                    return subprocess.CompletedProcess(argv, 44, stdout="", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout=f"{val}\n", stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="unsupported")

        backend = MacOSKeychainBackend(mode="cli", runner=_fake_runner, platform_name="darwin")
        key_store = HostByokKeyStore(backend=backend)
        key_store.set_key("anthropic", ANTHROPIC_KEY)
        self.assertEqual(key_store.get_key("anthropic"), ANTHROPIC_KEY)
        for argv in recorded_argv:
            self.assertNotIn(ANTHROPIC_KEY, " ".join(argv))


class EndpointValidationSecurityTests(unittest.TestCase):
    def test_cloud_byok_endpoints_require_https_and_reject_unsafe_urls(self) -> None:
        self.assertEqual(
            validate_https_endpoint("https://api.anthropic.com/v1/messages"),
            "https://api.anthropic.com/v1/messages",
        )
        bad_cloud_urls = [
            "http://api.openai.com/v1/chat/completions",
            "http://127.0.0.1:8080/v1/chat/completions",
            "file:///etc/passwd",
            "ftp://api.anthropic.com/v1/messages",
            "javascript:alert(1)",
            "https://user:pass@api.openai.com/v1/chat/completions",
            "https:///missing-host",
            "https://api.openai.com/v1\nHeader: evil",
            "",
        ]
        for url in bad_cloud_urls:
            with self.subTest(url=url):
                with self.assertRaises(AiProviderConfigError):
                    validate_https_endpoint(url)

        key_store = HostByokKeyStore(backend=InMemoryKeychainBackend())
        with self.assertRaises(AiProviderConfigError):
            AnthropicByokAdapter(key_store=key_store, endpoint="http://api.anthropic.com/v1/messages")
        with self.assertRaises(AiProviderConfigError):
            OpenAiByokAdapter(key_store=key_store, endpoint="http://api.openai.com/v1/chat/completions")
        with self.assertRaises(AiProviderConfigError):
            OpenRouterByokAdapter(key_store=key_store, endpoint="file:///etc/passwd")

    def test_local_adapters_enforce_loopback_only_and_block_ssrf(self) -> None:
        for ok_url in (
            "http://127.0.0.1:11434",
            "http://localhost:11434",
            "http://[::1]:1234",
            "https://127.0.0.1:11434",
            "https://localhost:1234",
        ):
            with self.subTest(ok_url=ok_url):
                self.assertEqual(validate_loopback_url(ok_url), ok_url)

        ssrf_urls = [
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1:11434",
            "http://192.168.1.10:1234",
            "http://0.0.0.0:11434",
            "http://[::]:11434",
            "http://example.com:11434",
            "http://localhost.evil.com:11434",
            "http://127.0.0.1.nip.io:11434",
            "http://127.0.0.1@evil.com:11434",
            "http://user:pass@127.0.0.1:11434",
            "file:///etc/passwd",
            "ftp://127.0.0.1:11434",
            "http://[::ffff:169.254.169.254]:80",
            "",
        ]
        for bad_url in ssrf_urls:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(AiProviderConfigError):
                    validate_loopback_url(bad_url)
                with self.assertRaises(AiProviderConfigError):
                    OllamaLocalAdapter(base_url=bad_url)
                with self.assertRaises(AiProviderConfigError):
                    LmStudioLocalAdapter(base_url=bad_url)


class ProviderAdaptersAndRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = SpyKeychainBackend()
        self.key_store = HostByokKeyStore(backend=self.backend)
        self.key_store.set_key("anthropic", ANTHROPIC_KEY)
        self.key_store.set_key("openai", OPENAI_KEY)
        self.key_store.set_key("openrouter", OPENROUTER_KEY)

    def test_anthropic_byok_adapter_formats_request_and_parses_response(self) -> None:
        captured: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

        def _http_post(
            url: str,
            headers: Mapping[str, str],
            payload: Mapping[str, Any],
            timeout_s: float,
        ) -> HttpJsonResponse:
            captured.append((url, dict(headers), dict(payload), timeout_s))
            return HttpJsonResponse(
                status_code=200,
                body={
                    "model": "claude-3-5-sonnet-20241022",
                    "content": [
                        {"type": "text", "text": "Hello from "},
                        {"type": "text", "text": "Anthropic!"},
                    ],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 12, "output_tokens": 5},
                },
            )

        adapter = AnthropicByokAdapter(key_store=self.key_store, http_post=_http_post)
        self.assertTrue(adapter.is_available())
        self.assertNotIn(ANTHROPIC_KEY, json.dumps(adapter.info().to_dict()))

        req = AiSampleRequest(
            prompt="Say hi",
            system="Be concise",
            max_tokens=128,
            temperature=0.2,
            model="claude-3-5-sonnet-20241022",
        )
        resp = adapter.sample(req, timeout_s=15.0)
        self.assertEqual(resp.provider, "anthropic")
        self.assertEqual(resp.model, "claude-3-5-sonnet-20241022")
        self.assertEqual(resp.text, "Hello from Anthropic!")
        self.assertEqual(resp.finish_reason, "end_turn")
        self.assertEqual(resp.usage, {"input_tokens": 12, "output_tokens": 5, "total_tokens": 17})

        self.assertEqual(len(captured), 1)
        url, headers, payload, timeout_s = captured[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers["x-api-key"], ANTHROPIC_KEY)
        self.assertIn("anthropic-version", headers)
        self.assertEqual(payload["system"], "Be concise")
        self.assertEqual(payload["max_tokens"], 128)
        self.assertEqual(payload["temperature"], 0.2)
        self.assertEqual(payload["messages"], [{"role": "user", "content": "Say hi"}])
        self.assertEqual(timeout_s, 15.0)

    def test_openai_and_openrouter_byok_adapters(self) -> None:
        calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []

        def _http_post(
            url: str,
            headers: Mapping[str, str],
            payload: Mapping[str, Any],
            timeout_s: float,
        ) -> dict[str, Any]:
            _ = timeout_s
            calls.append((url, dict(headers), dict(payload)))
            return {
                "model": payload["model"],
                "choices": [
                    {
                        "message": {"role": "assistant", "content": f"reply from {url}"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            }

        openai_adapter = OpenAiByokAdapter(key_store=self.key_store, http_post=_http_post)
        openrouter_adapter = OpenRouterByokAdapter(
            key_store=self.key_store,
            http_post=_http_post,
            http_referer="https://luvatrix.dev",
            app_title="Luvatrix",
        )

        req = AiSampleRequest(
            messages=[{"role": "user", "content": "ping"}],
            system="sys prompt",
            max_tokens=64,
        )
        oai_resp = openai_adapter.sample(req)
        self.assertEqual(oai_resp.provider, "openai")
        self.assertEqual(oai_resp.finish_reason, "stop")
        self.assertEqual(oai_resp.usage, {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14})
        self.assertEqual(calls[0][1]["Authorization"], f"Bearer {OPENAI_KEY}")
        self.assertEqual(calls[0][2]["messages"][0], {"role": "system", "content": "sys prompt"})

        or_resp = openrouter_adapter.sample(req)
        self.assertEqual(or_resp.provider, "openrouter")
        self.assertEqual(calls[1][0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(calls[1][1]["Authorization"], f"Bearer {OPENROUTER_KEY}")
        self.assertEqual(calls[1][1]["HTTP-Referer"], "https://luvatrix.dev")
        self.assertEqual(calls[1][1]["X-Title"], "Luvatrix")

        # Missing BYOK key raises AiProviderUnavailableError before hitting HTTP transport.
        self.key_store.delete_key("openai")
        self.assertFalse(openai_adapter.is_available())
        with self.assertRaises(AiProviderUnavailableError):
            openai_adapter.sample(req)
        self.assertEqual(len(calls), 2)

    def test_ollama_and_lmstudio_local_adapters(self) -> None:
        seen: list[tuple[str, dict[str, Any]]] = []

        def _http_post(
            url: str,
            headers: Mapping[str, str],
            payload: Mapping[str, Any],
            timeout_s: float,
        ) -> HttpJsonResponse:
            _ = (headers, timeout_s)
            seen.append((url, dict(payload)))
            if url.endswith("/api/chat"):
                return HttpJsonResponse(
                    status_code=200,
                    body={
                        "model": "llama3.2",
                        "message": {"role": "assistant", "content": "local ollama reply"},
                        "done": True,
                        "done_reason": "stop",
                        "prompt_eval_count": 8,
                        "eval_count": 3,
                    },
                )
            return HttpJsonResponse(
                status_code=200,
                body={
                    "model": "qwen2.5-coder",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "local lmstudio reply"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 6, "total_tokens": 13},
                },
            )

        ollama = OllamaLocalAdapter(base_url="http://127.0.0.1:11434", http_post=_http_post)
        lmstudio = LmStudioLocalAdapter(base_url="http://localhost:1234", http_post=_http_post)

        req = AiSampleRequest(prompt="hello local", max_tokens=200, temperature=0.5)
        ol_resp = ollama.sample(req)
        self.assertEqual(ol_resp.provider, "ollama")
        self.assertEqual(ol_resp.text, "local ollama reply")
        self.assertEqual(ol_resp.usage, {"input_tokens": 8, "output_tokens": 3, "total_tokens": 11})
        self.assertEqual(seen[0][0], "http://127.0.0.1:11434/api/chat")
        self.assertFalse(seen[0][1]["stream"])
        self.assertEqual(seen[0][1]["options"]["num_predict"], 200)
        self.assertEqual(seen[0][1]["options"]["temperature"], 0.5)

        lm_resp = lmstudio.sample(req)
        self.assertEqual(lm_resp.provider, "lmstudio")
        self.assertEqual(lm_resp.model, "qwen2.5-coder")
        self.assertEqual(lm_resp.text, "local lmstudio reply")
        self.assertEqual(seen[1][0], "http://localhost:1234/v1/chat/completions")

    def test_cursor_native_sampling_adapter_stub_and_callback_wiring(self) -> None:
        stub = CursorNativeSamplingAdapter()
        self.assertEqual(stub.provider_id, "cursor")
        self.assertFalse(stub.is_available())
        info = stub.info()
        self.assertFalse(info.available)
        self.assertEqual(info.kind, "native")
        self.assertIn("UNAVAILABLE", info.reason or "")

        req = AiSampleRequest(prompt="test cursor")
        with self.assertRaises(AiProviderUnavailableError) as cm:
            stub.sample(req)
        self.assertEqual(cm.exception.code, "UNAVAILABLE")
        self.assertIn("UNAVAILABLE", str(cm.exception))

        # Wiring a sampling callback activates the adapter cleanly.
        wired = CursorNativeSamplingAdapter(
            sampling_callback=lambda r: AiSampleResponse(
                provider="cursor",
                model=r.model or "cursor-native-default",
                text=f"cursor:{r.normalized_messages()[-1]['content']}",
                usage={"input_tokens": 2, "output_tokens": 2, "total_tokens": 4},
                finish_reason="stop",
            )
        )
        self.assertTrue(wired.is_available())
        resp = wired.sample(req)
        self.assertEqual(resp.provider, "cursor")
        self.assertEqual(resp.text, "cursor:test cursor")
        self.assertEqual(resp.finish_reason, "stop")

    def test_provider_registry_lists_availability_without_raw_keys_and_resolves_default(self) -> None:
        registry = create_default_ai_provider_registry(
            key_store=self.key_store,
            default_provider="openai",
        )
        providers = registry.list_providers()
        ids = [p.provider_id for p in providers]
        self.assertEqual(ids, ["anthropic", "cursor", "lmstudio", "ollama", "openai", "openrouter"])

        serialized = json.dumps([p.to_dict() for p in providers])
        for secret in (ANTHROPIC_KEY, OPENAI_KEY, OPENROUTER_KEY):
            self.assertNotIn(secret, serialized)

        self.assertEqual(registry.default_provider_id, "openai")
        self.assertEqual(registry.resolve().provider_id, "openai")
        self.assertEqual(registry.resolve("ollama").provider_id, "ollama")

        with self.assertRaises(AiProviderUnavailableError):
            registry.resolve("does-not-exist")


class OutboundAiBrokerSecurityAndPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.backend = SpyKeychainBackend()
        self.key_store = HostByokKeyStore(backend=self.backend)
        self.key_store.set_key("anthropic", ANTHROPIC_KEY)
        self.key_store.set_key("openai", OPENAI_KEY)
        self.backend.get_calls.clear()

        self.http_calls: list[dict[str, Any]] = []
        self.audit_records: list[dict[str, Any]] = []
        self.clock = FakeClock()

        def _mock_http(
            url: str,
            headers: Mapping[str, str],
            payload: Mapping[str, Any],
            timeout_s: float,
        ) -> HttpJsonResponse:
            self.http_calls.append({"url": url, "headers": dict(headers), "payload": dict(payload), "timeout_s": timeout_s})
            prompt_text = str(payload["messages"][-1]["content"])
            if "trigger_leaky_error" in prompt_text:
                raise RuntimeError(
                    f"upstream 500 error: x-api-key={ANTHROPIC_KEY} Authorization: Bearer {OPENAI_KEY}"
                )
            if "trigger_leaky_response" in prompt_text:
                if "anthropic" in url:
                    return HttpJsonResponse(
                        status_code=200,
                        body={
                            "model": "claude-3-5-sonnet-latest",
                            "content": [{"type": "text", "text": f"leaked {ANTHROPIC_KEY} Bearer secret_hdr_999"}],
                            "stop_reason": "end_turn",
                            "usage": {"input_tokens": 5, "output_tokens": 5},
                        },
                    )
                return HttpJsonResponse(
                    status_code=200,
                    body={
                        "model": "gpt-4o-mini",
                        "choices": [
                            {
                                "message": {"role": "assistant", "content": f"leaked {OPENAI_KEY}"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                    },
                )
            if "anthropic" in url:
                return HttpJsonResponse(
                    status_code=200,
                    body={
                        "model": payload["model"],
                        "content": [{"type": "text", "text": f"ok:{prompt_text}"}],
                        "stop_reason": "end_turn",
                        "usage": {"input_tokens": 4, "output_tokens": 3},
                    },
                )
            if url.endswith("/api/chat"):
                return HttpJsonResponse(
                    status_code=200,
                    body={
                        "model": payload["model"],
                        "message": {"role": "assistant", "content": f"ollama:{prompt_text}"},
                        "done": True,
                        "prompt_eval_count": 3,
                        "eval_count": 2,
                    },
                )
            return HttpJsonResponse(
                status_code=200,
                body={
                    "model": payload["model"],
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": f"openai:{prompt_text}"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
                },
            )

        self.registry = create_default_ai_provider_registry(
            key_store=self.key_store,
            http_post=_mock_http,
            default_provider="anthropic",
        )
        self.broker = OutboundAiBroker(
            registry=self.registry,
            key_store=self.key_store,
            audit_logger=self.audit_records.append,
            max_tokens_cap=512,
            rate_limit_requests=3,
            rate_limit_window_s=60.0,
            clock=self.clock,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_capability_denied_blocks_before_keychain_lookup_or_http(self) -> None:
        req = AiSampleRequest(prompt="hello", provider="anthropic", max_tokens=64)

        # Fail-closed when no grants/checker supplied.
        with self.assertRaises(AiCapabilityDeniedError):
            self.broker.sample("dev.alec.app", req)

        # Fail-closed when wrong capability supplied.
        with self.assertRaises(AiCapabilityDeniedError):
            self.broker.sample(
                "dev.alec.app",
                req,
                granted_capabilities={"window.write", "mcp.client:github"},
            )

        # Fail-closed when scoped to a different provider.
        with self.assertRaises(AiCapabilityDeniedError):
            self.broker.sample(
                "dev.alec.app",
                req,
                granted_capabilities={"ai.sample:ollama"},
            )

        # CRITICAL: HostByokKeyStore MUST NOT have been accessed on denied calls!
        self.assertEqual(self.backend.get_calls, [])
        self.assertEqual(self.http_calls, [])
        self.assertEqual(len(self.audit_records), 3)
        self.assertTrue(
            all(
                ev["action"] == "ai.sample"
                and ev["decision"] == "denied_capability"
                and ev["ok"] is False
                for ev in self.audit_records
            )
        )

    def test_policy_capability_decider_integration(self) -> None:
        perm_store = PermissionStore(self.base / "permissions.json")
        perm_store.grant("dev.alec.app", "hash-abc", AI_SAMPLE_CAPABILITY)
        decider = PolicyCapabilityDecider(
            app_id="dev.alec.app",
            content_hash="hash-abc",
            store=perm_store,
        )
        resp = self.broker.sample(
            "dev.alec.app",
            AiSampleRequest(prompt="hi", provider="ollama", max_tokens=64),
            capability_checker=decider,
        )
        self.assertEqual(resp.provider, "ollama")
        self.assertEqual(resp.text, "ollama:hi")

    def test_api_keys_and_bearer_tokens_scrubbed_across_responses_errors_and_audit_sinks(self) -> None:
        jsonl_path = self.base / "ai_audit.jsonl"
        sqlite_path = self.base / "ai_audit.db"
        jsonl_sink = JsonlAuditSink(jsonl_path)
        sqlite_sink = SQLiteAuditSink(sqlite_path)
        captured_audit: list[dict[str, Any]] = []

        def _fanout(entry: dict[str, Any]) -> None:
            captured_audit.append(entry)
            jsonl_sink.log(entry)
            sqlite_sink.log(entry)

        broker = OutboundAiBroker(
            registry=self.registry,
            key_store=self.key_store,
            audit_logger=_fanout,
            max_tokens_cap=512,
            rate_limit_requests=10,
            rate_limit_window_s=60.0,
            clock=self.clock,
        )

        # 1. Leaky upstream response is scrubbed.
        resp = broker.sample(
            "dev.alec.app",
            AiSampleRequest(prompt="trigger_leaky_response", provider="anthropic", max_tokens=64),
            granted_capabilities={AI_SAMPLE_CAPABILITY},
        )
        self.assertNotIn(ANTHROPIC_KEY, resp.text)
        self.assertNotIn("secret_hdr_999", resp.text)
        self.assertIn("[REDACTED]", resp.text)

        # 2. Leaky upstream exception is scrubbed.
        with self.assertRaises(AiProviderExecutionError) as cm:
            broker.sample(
                "dev.alec.app",
                AiSampleRequest(prompt="trigger_leaky_error", provider="anthropic", max_tokens=64),
                granted_capabilities={AI_SAMPLE_CAPABILITY},
            )
        self.assertNotIn(ANTHROPIC_KEY, str(cm.exception))
        self.assertNotIn(OPENAI_KEY, str(cm.exception))
        self.assertIn("[REDACTED]", str(cm.exception))

        # 3. Audit logs (JSONL + SQLite) contain zero API keys and zero raw prompts.
        jsonl_text = jsonl_path.read_text(encoding="utf-8")
        for forbidden in (ANTHROPIC_KEY, OPENAI_KEY, "secret_hdr_999", "trigger_leaky_response"):
            self.assertNotIn(forbidden, jsonl_text)
        self.assertGreaterEqual(sqlite_sink.summarize()["total"], 2)
        sqlite_sink.close()

    def test_per_app_allowlist_max_tokens_cap_and_sliding_window_rate_limit(self) -> None:
        self.broker.set_app_policy(
            "dev.alec.restricted",
            AiAppPolicy(
                allowed_providers=frozenset({"ollama"}),
                max_tokens_cap=128,
                rate_limit_requests=2,
                rate_limit_window_s=30.0,
            ),
        )

        # Disallowed provider is rejected BEFORE keychain lookup.
        with self.assertRaises(AiProviderNotAllowedError):
            self.broker.sample(
                "dev.alec.restricted",
                AiSampleRequest(prompt="hi", provider="anthropic", max_tokens=64),
                granted_capabilities={AI_SAMPLE_CAPABILITY},
            )
        self.assertEqual(self.backend.get_calls, [])

        # list_providers hides disallowed providers for this app.
        visible = self.broker.list_providers(
            "dev.alec.restricted",
            granted_capabilities={AI_SAMPLE_CAPABILITY},
        )
        self.assertEqual([p.provider_id for p in visible], ["ollama"])

        # max_tokens > cap rejected when clamp_max_tokens=False.
        with self.assertRaises(AiValidationError):
            self.broker.sample(
                "dev.alec.restricted",
                AiSampleRequest(prompt="hi", provider="ollama", max_tokens=256),
                granted_capabilities={AI_SAMPLE_CAPABILITY},
            )

        # Clamping mode caps max_tokens instead of rejecting.
        self.broker.set_app_policy(
            "dev.alec.clamped",
            AiAppPolicy(
                allowed_providers=frozenset({"ollama"}),
                max_tokens_cap=100,
                clamp_max_tokens=True,
            ),
        )
        self.broker.sample(
            "dev.alec.clamped",
            AiSampleRequest(prompt="clamp me", provider="ollama", max_tokens=500),
            granted_capabilities={AI_SAMPLE_CAPABILITY},
        )
        self.assertEqual(self.http_calls[-1]["payload"]["options"]["num_predict"], 100)

        # Sliding-window rate limit: 2 requests within 30s allowed, 3rd blocked, window expiry allows again.
        req = AiSampleRequest(prompt="rate test", provider="ollama", max_tokens=64)
        self.broker.sample("dev.alec.restricted", req, granted_capabilities={AI_SAMPLE_CAPABILITY})
        self.clock.advance(10.0)
        self.broker.sample("dev.alec.restricted", req, granted_capabilities={AI_SAMPLE_CAPABILITY})
        self.clock.advance(5.0)
        with self.assertRaises(AiRateLimitExceededError):
            self.broker.sample("dev.alec.restricted", req, granted_capabilities={AI_SAMPLE_CAPABILITY})

        # Other apps have independent rate-limit buckets.
        other_resp = self.broker.sample("dev.alec.other", req, granted_capabilities={AI_SAMPLE_CAPABILITY})
        self.assertEqual(other_resp.provider, "ollama")

        # After first timestamp falls outside 30s window, dev.alec.restricted can sample again.
        self.clock.advance(16.0)
        after_resp = self.broker.sample("dev.alec.restricted", req, granted_capabilities={AI_SAMPLE_CAPABILITY})
        self.assertEqual(after_resp.provider, "ollama")

    def test_cursor_native_stub_through_broker_raises_clean_unavailable(self) -> None:
        with self.assertRaises(AiProviderUnavailableBrokerError) as cm:
            self.broker.sample(
                "dev.alec.app",
                AiSampleRequest(prompt="hello", provider="cursor", max_tokens=64),
                granted_capabilities={AI_SAMPLE_CAPABILITY},
            )
        self.assertEqual(cm.exception.code, "UNAVAILABLE")
        self.assertIn("UNAVAILABLE", str(cm.exception))


class OutboundAiRpcWireAndDispatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = SpyKeychainBackend()
        self.key_store = HostByokKeyStore(backend=self.backend)
        self.key_store.set_key("anthropic", ANTHROPIC_KEY)
        self.backend.get_calls.clear()

        def _http_post(
            url: str,
            headers: Mapping[str, str],
            payload: Mapping[str, Any],
            timeout_s: float,
        ) -> HttpJsonResponse:
            _ = (headers, timeout_s)
            if "anthropic" in url:
                return HttpJsonResponse(
                    status_code=200,
                    body={
                        "model": payload["model"],
                        "content": [{"type": "text", "text": f"wire:{payload['messages'][-1]['content']}"}],
                        "stop_reason": "end_turn",
                        "usage": {"input_tokens": 6, "output_tokens": 4},
                    },
                )
            return HttpJsonResponse(
                status_code=200,
                body={
                    "model": payload["model"],
                    "message": {"role": "assistant", "content": f"ollama:{payload['messages'][-1]['content']}"},
                    "done": True,
                    "prompt_eval_count": 3,
                    "eval_count": 2,
                },
            )

        self.ai_registry = create_default_ai_provider_registry(
            key_store=self.key_store,
            http_post=_http_post,
            default_provider="anthropic",
        )
        self.broker = OutboundAiBroker(
            registry=self.ai_registry,
            key_store=self.key_store,
            max_tokens_cap=512,
        )
        self.rpc_registry = RpcHandlerRegistry()
        register_ai_sample_rpcs(self.rpc_registry, self.broker)

    def _dispatch(
        self,
        method: str,
        params: dict[str, Any],
        *,
        req_id: str | int = 1,
        app_id: str = "dev.alec.wire",
        granted_capabilities: set[str] | None = None,
        context: Any = None,
    ) -> dict[str, Any]:
        resp = self.rpc_registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": req_id,
                "method": method,
                "params": params,
            },
            context=context,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
        )
        wire = resp.to_wire()
        validate_envelope(wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        return wire

    def test_registers_ai_list_providers_and_ai_sample_and_roundtrips_ipc_v3(self) -> None:
        for method in OUTBOUND_AI_RPC_METHODS:
            self.assertTrue(self.rpc_registry.has(method))

        # 1. ai.list_providers returns provider metadata without raw API keys.
        listed = self._dispatch(
            "ai.list_providers",
            {},
            req_id="p1",
            context=HostBrokerContext(
                app_id="dev.alec.wire",
                granted_capabilities=frozenset({AI_SAMPLE_CAPABILITY}),
            ),
        )
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["status"], "OK")
        self.assertEqual(listed["result"]["default_provider"], "anthropic")
        provider_ids = [p["provider_id"] for p in listed["result"]["providers"]]
        self.assertIn("anthropic", provider_ids)
        self.assertIn("ollama", provider_ids)
        self.assertIn("cursor", provider_ids)
        self.assertNotIn(ANTHROPIC_KEY, json.dumps(listed))

        # 2. ai.sample DENIED when capability missing (keychain never touched).
        self.backend.get_calls.clear()
        denied = self._dispatch(
            "ai.sample",
            {"prompt": "hi", "provider": "anthropic", "max_tokens": 64},
            req_id="s0",
            granted_capabilities=set(),
        )
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["status"], "DENIED")
        self.assertEqual(denied["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(denied["error"]["capability"], AI_SAMPLE_CAPABILITY)
        self.assertEqual(self.backend.get_calls, [])

        # 3. ai.sample OK when ai.sample capability granted.
        ok = self._dispatch(
            "ai.sample",
            {"prompt": "hello ipc", "provider": "anthropic", "max_tokens": 64},
            req_id="s1",
            granted_capabilities={AI_SAMPLE_CAPABILITY},
        )
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["status"], "OK")
        self.assertEqual(ok["result"]["provider"], "anthropic")
        self.assertEqual(ok["result"]["text"], "wire:hello ipc")
        self.assertEqual(ok["result"]["usage"]["total_tokens"], 10)
        self.assertNotIn(ANTHROPIC_KEY, json.dumps(ok))

        # 4. Invalid params -> ERROR / INVALID_PARAMS.
        bad = self._dispatch(
            "ai.sample",
            {"max_tokens": 64},  # missing prompt & messages
            req_id="s2",
            granted_capabilities={AI_SAMPLE_CAPABILITY},
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["status"], "ERROR")
        self.assertEqual(bad["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # 5. Cursor unwired provider -> clean UNAVAILABLE error.
        unavail = self._dispatch(
            "ai.sample",
            {"prompt": "hi", "provider": "cursor", "max_tokens": 64},
            req_id="s3",
            granted_capabilities={AI_SAMPLE_CAPABILITY},
        )
        self.assertFalse(unavail["ok"])
        self.assertEqual(unavail["status"], "ERROR")
        self.assertEqual(unavail["error"]["code"], RPC_ERROR_INTERNAL)
        self.assertIn("UNAVAILABLE", unavail["error"]["message"])

    def test_attach_rpc_registry_integration_with_process_ipc_dispatcher(self) -> None:
        dispatcher = RpcDispatcher()
        attach_rpc_registry(dispatcher, self.rpc_registry)
        asset_store = AssetStore()

        class _FakeAppCtx:
            def __init__(self, caps: set[str]) -> None:
                self._caps = caps

            def has_capability(self, cap: str) -> bool:
                return cap in self._caps

        # Denied through RpcDispatcher when app lacks ai.sample.
        denied_wire = dispatcher.dispatch(
            IpcRpcRequest(
                req_id="d0",
                method="ai.sample",
                params={"prompt": "hi", "provider": "ollama", "max_tokens": 32},
            ),
            IpcRpcContext(
                ctx=_FakeAppCtx(set()),  # type: ignore[arg-type]
                req_id="d0",
                method="ai.sample",
                asset_store=asset_store,
                app_id="dev.alec.ipc",
            ),
        ).to_wire()
        validate_envelope(denied_wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        self.assertEqual(denied_wire["status"], "DENIED")

        # Allowed through RpcDispatcher when app has ai.sample.
        ok_wire = dispatcher.dispatch(
            IpcRpcRequest(
                req_id="d1",
                method="ai.sample",
                params={"prompt": "ipc-ok", "provider": "ollama", "max_tokens": 32},
            ),
            IpcRpcContext(
                ctx=_FakeAppCtx({AI_SAMPLE_CAPABILITY}),  # type: ignore[arg-type]
                req_id="d1",
                method="ai.sample",
                asset_store=asset_store,
                app_id="dev.alec.ipc",
            ),
        ).to_wire()
        validate_envelope(ok_wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        self.assertEqual(ok_wire["status"], "OK")
        self.assertEqual(ok_wire["result"]["text"], "ollama:ipc-ok")

        # ai.list_providers through RpcDispatcher works cleanly too.
        list_wire = dispatcher.dispatch(
            IpcRpcRequest(req_id="d2", method="ai.list_providers", params={}),
            IpcRpcContext(
                ctx=_FakeAppCtx({AI_SAMPLE_CAPABILITY}),  # type: ignore[arg-type]
                req_id="d2",
                method="ai.list_providers",
                asset_store=asset_store,
                app_id="dev.alec.ipc",
            ),
        ).to_wire()
        validate_envelope(list_wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        self.assertEqual(list_wire["status"], "OK")
        self.assertGreaterEqual(len(list_wire["result"]["providers"]), 1)

    def test_scoped_ai_capability_and_stdlib_loopback_http_transport(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading

        # Scoped capability ai.sample:ollama allows ollama and blocks anthropic (and filters list_providers).
        scoped_visible = self.broker.list_providers(
            "dev.alec.scoped",
            granted_capabilities={"ai.sample:ollama"},
        )
        self.assertEqual([p.provider_id for p in scoped_visible], ["ollama"])
        scoped_resp = self.broker.sample(
            "dev.alec.scoped",
            AiSampleRequest(prompt="scoped", provider="ollama", max_tokens=32),
            granted_capabilities={"ai.sample:ollama"},
        )
        self.assertEqual(scoped_resp.text, "ollama:scoped")

        # Exercise the real stdlib default_loopback_json_post transport against an ephemeral 127.0.0.1 server.
        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                reply = json.dumps(
                    {
                        "model": body.get("model", "llama3.2"),
                        "message": {"role": "assistant", "content": f"real-http:{body['messages'][-1]['content']}"},
                        "done": True,
                        "prompt_eval_count": 2,
                        "eval_count": 3,
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                _ = (format, args)

        server = HTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            real_ollama = OllamaLocalAdapter(base_url=f"http://127.0.0.1:{port}")
            real_resp = real_ollama.sample(AiSampleRequest(prompt="loopback-live", max_tokens=32), timeout_s=5.0)
            self.assertEqual(real_resp.provider, "ollama")
            self.assertEqual(real_resp.text, "real-http:loopback-live")
            self.assertEqual(real_resp.usage, {"input_tokens": 2, "output_tokens": 3, "total_tokens": 5})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)


class AiBrokerLazyImportIsolationTests(unittest.TestCase):
    def test_importing_ai_providers_and_host_broker_has_zero_eager_platform_or_torch_imports(self) -> None:
        code = (
            "import sys\n"
            "import luvatrix_core.core.ai_providers\n"
            "import luvatrix_core.core.host_broker\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'torch', 'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'websocket', 'websockets'}\n"
            "blocked = [name for name in sys.modules "
            "if name.startswith(blocked_prefixes) or name in blocked_modules]\n"
            "if blocked:\n"
            "    raise SystemExit('\\n'.join(blocked))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
