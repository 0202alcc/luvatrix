"""Pluggable AI sampling provider adapters and host-only BYOK Keychain store.

Provides a stdlib-only, lazily resolved provider layer for Luvatrix's host-side
``ai.sample`` broker:

- ``AiSampleRequest``, ``AiSampleResponse``, ``AiProviderInfo``, and
  ``AiProviderAdapter`` protocol.
- ``HostByokKeyStore``: wraps P2-PR2's ``MacOSKeychainBackend`` /
  ``InMemoryKeychainBackend`` (lazily resolved) under the dedicated host-only
  namespace ``com.luvatrix.host.byok.<provider>``, strictly isolated from
  per-app ``com.luvatrix.app.*`` secrets.
- Pluggable BYOK, local, and future native Cursor adapters with injectable HTTP
  transport for deterministic offline tests and strict URL/scheme enforcement:
  - ``AnthropicByokAdapter`` (``provider_id="anthropic"``, HTTPS-only)
  - ``OpenAiByokAdapter`` (``provider_id="openai"``, HTTPS-only)
  - ``OpenRouterByokAdapter`` (``provider_id="openrouter"``, HTTPS-only)
  - ``OllamaLocalAdapter`` (``provider_id="ollama"``, loopback-only)
  - ``LmStudioLocalAdapter`` (``provider_id="lmstudio"``, loopback-only)
  - ``CursorNativeSamplingAdapter`` (``provider_id="cursor"``, clean
    ``UNAVAILABLE`` stub until a native sampling callback is wired)
- ``AiProviderRegistry`` + ``create_default_ai_provider_registry``.

Stdlib-only; zero eager platform or ``torch`` imports.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import importlib
import ipaddress
import json
import math
import re
import ssl
import sys
import threading
from typing import Any, Literal, Protocol, runtime_checkable
import urllib.error
import urllib.parse
import urllib.request

AI_SAMPLE_CAPABILITY = "ai.sample"
HOST_BYOK_SERVICE_PREFIX = "com.luvatrix.host.byok."
DEFAULT_BYOK_KEY_ACCOUNT = "api_key"

DEFAULT_AI_TIMEOUT_S = 60.0
MAX_AI_TIMEOUT_S = 300.0
DEFAULT_AI_MAX_RESPONSE_BYTES = 10 * 1024 * 1024
DEFAULT_AI_MAX_TOKENS = 1024

DEFAULT_ANTHROPIC_ENDPOINT = "https://api.anthropic.com/v1/messages"
DEFAULT_ANTHROPIC_MODEL = "claude-3-5-sonnet-latest"
DEFAULT_ANTHROPIC_VERSION = "2023-06-01"

DEFAULT_OPENAI_ENDPOINT = "https://api.openai.com/v1/chat/completions"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"

DEFAULT_OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_OPENROUTER_MODEL = "openai/gpt-4o-mini"

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "llama3.2"

DEFAULT_LMSTUDIO_BASE_URL = "http://127.0.0.1:1234"
DEFAULT_LMSTUDIO_MODEL = "local-model"

_PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(Bearer|Basic|Token)\s+([^\s,;\"'<>]+)")
_VALID_ROLES: frozenset[str] = frozenset({"system", "user", "assistant"})

AiProviderKind = Literal["byok", "local", "native"]


# ============================================================================
# Error Hierarchy
# ============================================================================


class AiProviderError(RuntimeError):
    """Base error raised by AI provider adapters and registry helpers."""

    def __init__(self, message: str, *, code: str = "PROVIDER_ERROR") -> None:
        super().__init__(message)
        self.code = code


class AiProviderConfigError(AiProviderError, ValueError):
    """Raised for invalid provider IDs, non-HTTPS cloud URLs, or non-loopback local URLs."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONFIG_ERROR")


class AiProviderValidationError(AiProviderError, ValueError):
    """Raised for invalid ``AiSampleRequest`` fields or malformed API key inputs."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INVALID_PARAMS")


class AiProviderUnavailableError(AiProviderError):
    """Raised when a provider is unconfigured, missing a BYOK key, or unwired."""

    def __init__(self, message: str, *, code: str = "UNAVAILABLE") -> None:
        super().__init__(message, code=code)


class AiProviderTransportError(AiProviderError):
    """Raised when an upstream AI provider HTTP/network call fails."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message, code="TRANSPORT_ERROR")
        self.status_code = status_code


# ============================================================================
# Validation & Secret Scrubbing Helpers
# ============================================================================


def _scrub_local_text(text: str, secrets: Iterable[str] = ()) -> str:
    cleaned = text
    unique = sorted({s for s in secrets if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True)
    for secret in unique:
        if secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _AUTH_SCHEME_RE.sub(r"\1 [REDACTED]", cleaned)
    return cleaned


def validate_provider_id(provider_id: Any) -> str:
    """Validate and normalize a provider identifier (lowercase ``[a-z0-9._-]``)."""
    if not isinstance(provider_id, str) or not provider_id:
        raise AiProviderConfigError(f"provider_id must be a non-empty string, got {provider_id!r}")
    if provider_id != provider_id.strip() or _CONTROL_CHARS_RE.search(provider_id):
        raise AiProviderConfigError(f"provider_id contains invalid characters: {provider_id!r}")
    if ".." in provider_id or "/" in provider_id or "\\" in provider_id:
        raise AiProviderConfigError(f"provider_id contains forbidden path characters: {provider_id!r}")
    normalized = provider_id.lower()
    if not _PROVIDER_ID_RE.fullmatch(normalized):
        raise AiProviderConfigError(f"invalid provider_id: {provider_id!r}")
    return normalized


def host_byok_service_name(provider_id: str) -> str:
    """Return the dedicated host-only Keychain service name for a BYOK provider."""
    normalized = validate_provider_id(provider_id)
    return f"{HOST_BYOK_SERVICE_PREFIX}{normalized}"


def validate_https_endpoint(url: Any) -> str:
    """Validate that a cloud BYOK endpoint uses ``https://`` with no embedded credentials."""
    if not isinstance(url, str) or not url.strip():
        raise AiProviderConfigError("cloud AI endpoint URL must be a non-empty string")
    if url != url.strip() or _CONTROL_CHARS_RE.search(url):
        raise AiProviderConfigError("cloud AI endpoint URL must not contain surrounding whitespace or control characters")
    try:
        parsed = urllib.parse.urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise AiProviderConfigError(f"malformed cloud AI endpoint URL: {exc}") from exc
    if parsed.scheme.lower() != "https":
        raise AiProviderConfigError(
            f"cloud AI endpoint must use https:// scheme, got {parsed.scheme!r}"
        )
    if not parsed.hostname:
        raise AiProviderConfigError("cloud AI endpoint URL must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise AiProviderConfigError("cloud AI endpoint URL must not embed credentials")
    return url


def _is_strict_loopback_hostname(hostname: str) -> bool:
    norm = hostname.lower().rstrip(".")
    if not norm:
        return False
    if norm == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(norm)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return bool(ip.is_loopback)
    if isinstance(ip, ipaddress.IPv6Address):
        return ip == ipaddress.IPv6Address("::1")
    return False


def validate_loopback_url(url: Any) -> str:
    """Validate that a local model base URL targets strictly loopback (``127.0.0.1``, ``localhost``, ``::1``)."""
    if not isinstance(url, str) or not url.strip():
        raise AiProviderConfigError("local AI base URL must be a non-empty string")
    if url != url.strip() or _CONTROL_CHARS_RE.search(url):
        raise AiProviderConfigError("local AI base URL must not contain surrounding whitespace or control characters")
    try:
        parsed = urllib.parse.urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise AiProviderConfigError(f"malformed local AI base URL: {exc}") from exc
    if parsed.scheme.lower() not in ("http", "https"):
        raise AiProviderConfigError(
            f"local AI base URL scheme must be http or https, got {parsed.scheme!r}"
        )
    if parsed.username is not None or parsed.password is not None:
        raise AiProviderConfigError("local AI base URL must not embed credentials")
    if not parsed.hostname or not _is_strict_loopback_hostname(parsed.hostname):
        raise AiProviderConfigError(
            f"local AI base URL must target loopback (127.0.0.1, localhost, or ::1), got {parsed.hostname!r}"
        )
    return url


# ============================================================================
# Data Contracts & Protocol
# ============================================================================


def _validate_messages(raw_messages: Sequence[Mapping[str, Any]]) -> tuple[dict[str, str], ...]:
    normalized: list[dict[str, str]] = []
    for idx, item in enumerate(raw_messages):
        if not isinstance(item, Mapping):
            raise AiProviderValidationError(f"messages[{idx}] must be an object")
        role = item.get("role")
        content = item.get("content")
        if not isinstance(role, str) or role.strip().lower() not in _VALID_ROLES:
            raise AiProviderValidationError(
                f"messages[{idx}].role must be one of {sorted(_VALID_ROLES)}, got {role!r}"
            )
        if not isinstance(content, str) or not content:
            raise AiProviderValidationError(f"messages[{idx}].content must be a non-empty string")
        normalized.append({"role": role.strip().lower(), "content": content})
    return tuple(normalized)


@dataclass(frozen=True)
class AiSampleRequest:
    """Provider-agnostic AI sampling request."""

    messages: tuple[dict[str, str], ...] = ()
    prompt: str | None = None
    model: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    system: str | None = None
    provider: str | None = None
    timeout_s: float | None = None

    def __post_init__(self) -> None:
        if self.messages:
            if isinstance(self.messages, (str, bytes)) or not isinstance(self.messages, Sequence):
                raise AiProviderValidationError("messages must be a sequence of message objects")
            object.__setattr__(self, "messages", _validate_messages(self.messages))
        else:
            object.__setattr__(self, "messages", ())

        if self.prompt is not None:
            if not isinstance(self.prompt, str) or not self.prompt.strip():
                raise AiProviderValidationError("prompt must be a non-empty string when provided")

        if not self.messages and self.prompt is None:
            raise AiProviderValidationError("either 'prompt' or non-empty 'messages' must be provided")

        if self.model is not None:
            if not isinstance(self.model, str) or not self.model.strip() or _CONTROL_CHARS_RE.search(self.model):
                raise AiProviderValidationError("model must be a non-empty string without control characters")
            object.__setattr__(self, "model", self.model.strip())

        if self.max_tokens is not None:
            if isinstance(self.max_tokens, bool) or not isinstance(self.max_tokens, int) or self.max_tokens <= 0:
                raise AiProviderValidationError("max_tokens must be a positive integer")

        if self.temperature is not None:
            if isinstance(self.temperature, bool) or not isinstance(self.temperature, (int, float)):
                raise AiProviderValidationError("temperature must be a number between 0.0 and 2.0")
            temp_val = float(self.temperature)
            if not math.isfinite(temp_val) or temp_val < 0.0 or temp_val > 2.0:
                raise AiProviderValidationError("temperature must be between 0.0 and 2.0")
            object.__setattr__(self, "temperature", temp_val)

        if self.system is not None and not isinstance(self.system, str):
            raise AiProviderValidationError("system must be a string or None")

        if self.provider is not None:
            try:
                norm_provider = validate_provider_id(self.provider)
            except AiProviderConfigError as exc:
                raise AiProviderValidationError(str(exc)) from exc
            object.__setattr__(self, "provider", norm_provider)

        if self.timeout_s is not None:
            if isinstance(self.timeout_s, bool) or not isinstance(self.timeout_s, (int, float)):
                raise AiProviderValidationError("timeout_s must be a positive number")
            t_val = float(self.timeout_s)
            if not math.isfinite(t_val) or t_val <= 0.0:
                raise AiProviderValidationError("timeout_s must be > 0")
            object.__setattr__(self, "timeout_s", t_val)

    def normalized_messages(self, *, include_system: bool = False) -> list[dict[str, str]]:
        """Return normalized chat message list, optionally prepending ``system``."""
        out: list[dict[str, str]] = []
        if include_system and self.system:
            out.append({"role": "system", "content": self.system})
        for msg in self.messages:
            if not include_system and msg["role"] == "system":
                continue
            out.append(dict(msg))
        if self.prompt is not None:
            out.append({"role": "user", "content": self.prompt})
        return out

    def combined_system_prompt(self) -> str | None:
        """Combine explicit ``system`` field with any system-role messages."""
        parts: list[str] = []
        if self.system:
            parts.append(self.system)
        for msg in self.messages:
            if msg["role"] == "system":
                parts.append(msg["content"])
        if not parts:
            return None
        return "\n\n".join(parts)

    def with_max_tokens(self, max_tokens: int) -> AiSampleRequest:
        return AiSampleRequest(
            messages=self.messages,
            prompt=self.prompt,
            model=self.model,
            max_tokens=max_tokens,
            temperature=self.temperature,
            system=self.system,
            provider=self.provider,
            timeout_s=self.timeout_s,
        )

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> AiSampleRequest:
        if not isinstance(params, Mapping):
            raise AiProviderValidationError("ai.sample params must be a JSON object")
        raw_messages = params.get("messages")
        if raw_messages is None:
            messages: tuple[dict[str, str], ...] = ()
        elif isinstance(raw_messages, (str, bytes)) or not isinstance(raw_messages, Sequence):
            raise AiProviderValidationError("params.messages must be a list of message objects")
        else:
            messages = _validate_messages(raw_messages)
        return cls(
            messages=messages,
            prompt=params.get("prompt"),
            model=params.get("model"),
            max_tokens=params.get("max_tokens"),
            temperature=params.get("temperature"),
            system=params.get("system"),
            provider=params.get("provider"),
            timeout_s=params.get("timeout_s"),
        )


@dataclass(frozen=True)
class AiSampleResponse:
    """Normalized response returned from an ``ai.sample`` provider."""

    provider: str
    model: str
    text: str
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "text": self.text,
            "usage": dict(self.usage),
            "finish_reason": self.finish_reason,
        }


@dataclass(frozen=True)
class AiProviderInfo:
    """App-safe metadata describing an AI provider's status (NEVER includes API keys)."""

    provider_id: str
    kind: AiProviderKind
    display_name: str
    available: bool
    default_model: str | None = None
    requires_api_key: bool = False
    configured: bool = False
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "provider_id": self.provider_id,
            "kind": self.kind,
            "display_name": self.display_name,
            "available": bool(self.available),
            "default_model": self.default_model,
            "requires_api_key": bool(self.requires_api_key),
            "configured": bool(self.configured),
        }
        if self.reason is not None:
            payload["reason"] = self.reason
        return payload


@runtime_checkable
class AiProviderAdapter(Protocol):
    """Pluggable host-side AI sampling adapter contract."""

    @property
    def provider_id(self) -> str: ...

    def info(self) -> AiProviderInfo: ...

    def is_available(self) -> bool: ...

    def sample(
        self,
        request: AiSampleRequest,
        *,
        timeout_s: float = DEFAULT_AI_TIMEOUT_S,
    ) -> AiSampleResponse: ...


# ============================================================================
# Host-Only BYOK Keychain Store (strictly separate from com.luvatrix.app.*)
# ============================================================================


class _KeychainBackendLike(Protocol):
    def get_secret(self, service: str, key: str) -> str | None: ...

    def set_secret(self, service: str, key: str, value: str) -> None: ...

    def delete_secret(self, service: str, key: str) -> bool: ...

    def list_keys(self, service: str, *, prefix: str | None = None) -> list[str]: ...


class HostByokKeyStore:
    """Host-only BYOK API key store backed by P2-PR2 Keychain backends.

    Keys are stored exclusively under ``com.luvatrix.host.byok.<provider>`` —
    strictly disjoint from per-app ``com.luvatrix.app.<sanitized_app_id>``
    services used by ``AppSecretsService``. Sandboxed apps calling
    ``secrets.get`` can never access host BYOK keys.
    """

    def __init__(
        self,
        *,
        backend: _KeychainBackendLike | None = None,
        account_name: str = DEFAULT_BYOK_KEY_ACCOUNT,
    ) -> None:
        if not isinstance(account_name, str) or not account_name.strip() or _CONTROL_CHARS_RE.search(account_name):
            raise AiProviderConfigError("account_name must be a non-empty string without control characters")
        self._backend: _KeychainBackendLike | None = backend
        self._account_name = account_name.strip()
        self._lock = threading.RLock()

    def __repr__(self) -> str:
        backend_name = type(self._backend).__name__ if self._backend is not None else "lazy"
        return f"HostByokKeyStore(namespace={HOST_BYOK_SERVICE_PREFIX!r}, backend={backend_name!r})"

    def _resolve_backend(self) -> _KeychainBackendLike:
        with self._lock:
            if self._backend is not None:
                return self._backend
            if sys.platform != "darwin":
                raise AiProviderUnavailableError(
                    "host BYOK keychain backend is unavailable on this platform; supply an explicit KeychainBackend",
                    code="UNAVAILABLE",
                )
            keychain_mod = importlib.import_module("luvatrix_core.platform.macos.keychain")
            self._backend = keychain_mod.MacOSKeychainBackend()
            return self._backend

    def service_name(self, provider_id: str) -> str:
        """Return the host-only Keychain service name for ``provider_id``."""
        return host_byok_service_name(provider_id)

    def get_key(self, provider_id: str) -> str | None:
        """Retrieve a provider API key from the host BYOK Keychain namespace."""
        service = self.service_name(provider_id)
        backend = self._resolve_backend()
        value = backend.get_secret(service, self._account_name)
        if value is None or not value.strip():
            return None
        return value

    def set_key(self, provider_id: str, api_key: str) -> None:
        """Store a provider API key in the host BYOK Keychain namespace."""
        service = self.service_name(provider_id)
        if not isinstance(api_key, str) or not api_key.strip():
            raise AiProviderValidationError("api_key must be a non-empty string")
        if _CONTROL_CHARS_RE.search(api_key):
            raise AiProviderValidationError("api_key must not contain control or newline characters")
        backend = self._resolve_backend()
        backend.set_secret(service, self._account_name, api_key)

    def delete_key(self, provider_id: str) -> bool:
        """Remove a provider API key from the host BYOK Keychain namespace."""
        service = self.service_name(provider_id)
        backend = self._resolve_backend()
        return bool(backend.delete_secret(service, self._account_name))

    def has_key(self, provider_id: str) -> bool:
        """Return ``True`` if a BYOK API key is configured for ``provider_id`` (never returns the key)."""
        try:
            return self.get_key(provider_id) is not None
        except (AiProviderUnavailableError, OSError, RuntimeError):
            return False

    def list_configured_providers(self, provider_ids: Iterable[str]) -> list[str]:
        """Return sorted provider IDs that currently have a configured BYOK key."""
        configured: list[str] = []
        for pid in provider_ids:
            norm = validate_provider_id(pid)
            if self.has_key(norm):
                configured.append(norm)
        return sorted(set(configured))


# ============================================================================
# Safe Stdlib JSON HTTP Transport (zero B310, TLS + no redirects)
# ============================================================================


@dataclass(frozen=True)
class HttpJsonResponse:
    """Normalized JSON HTTP response returned by ``HttpJsonTransport``."""

    status_code: int
    body: dict[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)


HttpJsonTransport = Callable[
    [str, Mapping[str, str], Mapping[str, Any], float],
    HttpJsonResponse | Mapping[str, Any],
]


def _build_https_only_opener() -> urllib.request.OpenerDirector:
    """Build an OpenerDirector permitting strictly HTTPS with default TLS and NO redirects."""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    return opener


def _build_loopback_opener() -> urllib.request.OpenerDirector:
    """Build an OpenerDirector permitting HTTP/HTTPS only (NO file/ftp, NO redirects)."""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPHandler())
    opener.add_handler(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    return opener


def _perform_json_post(
    *,
    opener: urllib.request.OpenerDirector,
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout_s: float,
    max_response_bytes: int = DEFAULT_AI_MAX_RESPONSE_BYTES,
) -> HttpJsonResponse:
    data = json.dumps(dict(payload), separators=(",", ":")).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "Accept": "application/json"}
    for key, val in headers.items():
        if _CONTROL_CHARS_RE.search(key) or _CONTROL_CHARS_RE.search(val):
            raise AiProviderConfigError(f"invalid HTTP header {key!r}")
        req_headers[key] = val

    req = urllib.request.Request(url=url, data=data, headers=req_headers, method="POST")
    secrets_to_scrub = [
        val
        for key, val in req_headers.items()
        if any(tok in key.lower() for tok in ("auth", "key", "token", "secret"))
    ]
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            status_code = int(getattr(resp, "status", 200))
            raw = resp.read(max_response_bytes + 1)
            if len(raw) > max_response_bytes:
                raise AiProviderTransportError(
                    f"AI provider response exceeded max_response_bytes ({max_response_bytes})"
                )
            resp_headers = {str(k): str(v) for k, v in resp.headers.items()} if resp.headers else {}
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
        err_preview = ""
        try:
            err_raw = exc.read(4096)
            if err_raw:
                err_preview = err_raw.decode("utf-8", errors="replace").strip()
        except Exception:
            err_preview = ""
        msg = f"AI provider returned HTTP {status_code}"
        if err_preview:
            msg = f"{msg}: {_scrub_local_text(err_preview, secrets_to_scrub)}"
        raise AiProviderTransportError(msg, status_code=status_code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AiProviderTransportError(
            _scrub_local_text(f"AI provider network error: {exc}", secrets_to_scrub)
        ) from None

    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AiProviderTransportError(f"AI provider returned invalid JSON: {exc}") from None
    if not isinstance(decoded, dict):
        raise AiProviderTransportError("AI provider returned non-object JSON payload")
    return HttpJsonResponse(status_code=status_code, body=decoded, headers=resp_headers)


def default_https_json_post(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout_s: float,
) -> HttpJsonResponse:
    """Default stdlib HTTPS-only JSON POST transport for cloud BYOK adapters."""
    valid_url = validate_https_endpoint(url)
    return _perform_json_post(
        opener=_build_https_only_opener(),
        url=valid_url,
        headers=headers,
        payload=payload,
        timeout_s=timeout_s,
    )


def default_loopback_json_post(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout_s: float,
) -> HttpJsonResponse:
    """Default stdlib loopback-only JSON POST transport for local Ollama / LM Studio adapters."""
    valid_url = validate_loopback_url(url)
    return _perform_json_post(
        opener=_build_loopback_opener(),
        url=valid_url,
        headers=headers,
        payload=payload,
        timeout_s=timeout_s,
    )


def _normalize_http_response(
    raw: HttpJsonResponse | Mapping[str, Any],
    *,
    secrets: Iterable[str] = (),
) -> HttpJsonResponse:
    if isinstance(raw, HttpJsonResponse):
        resp = raw
    elif isinstance(raw, Mapping):
        resp = HttpJsonResponse(status_code=200, body=dict(raw))
    else:
        raise AiProviderTransportError("HTTP transport returned unsupported response type")
    if resp.status_code < 200 or resp.status_code >= 300:
        err_detail = resp.body.get("error") if isinstance(resp.body, Mapping) else None
        msg = f"AI provider returned HTTP {resp.status_code}"
        if err_detail is not None:
            msg = f"{msg}: {_scrub_local_text(str(err_detail), secrets)}"
        raise AiProviderTransportError(msg, status_code=resp.status_code)
    if not isinstance(resp.body, Mapping):
        raise AiProviderTransportError("AI provider response body must be a JSON object")
    return resp


def _normalize_openai_chat_response(
    *,
    provider_id: str,
    requested_model: str,
    body: Mapping[str, Any],
) -> AiSampleResponse:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise AiProviderTransportError(f"{provider_id} response missing 'choices[0]'")
    first_choice = choices[0]
    message = first_choice.get("message")
    if not isinstance(message, Mapping):
        raise AiProviderTransportError(f"{provider_id} response missing 'choices[0].message'")
    raw_content = message.get("content", "")
    if isinstance(raw_content, str):
        text = raw_content
    elif isinstance(raw_content, list):
        parts: list[str] = []
        for part in raw_content:
            if isinstance(part, Mapping) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        text = "".join(parts)
    else:
        text = str(raw_content)

    raw_usage = body.get("usage")
    usage: dict[str, int] = {}
    if isinstance(raw_usage, Mapping):
        in_tok = raw_usage.get("prompt_tokens", raw_usage.get("input_tokens"))
        out_tok = raw_usage.get("completion_tokens", raw_usage.get("output_tokens"))
        tot_tok = raw_usage.get("total_tokens")
        if isinstance(in_tok, int) and not isinstance(in_tok, bool):
            usage["input_tokens"] = in_tok
        if isinstance(out_tok, int) and not isinstance(out_tok, bool):
            usage["output_tokens"] = out_tok
        if isinstance(tot_tok, int) and not isinstance(tot_tok, bool):
            usage["total_tokens"] = tot_tok
        elif "input_tokens" in usage and "output_tokens" in usage:
            usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]

    resp_model = body.get("model")
    model_name = resp_model if isinstance(resp_model, str) and resp_model else requested_model
    finish = first_choice.get("finish_reason")
    return AiSampleResponse(
        provider=provider_id,
        model=model_name,
        text=text,
        usage=usage,
        finish_reason=str(finish) if finish is not None else None,
    )


# ============================================================================
# Provider Adapters: Cloud BYOK (Anthropic, OpenAI, OpenRouter)
# ============================================================================


class AnthropicByokAdapter:
    """BYOK adapter for Anthropic Messages API (HTTPS-only, host Keychain key)."""

    def __init__(
        self,
        *,
        key_store: HostByokKeyStore,
        endpoint: str = DEFAULT_ANTHROPIC_ENDPOINT,
        default_model: str = DEFAULT_ANTHROPIC_MODEL,
        anthropic_version: str = DEFAULT_ANTHROPIC_VERSION,
        http_post: HttpJsonTransport | None = None,
    ) -> None:
        self._provider_id = "anthropic"
        self._key_store = key_store
        self._endpoint = validate_https_endpoint(endpoint)
        self._default_model = default_model
        self._anthropic_version = anthropic_version
        self._http_post: HttpJsonTransport = http_post if http_post is not None else default_https_json_post

    @property
    def provider_id(self) -> str:
        return self._provider_id

    def __repr__(self) -> str:
        return f"AnthropicByokAdapter(provider_id={self._provider_id!r}, default_model={self._default_model!r})"

    def is_available(self) -> bool:
        return self._key_store.has_key(self._provider_id)

    def info(self) -> AiProviderInfo:
        configured = self.is_available()
        return AiProviderInfo(
            provider_id=self._provider_id,
            kind="byok",
            display_name="Anthropic (BYOK)",
            available=configured,
            default_model=self._default_model,
            requires_api_key=True,
            configured=configured,
            reason=None if configured else "Anthropic BYOK API key is not configured",
        )

    def sample(
        self,
        request: AiSampleRequest,
        *,
        timeout_s: float = DEFAULT_AI_TIMEOUT_S,
    ) -> AiSampleResponse:
        api_key = self._key_store.get_key(self._provider_id)
        if not api_key:
            raise AiProviderUnavailableError(
                "Anthropic BYOK API key is not configured in host keystore",
                code="UNAVAILABLE",
            )
        model = request.model or self._default_model
        max_tokens = request.max_tokens if request.max_tokens is not None else DEFAULT_AI_MAX_TOKENS
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": request.normalized_messages(include_system=False),
        }
        system_prompt = request.combined_system_prompt()
        if system_prompt:
            payload["system"] = system_prompt
        if request.temperature is not None:
            payload["temperature"] = request.temperature

        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": self._anthropic_version,
        }
        try:
            raw = self._http_post(self._endpoint, headers, payload, timeout_s)
        except AiProviderError:
            raise
        except Exception as exc:
            raise AiProviderTransportError(
                _scrub_local_text(f"Anthropic request failed: {exc}", (api_key,))
            ) from None

        resp = _normalize_http_response(raw, secrets=(api_key,))
        body = resp.body
        raw_content = body.get("content")
        if isinstance(raw_content, list):
            text_parts = [
                block["text"]
                for block in raw_content
                if isinstance(block, Mapping) and block.get("type") == "text" and isinstance(block.get("text"), str)
            ]
            text = "".join(text_parts)
        elif isinstance(raw_content, str):
            text = raw_content
        else:
            raise AiProviderTransportError("Anthropic response missing 'content' blocks")

        raw_usage = body.get("usage")
        usage: dict[str, int] = {}
        if isinstance(raw_usage, Mapping):
            in_tok = raw_usage.get("input_tokens")
            out_tok = raw_usage.get("output_tokens")
            if isinstance(in_tok, int) and not isinstance(in_tok, bool):
                usage["input_tokens"] = in_tok
            if isinstance(out_tok, int) and not isinstance(out_tok, bool):
                usage["output_tokens"] = out_tok
            if "input_tokens" in usage and "output_tokens" in usage:
                usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]

        resp_model = body.get("model")
        stop_reason = body.get("stop_reason")
        return AiSampleResponse(
            provider=self._provider_id,
            model=resp_model if isinstance(resp_model, str) and resp_model else model,
            text=text,
            usage=usage,
            finish_reason=str(stop_reason) if stop_reason is not None else None,
        )


class _OpenAiCompatibleByokAdapter:
    """Shared HTTPS-only BYOK implementation for OpenAI-compatible chat completion APIs."""

    def __init__(
        self,
        *,
        provider_id: str,
        display_name: str,
        key_store: HostByokKeyStore,
        endpoint: str,
        default_model: str,
        extra_headers: Mapping[str, str] | None = None,
        http_post: HttpJsonTransport | None = None,
    ) -> None:
        self._provider_id = validate_provider_id(provider_id)
        self._display_name = display_name
        self._key_store = key_store
        self._endpoint = validate_https_endpoint(endpoint)
        self._default_model = default_model
        self._extra_headers = dict(extra_headers) if extra_headers else {}
        self._http_post: HttpJsonTransport = http_post if http_post is not None else default_https_json_post

    @property
    def provider_id(self) -> str:
        return self._provider_id

    def __repr__(self) -> str:
        return f"{type(self).__name__}(provider_id={self._provider_id!r}, default_model={self._default_model!r})"

    def is_available(self) -> bool:
        return self._key_store.has_key(self._provider_id)

    def info(self) -> AiProviderInfo:
        configured = self.is_available()
        return AiProviderInfo(
            provider_id=self._provider_id,
            kind="byok",
            display_name=self._display_name,
            available=configured,
            default_model=self._default_model,
            requires_api_key=True,
            configured=configured,
            reason=None if configured else f"{self._display_name} API key is not configured",
        )

    def sample(
        self,
        request: AiSampleRequest,
        *,
        timeout_s: float = DEFAULT_AI_TIMEOUT_S,
    ) -> AiSampleResponse:
        api_key = self._key_store.get_key(self._provider_id)
        if not api_key:
            raise AiProviderUnavailableError(
                f"{self._display_name} API key is not configured in host keystore",
                code="UNAVAILABLE",
            )
        model = request.model or self._default_model
        max_tokens = request.max_tokens if request.max_tokens is not None else DEFAULT_AI_MAX_TOKENS
        payload: dict[str, Any] = {
            "model": model,
            "messages": request.normalized_messages(include_system=True),
            "max_tokens": max_tokens,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            **self._extra_headers,
        }
        try:
            raw = self._http_post(self._endpoint, headers, payload, timeout_s)
        except AiProviderError:
            raise
        except Exception as exc:
            raise AiProviderTransportError(
                _scrub_local_text(f"{self._provider_id} request failed: {exc}", (api_key,))
            ) from None

        resp = _normalize_http_response(raw, secrets=(api_key,))
        return _normalize_openai_chat_response(
            provider_id=self._provider_id,
            requested_model=model,
            body=resp.body,
        )


class OpenAiByokAdapter(_OpenAiCompatibleByokAdapter):
    """BYOK adapter for OpenAI Chat Completions API (HTTPS-only)."""

    def __init__(
        self,
        *,
        key_store: HostByokKeyStore,
        endpoint: str = DEFAULT_OPENAI_ENDPOINT,
        default_model: str = DEFAULT_OPENAI_MODEL,
        http_post: HttpJsonTransport | None = None,
    ) -> None:
        super().__init__(
            provider_id="openai",
            display_name="OpenAI (BYOK)",
            key_store=key_store,
            endpoint=endpoint,
            default_model=default_model,
            http_post=http_post,
        )


class OpenRouterByokAdapter(_OpenAiCompatibleByokAdapter):
    """BYOK adapter for OpenRouter Chat Completions API (HTTPS-only)."""

    def __init__(
        self,
        *,
        key_store: HostByokKeyStore,
        endpoint: str = DEFAULT_OPENROUTER_ENDPOINT,
        default_model: str = DEFAULT_OPENROUTER_MODEL,
        http_referer: str | None = None,
        app_title: str | None = None,
        http_post: HttpJsonTransport | None = None,
    ) -> None:
        extra: dict[str, str] = {}
        if http_referer:
            extra["HTTP-Referer"] = validate_https_endpoint(http_referer)
        if app_title:
            if _CONTROL_CHARS_RE.search(app_title):
                raise AiProviderConfigError("app_title must not contain control characters")
            extra["X-Title"] = app_title
        super().__init__(
            provider_id="openrouter",
            display_name="OpenRouter (BYOK)",
            key_store=key_store,
            endpoint=endpoint,
            default_model=default_model,
            extra_headers=extra,
            http_post=http_post,
        )


# ============================================================================
# Provider Adapters: Local Loopback (Ollama, LM Studio)
# ============================================================================


class OllamaLocalAdapter:
    """Local Ollama adapter with strict loopback-only URL enforcement."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
        default_model: str = DEFAULT_OLLAMA_MODEL,
        http_post: HttpJsonTransport | None = None,
    ) -> None:
        self._provider_id = "ollama"
        self._base_url = validate_loopback_url(base_url).rstrip("/")
        self._endpoint = validate_loopback_url(f"{self._base_url}/api/chat")
        self._default_model = default_model
        self._http_post: HttpJsonTransport = http_post if http_post is not None else default_loopback_json_post

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def base_url(self) -> str:
        return self._base_url

    def is_available(self) -> bool:
        return True

    def info(self) -> AiProviderInfo:
        return AiProviderInfo(
            provider_id=self._provider_id,
            kind="local",
            display_name="Ollama (Local)",
            available=True,
            default_model=self._default_model,
            requires_api_key=False,
            configured=True,
        )

    def sample(
        self,
        request: AiSampleRequest,
        *,
        timeout_s: float = DEFAULT_AI_TIMEOUT_S,
    ) -> AiSampleResponse:
        model = request.model or self._default_model
        max_tokens = request.max_tokens if request.max_tokens is not None else DEFAULT_AI_MAX_TOKENS
        options: dict[str, Any] = {"num_predict": max_tokens}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        payload: dict[str, Any] = {
            "model": model,
            "messages": request.normalized_messages(include_system=True),
            "stream": False,
            "options": options,
        }
        headers = {"Content-Type": "application/json"}
        try:
            raw = self._http_post(self._endpoint, headers, payload, timeout_s)
        except AiProviderError:
            raise
        except Exception as exc:
            raise AiProviderTransportError(f"Ollama local request failed: {exc}") from None

        resp = _normalize_http_response(raw)
        body = resp.body
        message = body.get("message")
        if isinstance(message, Mapping) and isinstance(message.get("content"), str):
            text = message["content"]
        elif isinstance(body.get("response"), str):
            text = body["response"]
        else:
            raise AiProviderTransportError("Ollama response missing 'message.content'")

        usage: dict[str, int] = {}
        in_tok = body.get("prompt_eval_count")
        out_tok = body.get("eval_count")
        if isinstance(in_tok, int) and not isinstance(in_tok, bool):
            usage["input_tokens"] = in_tok
        if isinstance(out_tok, int) and not isinstance(out_tok, bool):
            usage["output_tokens"] = out_tok
        if "input_tokens" in usage and "output_tokens" in usage:
            usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]

        resp_model = body.get("model")
        done_reason = body.get("done_reason")
        if done_reason is None and body.get("done") is True:
            done_reason = "stop"
        return AiSampleResponse(
            provider=self._provider_id,
            model=resp_model if isinstance(resp_model, str) and resp_model else model,
            text=text,
            usage=usage,
            finish_reason=str(done_reason) if done_reason is not None else None,
        )


class LmStudioLocalAdapter:
    """Local LM Studio (OpenAI-compatible) adapter with strict loopback-only URL enforcement."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_LMSTUDIO_BASE_URL,
        default_model: str = DEFAULT_LMSTUDIO_MODEL,
        http_post: HttpJsonTransport | None = None,
    ) -> None:
        self._provider_id = "lmstudio"
        self._base_url = validate_loopback_url(base_url).rstrip("/")
        self._endpoint = validate_loopback_url(f"{self._base_url}/v1/chat/completions")
        self._default_model = default_model
        self._http_post: HttpJsonTransport = http_post if http_post is not None else default_loopback_json_post

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def base_url(self) -> str:
        return self._base_url

    def is_available(self) -> bool:
        return True

    def info(self) -> AiProviderInfo:
        return AiProviderInfo(
            provider_id=self._provider_id,
            kind="local",
            display_name="LM Studio (Local)",
            available=True,
            default_model=self._default_model,
            requires_api_key=False,
            configured=True,
        )

    def sample(
        self,
        request: AiSampleRequest,
        *,
        timeout_s: float = DEFAULT_AI_TIMEOUT_S,
    ) -> AiSampleResponse:
        model = request.model or self._default_model
        max_tokens = request.max_tokens if request.max_tokens is not None else DEFAULT_AI_MAX_TOKENS
        payload: dict[str, Any] = {
            "model": model,
            "messages": request.normalized_messages(include_system=True),
            "max_tokens": max_tokens,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        headers = {"Content-Type": "application/json"}
        try:
            raw = self._http_post(self._endpoint, headers, payload, timeout_s)
        except AiProviderError:
            raise
        except Exception as exc:
            raise AiProviderTransportError(f"LM Studio local request failed: {exc}") from None

        resp = _normalize_http_response(raw)
        return _normalize_openai_chat_response(
            provider_id=self._provider_id,
            requested_model=model,
            body=resp.body,
        )


# ============================================================================
# Provider Adapter: Future Native Cursor MCP Sampling
# ============================================================================


CursorSamplingCallback = Callable[[AiSampleRequest], AiSampleResponse | Mapping[str, Any]]


class CursorNativeSamplingAdapter:
    """Pluggable adapter stub for future native Cursor MCP sampling.

    Returns clean ``UNAVAILABLE`` status/errors unless an active native Cursor
    sampling callback is explicitly wired by the host.
    """

    def __init__(
        self,
        *,
        sampling_callback: CursorSamplingCallback | None = None,
        default_model: str = "cursor-native",
    ) -> None:
        self._provider_id = "cursor"
        self._sampling_callback = sampling_callback
        self._default_model = default_model

    @property
    def provider_id(self) -> str:
        return self._provider_id

    def set_sampling_callback(self, callback: CursorSamplingCallback | None) -> None:
        self._sampling_callback = callback

    def is_available(self) -> bool:
        return self._sampling_callback is not None

    def info(self) -> AiProviderInfo:
        wired = self._sampling_callback is not None
        return AiProviderInfo(
            provider_id=self._provider_id,
            kind="native",
            display_name="Cursor Native Sampling",
            available=wired,
            default_model=self._default_model,
            requires_api_key=False,
            configured=wired,
            reason=None if wired else "UNAVAILABLE: native Cursor MCP sampling bridge is not connected",
        )

    def sample(
        self,
        request: AiSampleRequest,
        *,
        timeout_s: float = DEFAULT_AI_TIMEOUT_S,
    ) -> AiSampleResponse:
        _ = timeout_s
        cb = self._sampling_callback
        if cb is None:
            raise AiProviderUnavailableError(
                "UNAVAILABLE: native Cursor MCP sampling bridge is not connected",
                code="UNAVAILABLE",
            )
        raw = cb(request)
        if isinstance(raw, AiSampleResponse):
            return raw
        if isinstance(raw, Mapping):
            text = raw.get("text")
            if not isinstance(text, str):
                raise AiProviderTransportError("Cursor native sampling callback returned missing 'text'")
            raw_usage = raw.get("usage")
            usage = (
                {str(k): int(v) for k, v in raw_usage.items() if isinstance(v, int) and not isinstance(v, bool)}
                if isinstance(raw_usage, Mapping)
                else {}
            )
            return AiSampleResponse(
                provider=self._provider_id,
                model=str(raw.get("model") or request.model or self._default_model),
                text=text,
                usage=usage,
                finish_reason=str(raw["finish_reason"]) if raw.get("finish_reason") is not None else None,
            )
        raise AiProviderTransportError("Cursor native sampling callback returned unsupported response type")


# ============================================================================
# Provider Registry
# ============================================================================


class AiProviderRegistry:
    """Thread-safe registry for pluggable host AI sampling providers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._adapters: dict[str, AiProviderAdapter] = {}
        self._default_provider_id: str | None = None

    @property
    def default_provider_id(self) -> str | None:
        with self._lock:
            return self._default_provider_id

    def register(
        self,
        adapter: AiProviderAdapter,
        *,
        default: bool = False,
        replace: bool = False,
    ) -> None:
        pid = validate_provider_id(adapter.provider_id)
        with self._lock:
            if pid in self._adapters and not replace:
                raise AiProviderConfigError(f"AI provider already registered: {pid!r}")
            self._adapters[pid] = adapter
            if default:
                self._default_provider_id = pid

    def unregister(self, provider_id: str) -> bool:
        pid = validate_provider_id(provider_id)
        with self._lock:
            removed = self._adapters.pop(pid, None)
            if removed is None:
                return False
            if self._default_provider_id == pid:
                self._default_provider_id = None
            return True

    def get(self, provider_id: str) -> AiProviderAdapter | None:
        pid = validate_provider_id(provider_id)
        with self._lock:
            return self._adapters.get(pid)

    def has(self, provider_id: str) -> bool:
        pid = validate_provider_id(provider_id)
        with self._lock:
            return pid in self._adapters

    def provider_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._adapters.keys()))

    def set_default(self, provider_id: str | None) -> None:
        with self._lock:
            if provider_id is None:
                self._default_provider_id = None
                return
            pid = validate_provider_id(provider_id)
            if pid not in self._adapters:
                raise AiProviderUnavailableError(f"AI provider not registered: {pid!r}")
            self._default_provider_id = pid

    def resolve(self, provider_id: str | None = None) -> AiProviderAdapter:
        with self._lock:
            if provider_id is not None:
                pid = validate_provider_id(provider_id)
                adapter = self._adapters.get(pid)
                if adapter is None:
                    raise AiProviderUnavailableError(f"AI provider not registered: {pid!r}")
                return adapter

            if self._default_provider_id is not None:
                default_adapter = self._adapters.get(self._default_provider_id)
                if default_adapter is not None:
                    return default_adapter

            for adapter in self._adapters.values():
                if adapter.is_available():
                    return adapter

            if self._adapters:
                return next(iter(self._adapters.values()))
            raise AiProviderUnavailableError("no AI providers are registered")

    def list_providers(self) -> list[AiProviderInfo]:
        with self._lock:
            adapters = [self._adapters[k] for k in sorted(self._adapters.keys())]
        return [adapter.info() for adapter in adapters]


def create_default_ai_provider_registry(
    *,
    key_store: HostByokKeyStore | None = None,
    http_post: HttpJsonTransport | None = None,
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL,
    lmstudio_base_url: str = DEFAULT_LMSTUDIO_BASE_URL,
    cursor_callback: CursorSamplingCallback | None = None,
    default_provider: str | None = None,
) -> AiProviderRegistry:
    """Create an ``AiProviderRegistry`` pre-populated with all built-in host adapters."""
    store = key_store if key_store is not None else HostByokKeyStore()
    registry = AiProviderRegistry()
    registry.register(AnthropicByokAdapter(key_store=store, http_post=http_post))
    registry.register(OpenAiByokAdapter(key_store=store, http_post=http_post))
    registry.register(OpenRouterByokAdapter(key_store=store, http_post=http_post))
    registry.register(OllamaLocalAdapter(base_url=ollama_base_url, http_post=http_post))
    registry.register(LmStudioLocalAdapter(base_url=lmstudio_base_url, http_post=http_post))
    registry.register(CursorNativeSamplingAdapter(sampling_callback=cursor_callback))
    if default_provider is not None:
        registry.set_default(default_provider)
    return registry


__all__ = [
    "AI_SAMPLE_CAPABILITY",
    "AiProviderAdapter",
    "AiProviderConfigError",
    "AiProviderError",
    "AiProviderInfo",
    "AiProviderKind",
    "AiProviderRegistry",
    "AiProviderTransportError",
    "AiProviderUnavailableError",
    "AiProviderValidationError",
    "AiSampleRequest",
    "AiSampleResponse",
    "AnthropicByokAdapter",
    "CursorNativeSamplingAdapter",
    "CursorSamplingCallback",
    "DEFAULT_AI_MAX_RESPONSE_BYTES",
    "DEFAULT_AI_MAX_TOKENS",
    "DEFAULT_AI_TIMEOUT_S",
    "DEFAULT_ANTHROPIC_ENDPOINT",
    "DEFAULT_ANTHROPIC_MODEL",
    "DEFAULT_ANTHROPIC_VERSION",
    "DEFAULT_BYOK_KEY_ACCOUNT",
    "DEFAULT_LMSTUDIO_BASE_URL",
    "DEFAULT_LMSTUDIO_MODEL",
    "DEFAULT_OLLAMA_BASE_URL",
    "DEFAULT_OLLAMA_MODEL",
    "DEFAULT_OPENAI_ENDPOINT",
    "DEFAULT_OPENAI_MODEL",
    "DEFAULT_OPENROUTER_ENDPOINT",
    "DEFAULT_OPENROUTER_MODEL",
    "HOST_BYOK_SERVICE_PREFIX",
    "HostByokKeyStore",
    "HttpJsonResponse",
    "HttpJsonTransport",
    "LmStudioLocalAdapter",
    "MAX_AI_TIMEOUT_S",
    "OllamaLocalAdapter",
    "OpenAiByokAdapter",
    "OpenRouterByokAdapter",
    "create_default_ai_provider_registry",
    "default_https_json_post",
    "default_loopback_json_post",
    "host_byok_service_name",
    "validate_https_endpoint",
    "validate_loopback_url",
    "validate_provider_id",
]
