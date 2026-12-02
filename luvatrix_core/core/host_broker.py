"""Host-mediated outbound MCP (and future AI sampling) broker for Luvatrix apps.

Provides fail-closed, credential-isolated outbound MCP server proxying so
OS-sandboxed apps can invoke user-approved MCP tools without ever seeing
server credentials, environment variables, auth headers, or `~/.cursor/mcp.json`:

- ``CursorMcpConfigLoader``: parses Cursor's ``~/.cursor/mcp.json`` (stdio /
  http / sse definitions) strictly on the host side without auto-exposing any
  server to apps.
- ``McpBrokerAllowlist``: atomic ``0o600`` JSON store tracking explicitly
  opted-in MCP servers (global or app-scoped), fail-closed by default.
- ``McpConsentStore``: atomic ``0o600`` JSON store enforcing per-``(app_id,
  server_name, tool_name)`` consent (``allow`` / ``deny``), revocation
  (``revoke_tool``, ``revoke_server``, ``revoke_app``), and explicit wildcard
  opt-in policy helpers — fail-closed by default.
- ``McpServerTransport`` protocol + ``StdioMcpTransport`` (``shell=False`` via
  ``ProcessGroupSupervisor``) + ``InMemoryMockMcpTransport`` for deterministic
  testing.
- ``OutboundMcpBroker`` + ``register_outbound_mcp_rpcs``: enforces capability
  policy, server opt-in, and per-tool consent BEFORE invoking transport,
  scrubs server credentials from responses/exceptions/audit logs, and emits
  structured audit records compatible with ``JsonlAuditSink`` /
  ``SQLiteAuditSink``.

Structured cleanly with shared host-broker primitives (atomic ``0o600`` JSON
persistence, credential redaction, broker context auth) so ``ai.sample``
provider registration can sit directly alongside outbound MCP in this module.

Stdlib-only; zero eager platform or torch imports.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import json
import math
import os
from pathlib import Path
import re
import select
import sys
import tempfile
import threading
import time
from typing import Any, Literal, Protocol, runtime_checkable
import urllib.parse

from .ai_providers import (
    AI_SAMPLE_CAPABILITY,
    DEFAULT_AI_MAX_TOKENS,
    DEFAULT_AI_TIMEOUT_S,
    MAX_AI_TIMEOUT_S,
    AiProviderAdapter,
    AiProviderConfigError,
    AiProviderError,
    AiProviderInfo,
    AiProviderRegistry,
    AiProviderUnavailableError,
    AiProviderValidationError,
    AiSampleRequest,
    AiSampleResponse,
    HostByokKeyStore,
    validate_provider_id,
)
from .capability_policy import InvalidCapabilityError, ParsedCapability, parse_capability
from .mcp_protocol import MCP_PROTOCOL_VERSION
from .rpc_registry import (
    RpcCapabilityDeniedError,
    RpcHandlerRegistry,
    RpcInvalidParamsError,
    RpcRequest,
)
from .sandbox import PreparedSandboxLaunch, ProcessGroupSupervisor, SandboxPolicy, SupervisedProcess

# ============================================================================
# Shared Host Broker Primitives (reusable across MCP & future AI sampling)
# ============================================================================

MCP_BROKER_SCHEMA_VERSION = 1
MCP_CLIENT_CAPABILITY_PREFIX = "mcp.client"
MCP_SERVER_CAPABILITY_PREFIX = "mcp.server"
MCP_CALL_CAPABILITY = "mcp.call"

OUTBOUND_MCP_RPC_METHODS: tuple[str, ...] = (
    "mcp.list_servers",
    "mcp.list_tools",
    "mcp.call",
)

DEFAULT_MCP_TIMEOUT_S = 30.0
MAX_MCP_TIMEOUT_S = 300.0
DEFAULT_MCP_MAX_RESPONSE_BYTES = 10 * 1024 * 1024

_MCP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_AUTH_SCHEME_VALUE_RE = re.compile(r"(?i)\b(Bearer|Basic|Token)\s+([^\s,;\"'<>]+)")
_ALLOWED_REMOTE_SCHEMES: frozenset[str] = frozenset({"http", "https"})

AuditLogger = Callable[[dict[str, Any]], None]
CapabilityChecker = Callable[[str], bool]
CapabilityGate = Callable[[str, str], bool]
ConsentPromptCallback = Callable[[str, str, str], bool]


class HostBrokerError(RuntimeError):
    """Base error for host-mediated broker services (outbound MCP & AI sampling)."""


class McpBrokerError(HostBrokerError):
    """Base error for outbound MCP broker operations."""


class McpConfigError(McpBrokerError, ValueError):
    """Raised when ``~/.cursor/mcp.json`` or a server definition is malformed."""


class McpStoreError(McpBrokerError, ValueError):
    """Raised when the persisted allowlist or consent store is corrupted or unsupported."""


class McpValidationError(RpcInvalidParamsError, McpBrokerError):
    """Raised when an outbound MCP request carries invalid parameters."""


class McpCapabilityDeniedError(RpcCapabilityDeniedError, McpBrokerError):
    """Raised when an app lacks the required capability for an MCP server/call."""


class McpServerNotOptedInError(RpcCapabilityDeniedError, McpBrokerError):
    """Raised when an app targets an MCP server that is not explicitly opted in."""


class McpConsentDeniedError(RpcCapabilityDeniedError, McpBrokerError):
    """Raised when per-``(app_id, server, tool)`` consent is undecided or denied."""


class McpTransportError(McpBrokerError):
    """Raised when communicating with an outbound MCP server fails."""


class McpToolExecutionError(McpBrokerError):
    """Raised when an outbound MCP server returns a JSON-RPC or tool execution error."""


@dataclass(frozen=True)
class HostBrokerContext:
    """Optional authorization context passed through ``RpcHandlerRegistry.dispatch``."""

    app_id: str | None = None
    granted_capabilities: frozenset[str] | None = None
    capability_checker: CapabilityChecker | None = None


def default_cursor_mcp_config_path() -> Path:
    """Return the default path for Cursor's user MCP configuration (``~/.cursor/mcp.json``)."""
    env_override = os.environ.get("LUVATRIX_CURSOR_MCP_CONFIG_PATH")
    if env_override is not None and env_override.strip():
        return Path(env_override.strip()).expanduser()
    return Path.home() / ".cursor" / "mcp.json"


def _default_luvatrix_config_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Luvatrix"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "Luvatrix"
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "luvatrix"


def default_mcp_allowlist_path() -> Path:
    """Return the platform-appropriate default path for ``mcp-allowlist.json``."""
    env_override = os.environ.get("LUVATRIX_MCP_ALLOWLIST_PATH")
    if env_override is not None and env_override.strip():
        return Path(env_override.strip()).expanduser()
    return _default_luvatrix_config_dir() / "mcp-allowlist.json"


def default_mcp_consent_store_path() -> Path:
    """Return the platform-appropriate default path for ``mcp-consent.json``."""
    env_override = os.environ.get("LUVATRIX_MCP_CONSENT_PATH")
    if env_override is not None and env_override.strip():
        return Path(env_override.strip()).expanduser()
    return _default_luvatrix_config_dir() / "mcp-consent.json"


def _atomic_write_json_0600(
    path: Path,
    payload: Mapping[str, Any],
    *,
    prefix: str = ".luvatrix-broker.",
) -> None:
    """Atomically write JSON to ``path`` with strict ``0o600`` file permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=prefix,
        suffix=".tmp",
    )
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _validate_non_empty_id(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise McpValidationError(f"{field_name} must be a non-empty string")
    if value != value.strip() or _CONTROL_CHARS_RE.search(value):
        raise McpValidationError(f"{field_name} must not contain control characters or surrounding whitespace")
    return value


def _validate_server_name(name: Any, *, error_cls: type[Exception] = McpValidationError) -> str:
    if not isinstance(name, str) or not name or not _MCP_NAME_RE.fullmatch(name):
        raise error_cls(f"invalid MCP server name: {name!r}")
    return name


def _validate_tool_name(name: Any, *, allow_wildcard: bool = False) -> str:
    if allow_wildcard and name == "*":
        return "*"
    if not isinstance(name, str) or not name or not _MCP_NAME_RE.fullmatch(name):
        raise McpValidationError(f"invalid MCP tool name: {name!r}")
    return name


def redact_sensitive_text(text: str, secret_values: Iterable[str] = ()) -> str:
    """Scrub known server secrets and inline auth header tokens from ``text``."""
    if not isinstance(text, str) or not text:
        return ""
    cleaned = text
    # Replace longest secret strings first to prevent partial-match leftovers.
    unique_secrets = sorted(
        {s for s in secret_values if isinstance(s, str) and len(s) >= 4},
        key=len,
        reverse=True,
    )
    for secret in unique_secrets:
        if secret in cleaned:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _AUTH_SCHEME_VALUE_RE.sub(r"\1 [REDACTED]", cleaned)
    return cleaned


def redact_value(value: Any, secret_values: Iterable[str] = ()) -> Any:
    """Recursively scrub known server secrets from JSON-like values."""
    secrets_tuple = tuple(secret_values)
    if isinstance(value, str):
        return redact_sensitive_text(value, secrets_tuple)
    if isinstance(value, list):
        return [redact_value(item, secrets_tuple) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, secrets_tuple) for item in value]
    if isinstance(value, Mapping):
        return {
            redact_sensitive_text(str(k), secrets_tuple): redact_value(v, secrets_tuple)
            for k, v in value.items()
        }
    return value


def redact_argument_keys(
    arguments: Mapping[str, Any] | None,
    secret_values: Iterable[str] = (),
) -> list[str]:
    """Return sorted argument key names ONLY (never raw values) for audit logs."""
    if not arguments:
        return []
    secrets_tuple = tuple(secret_values)
    return sorted(redact_sensitive_text(str(k), secrets_tuple) for k in arguments.keys())


def _extract_broker_context_auth(
    context: Any,
) -> tuple[str | None, Collection[str] | None, CapabilityChecker | None]:
    if context is None:
        return None, None, None
    if isinstance(context, HostBrokerContext):
        return context.app_id, context.granted_capabilities, context.capability_checker
    if isinstance(context, Mapping):
        ctx_app_id = context.get("app_id")
        ctx_grants = context.get("granted_capabilities")
        ctx_checker = context.get("capability_checker")
        return (
            str(ctx_app_id) if isinstance(ctx_app_id, str) else None,
            ctx_grants
            if isinstance(ctx_grants, Collection) and not isinstance(ctx_grants, (str, bytes))
            else None,
            ctx_checker if callable(ctx_checker) else None,
        )
    ctx_app_id = getattr(context, "app_id", None)
    ctx_grants = getattr(context, "granted_capabilities", None)
    has_cap = getattr(context, "has_capability", None)
    ctx_checker = has_cap if callable(has_cap) else getattr(context, "capability_checker", None)
    return (
        str(ctx_app_id) if isinstance(ctx_app_id, str) else None,
        ctx_grants
        if isinstance(ctx_grants, Collection) and not isinstance(ctx_grants, (str, bytes))
        else None,
        ctx_checker if callable(ctx_checker) else None,
    )


# ============================================================================
# Outbound MCP Configuration & Discovery (~/.cursor/mcp.json)
# ============================================================================

_SENSITIVE_KEY_KEYWORDS: tuple[str, ...] = (
    "auth",
    "bearer",
    "cookie",
    "cred",
    "key",
    "pass",
    "private",
    "secret",
    "session",
    "sig",
    "token",
)
_TRIVIAL_ENV_LITERALS: frozenset[str] = frozenset(
    {"true", "false", "yes", "no", "null", "none", "utf-8", "debug", "info", "warn", "warning", "error"}
)


def _is_sensitive_key_name(name: str) -> bool:
    lower = name.lower()
    return any(keyword in lower for keyword in _SENSITIVE_KEY_KEYWORDS)


@dataclass(frozen=True)
class McpServerDefinition:
    """Host-side definition of an MCP server parsed from ``~/.cursor/mcp.json``.

    Credentials (``env``, ``headers``, URL query/userinfo tokens) stay strictly
    inside the host broker and are excluded from ``__repr__`` and
    ``public_summary()``.
    """

    name: str
    transport: Literal["stdio", "http", "sse"]
    command: str | None = None
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    cwd: str | None = None
    url: str | None = None
    headers: tuple[tuple[str, str], ...] = ()
    disabled: bool = False
    source: str = "cursor_mcp_json"

    def __repr__(self) -> str:
        return (
            f"McpServerDefinition(name={self.name!r}, transport={self.transport!r}, "
            f"disabled={self.disabled!r}, source={self.source!r})"
        )

    def env_dict(self) -> dict[str, str]:
        """Return a fresh copy of the server's environment variables (host-only)."""
        return dict(self.env)

    def headers_dict(self) -> dict[str, str]:
        """Return a fresh copy of the server's HTTP headers (host-only)."""
        return dict(self.headers)

    def public_summary(self) -> dict[str, Any]:
        """Return app-safe server metadata containing zero credentials/env/headers/URLs."""
        return {
            "name": self.name,
            "transport": self.transport,
        }

    def secret_values(self) -> tuple[str, ...]:
        """Collect sensitive credential strings belonging to this server for redaction."""
        collected: list[str] = []
        for env_key, val in self.env:
            if not val:
                continue
            if _is_sensitive_key_name(env_key):
                if len(val) >= 4:
                    collected.append(val)
            elif len(val) >= 6 and val.lower() not in _TRIVIAL_ENV_LITERALS:
                collected.append(val)
        for hdr_key, val in self.headers:
            if not val or not _is_sensitive_key_name(hdr_key):
                continue
            collected.append(val)
            parts = val.split(None, 1)
            if len(parts) == 2 and len(parts[1]) >= 4:
                collected.append(parts[1])
        if self.url:
            try:
                split = urllib.parse.urlsplit(self.url)
            except ValueError:
                split = None
            if split is not None:
                if split.username and len(split.username) >= 4:
                    collected.append(split.username)
                if split.password and len(split.password) >= 4:
                    collected.append(split.password)
                if split.query:
                    for qkey, qval in urllib.parse.parse_qsl(split.query, keep_blank_values=False):
                        if qval and len(qval) >= 4 and _is_sensitive_key_name(qkey):
                            collected.append(qval)
        return tuple(dict.fromkeys(collected))


def _validate_remote_url(raw_url: Any, server_name: str) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise McpConfigError(f"MCP server {server_name!r} 'url' must be a non-empty string")
    if raw_url != raw_url.strip() or _CONTROL_CHARS_RE.search(raw_url):
        raise McpConfigError(f"MCP server {server_name!r} 'url' contains invalid whitespace or control chars")
    try:
        parsed = urllib.parse.urlsplit(raw_url)
    except ValueError as exc:
        raise McpConfigError(f"MCP server {server_name!r} has malformed url: {exc}") from exc
    if parsed.scheme.lower() not in _ALLOWED_REMOTE_SCHEMES:
        raise McpConfigError(
            f"MCP server {server_name!r} url scheme must be http or https, got {parsed.scheme!r}"
        )
    if not parsed.hostname:
        raise McpConfigError(f"MCP server {server_name!r} url must include a hostname")
    return raw_url


def _parse_string_map(raw: Any, *, field_name: str, server_name: str, reject_newlines: bool) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, Mapping):
        raise McpConfigError(f"MCP server {server_name!r} {field_name!r} must be an object")
    items: list[tuple[str, str]] = []
    for k, v in raw.items():
        if not isinstance(k, str) or not k:
            raise McpConfigError(f"MCP server {server_name!r} {field_name!r} keys must be non-empty strings")
        if not isinstance(v, str):
            raise McpConfigError(f"MCP server {server_name!r} {field_name!r}[{k!r}] must be a string")
        if "\x00" in k or "\x00" in v:
            raise McpConfigError(f"MCP server {server_name!r} {field_name!r} must not contain NUL bytes")
        if reject_newlines and ("\r" in k or "\n" in k or "\r" in v or "\n" in v):
            raise McpConfigError(f"MCP server {server_name!r} {field_name!r} must not contain CR/LF")
        items.append((k, v))
    return tuple(items)


def _parse_server_entry(
    raw_name: Any,
    raw_entry: Any,
    *,
    source: str,
) -> McpServerDefinition:
    name = _validate_server_name(raw_name, error_cls=McpConfigError)
    if not isinstance(raw_entry, Mapping):
        raise McpConfigError(f"MCP server {name!r} definition must be an object")

    disabled = raw_entry.get("disabled", False)
    if not isinstance(disabled, bool):
        raise McpConfigError(f"MCP server {name!r} 'disabled' must be a boolean")

    has_command = "command" in raw_entry and raw_entry["command"] is not None
    has_url = "url" in raw_entry and raw_entry["url"] is not None
    if has_command and has_url:
        raise McpConfigError(f"MCP server {name!r} cannot specify both 'command' and 'url'")
    if not has_command and not has_url:
        raise McpConfigError(f"MCP server {name!r} must specify either 'command' (stdio) or 'url' (http/sse)")

    raw_kind = raw_entry.get("type", raw_entry.get("transport"))
    if raw_kind is not None and not isinstance(raw_kind, str):
        raise McpConfigError(f"MCP server {name!r} transport type must be a string")
    norm_kind = raw_kind.strip().lower() if isinstance(raw_kind, str) else None

    if has_command:
        if norm_kind not in (None, "stdio"):
            raise McpConfigError(f"MCP server {name!r} with 'command' must use stdio transport, got {raw_kind!r}")
        cmd = raw_entry["command"]
        if not isinstance(cmd, str) or not cmd.strip() or "\x00" in cmd:
            raise McpConfigError(f"MCP server {name!r} 'command' must be a non-empty string")
        raw_args = raw_entry.get("args", [])
        if not isinstance(raw_args, list) or not all(isinstance(a, str) and "\x00" not in a for a in raw_args):
            raise McpConfigError(f"MCP server {name!r} 'args' must be a list of strings")
        env_pairs = _parse_string_map(raw_entry.get("env"), field_name="env", server_name=name, reject_newlines=False)
        cwd = raw_entry.get("cwd")
        if cwd is not None and (not isinstance(cwd, str) or not cwd.strip() or "\x00" in cwd):
            raise McpConfigError(f"MCP server {name!r} 'cwd' must be a non-empty string when provided")
        return McpServerDefinition(
            name=name,
            transport="stdio",
            command=cmd,
            args=tuple(raw_args),
            env=env_pairs,
            cwd=cwd,
            disabled=disabled,
            source=source,
        )

    url = _validate_remote_url(raw_entry["url"], name)
    if norm_kind in (None, ""):
        path_lower = urllib.parse.urlsplit(url).path.lower().rstrip("/")
        transport: Literal["http", "sse"] = "sse" if path_lower.endswith("/sse") else "http"
    elif norm_kind == "sse":
        transport = "sse"
    elif norm_kind in ("http", "streamable-http", "streamable_http", "streamablehttp"):
        transport = "http"
    else:
        raise McpConfigError(f"MCP server {name!r} has unsupported remote transport: {raw_kind!r}")

    header_pairs = _parse_string_map(
        raw_entry.get("headers"),
        field_name="headers",
        server_name=name,
        reject_newlines=True,
    )
    return McpServerDefinition(
        name=name,
        transport=transport,
        url=url,
        headers=header_pairs,
        disabled=disabled,
        source=source,
    )


class CursorMcpConfigLoader:
    """Loads MCP server definitions from Cursor's ``~/.cursor/mcp.json``.

    Parsed definitions are strictly host-internal; servers are NEVER exposed
    to apps unless explicitly opted-in via ``McpBrokerAllowlist``.
    """

    def __init__(self, config_path: str | Path | None = None) -> None:
        self._path = Path(config_path).expanduser() if config_path is not None else default_cursor_mcp_config_path()

    @property
    def path(self) -> Path:
        return self._path

    def load(self, *, missing_ok: bool = True, strict: bool = True) -> dict[str, McpServerDefinition]:
        """Parse and validate server definitions from ``self.path``."""
        if not self._path.exists():
            if missing_ok:
                return {}
            raise FileNotFoundError(f"Cursor MCP config not found: {self._path}")
        if not self._path.is_file():
            raise McpConfigError(f"Cursor MCP config path is not a file: {self._path}")

        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise McpConfigError(f"failed to parse Cursor MCP config {self._path}: {exc}") from exc

        if not isinstance(raw, dict):
            raise McpConfigError("Cursor MCP config root must be a JSON object")

        servers_raw = raw.get("mcpServers")
        if servers_raw is None:
            return {}
        if not isinstance(servers_raw, dict):
            raise McpConfigError("Cursor MCP config 'mcpServers' must be a JSON object")

        parsed: dict[str, McpServerDefinition] = {}
        for srv_name, srv_cfg in servers_raw.items():
            try:
                definition = _parse_server_entry(srv_name, srv_cfg, source=str(self._path))
            except McpConfigError:
                if strict:
                    raise
                continue
            parsed[definition.name] = definition
        return parsed

    def list_discovered_server_names(self, *, missing_ok: bool = True) -> list[str]:
        """Host-side helper returning discovered server names (never directly exposed to apps)."""
        return sorted(self.load(missing_ok=missing_ok).keys())


# ============================================================================
# Outbound MCP Opt-In Allowlist & Per-Tool Consent Store (atomic 0o600 JSON)
# ============================================================================


@dataclass(frozen=True)
class OptedInServerRecord:
    """Persisted host opt-in entry for one MCP server."""

    server_name: str
    allowed_apps: frozenset[str] | None = None  # None => any authorized app
    updated_at_ns: int = 0
    source: str = "user"

    def allows_app(self, app_id: str | None) -> bool:
        if self.allowed_apps is None:
            return True
        if not app_id:
            return False
        return app_id in self.allowed_apps

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed_apps": sorted(self.allowed_apps) if self.allowed_apps is not None else None,
            "updated_at_ns": int(self.updated_at_ns),
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, server_name: str, raw: Any) -> OptedInServerRecord:
        valid_name = _validate_server_name(server_name, error_cls=McpStoreError)
        if not isinstance(raw, dict):
            raise McpStoreError(f"invalid allowlist record for server {valid_name!r}")
        raw_apps = raw.get("allowed_apps")
        if raw_apps is None:
            allowed_apps: frozenset[str] | None = None
        elif isinstance(raw_apps, list) and all(isinstance(a, str) and a.strip() for a in raw_apps):
            allowed_apps = frozenset(raw_apps)
        else:
            raise McpStoreError(f"invalid allowed_apps for server {valid_name!r}")
        updated_at_ns = raw.get("updated_at_ns", 0)
        if isinstance(updated_at_ns, bool) or not isinstance(updated_at_ns, int):
            raise McpStoreError(f"invalid updated_at_ns for server {valid_name!r}")
        source = raw.get("source", "user")
        if not isinstance(source, str) or not source:
            raise McpStoreError(f"invalid source for server {valid_name!r}")
        return cls(
            server_name=valid_name,
            allowed_apps=allowed_apps,
            updated_at_ns=updated_at_ns,
            source=source,
        )


class McpBrokerAllowlist:
    """Host-managed opt-in allowlist for outbound MCP servers (fail-closed, atomic ``0o600`` JSON)."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path).expanduser() if path is not None else None
        self._lock = threading.RLock()
        self._servers: dict[str, OptedInServerRecord] = {}
        self.reload()

    @property
    def path(self) -> Path | None:
        return self._path

    def reload(self) -> None:
        with self._lock:
            if self._path is None or not self._path.exists():
                self._servers = {}
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise McpStoreError(f"failed to load MCP allowlist {self._path}: {exc}") from exc
            if not isinstance(raw, dict):
                raise McpStoreError("MCP allowlist root must be a JSON object")
            if raw.get("schema_version") != MCP_BROKER_SCHEMA_VERSION:
                raise McpStoreError(f"unsupported MCP allowlist schema_version: {raw.get('schema_version')!r}")
            servers_raw = raw.get("opted_in_servers")
            if not isinstance(servers_raw, dict):
                raise McpStoreError("MCP allowlist 'opted_in_servers' must be a JSON object")
            loaded: dict[str, OptedInServerRecord] = {}
            for srv_name, entry_raw in servers_raw.items():
                rec = OptedInServerRecord.from_dict(srv_name, entry_raw)
                loaded[rec.server_name] = rec
            self._servers = loaded

    def opt_in(
        self,
        server_name: str,
        *,
        allowed_apps: Collection[str] | None = None,
        source: str = "user",
    ) -> OptedInServerRecord:
        valid_name = _validate_server_name(server_name)
        if not isinstance(source, str) or not source.strip():
            raise McpValidationError("source must be a non-empty string")
        normalized_apps: frozenset[str] | None = None
        if allowed_apps is not None:
            normalized_apps = frozenset(_validate_non_empty_id(a, "app_id") for a in allowed_apps)
        rec = OptedInServerRecord(
            server_name=valid_name,
            allowed_apps=normalized_apps,
            updated_at_ns=time.time_ns(),
            source=source,
        )
        with self._lock:
            candidate = dict(self._servers)
            candidate[valid_name] = rec
            self._persist(candidate)
            self._servers = candidate
        return rec

    def opt_out(self, server_name: str) -> bool:
        valid_name = _validate_server_name(server_name)
        with self._lock:
            if valid_name not in self._servers:
                return False
            candidate = dict(self._servers)
            del candidate[valid_name]
            self._persist(candidate)
            self._servers = candidate
            return True

    def is_opted_in(self, server_name: str, *, app_id: str | None = None) -> bool:
        if not isinstance(server_name, str) or not server_name:
            return False
        with self._lock:
            rec = self._servers.get(server_name)
            if rec is None:
                return False
            return rec.allows_app(app_id)

    def list_opted_in_servers(self, *, app_id: str | None = None) -> list[str]:
        with self._lock:
            return sorted(
                name
                for name, rec in self._servers.items()
                if (app_id is None and rec.allowed_apps is None)
                or (app_id is not None and rec.allows_app(app_id))
            )

    def _persist(self, servers: Mapping[str, OptedInServerRecord]) -> None:
        if self._path is None:
            return
        payload = {
            "schema_version": MCP_BROKER_SCHEMA_VERSION,
            "opted_in_servers": {
                name: rec.to_dict() for name, rec in sorted(servers.items())
            },
        }
        _atomic_write_json_0600(self._path, payload, prefix=".mcp-allowlist.")


class McpConsentDecision(StrEnum):
    """Per-tool outbound MCP consent state."""

    ALLOW = "allow"
    DENY = "deny"
    UNDECIDED = "undecided"


@dataclass(frozen=True)
class McpConsentGrant:
    """Persisted consent entry for ``(app_id, server_name, tool_name)``."""

    app_id: str
    server_name: str
    tool_name: str
    decision: McpConsentDecision
    updated_at_ns: int
    source: str = "user"
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "decision": str(self.decision),
            "updated_at_ns": int(self.updated_at_ns),
            "source": self.source,
        }
        if self.reason is not None:
            payload["reason"] = self.reason
        return payload

    @classmethod
    def from_dict(cls, app_id: str, server_name: str, tool_name: str, raw: Any) -> McpConsentGrant:
        if not isinstance(raw, dict):
            raise McpStoreError(f"invalid consent record for ({app_id!r}, {server_name!r}, {tool_name!r})")
        decision_raw = raw.get("decision")
        if decision_raw not in (McpConsentDecision.ALLOW, McpConsentDecision.DENY):
            raise McpStoreError(f"invalid consent decision {decision_raw!r}")
        updated_at_ns = raw.get("updated_at_ns", 0)
        if isinstance(updated_at_ns, bool) or not isinstance(updated_at_ns, int):
            raise McpStoreError("invalid updated_at_ns in consent record")
        source = raw.get("source", "user")
        if not isinstance(source, str) or not source:
            raise McpStoreError("invalid source in consent record")
        reason = raw.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise McpStoreError("invalid reason in consent record")
        return cls(
            app_id=app_id,
            server_name=server_name,
            tool_name=tool_name,
            decision=McpConsentDecision(decision_raw),
            updated_at_ns=updated_at_ns,
            source=source,
            reason=reason,
        )


class McpConsentStore:
    """Atomic ``0o600`` JSON store for per-``(app_id, server_name, tool_name)`` MCP consent.

    Fail-closed by default: any tool without an explicit ``ALLOW`` grant (or an
    explicit server-level wildcard opt-in not overridden by a tool-level ``DENY``)
    returns ``UNDECIDED`` / ``False``.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path).expanduser() if path is not None else None
        self._lock = threading.RLock()
        # app_id -> server_name -> tool_name (or "*") -> McpConsentGrant
        self._grants: dict[str, dict[str, dict[str, McpConsentGrant]]] = {}
        self.reload()

    @property
    def path(self) -> Path | None:
        return self._path

    def reload(self) -> None:
        with self._lock:
            if self._path is None or not self._path.exists():
                self._grants = {}
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise McpStoreError(f"failed to load MCP consent store {self._path}: {exc}") from exc
            if not isinstance(raw, dict):
                raise McpStoreError("MCP consent store root must be a JSON object")
            if raw.get("schema_version") != MCP_BROKER_SCHEMA_VERSION:
                raise McpStoreError(f"unsupported MCP consent schema_version: {raw.get('schema_version')!r}")
            apps_raw = raw.get("apps")
            if not isinstance(apps_raw, dict):
                raise McpStoreError("MCP consent store 'apps' must be a JSON object")

            parsed: dict[str, dict[str, dict[str, McpConsentGrant]]] = {}
            for app_id, servers_raw in apps_raw.items():
                if not isinstance(app_id, str) or not app_id.strip():
                    raise McpStoreError(f"invalid app_id key in consent store: {app_id!r}")
                if not isinstance(servers_raw, dict):
                    raise McpStoreError(f"invalid servers map for app {app_id!r}")
                parsed_servers: dict[str, dict[str, McpConsentGrant]] = {}
                for srv_name, tools_raw in servers_raw.items():
                    valid_srv = _validate_server_name(srv_name, error_cls=McpStoreError)
                    if not isinstance(tools_raw, dict):
                        raise McpStoreError(f"invalid tools map for ({app_id!r}, {valid_srv!r})")
                    parsed_tools: dict[str, McpConsentGrant] = {}
                    for tool_name, rec_raw in tools_raw.items():
                        try:
                            valid_tool = _validate_tool_name(tool_name, allow_wildcard=True)
                        except McpValidationError as exc:
                            raise McpStoreError(str(exc)) from exc
                        parsed_tools[valid_tool] = McpConsentGrant.from_dict(
                            app_id, valid_srv, valid_tool, rec_raw
                        )
                    if parsed_tools:
                        parsed_servers[valid_srv] = parsed_tools
                if parsed_servers:
                    parsed[app_id] = parsed_servers
            self._grants = parsed

    def set_consent(
        self,
        app_id: str,
        server_name: str,
        tool_name: str,
        decision: McpConsentDecision | Literal["allow", "deny"],
        *,
        allow_wildcard: bool = False,
        source: str = "user",
        reason: str | None = None,
    ) -> McpConsentGrant:
        valid_app = _validate_non_empty_id(app_id, "app_id")
        valid_srv = _validate_server_name(server_name)
        valid_tool = _validate_tool_name(tool_name, allow_wildcard=allow_wildcard)
        if not isinstance(source, str) or not source.strip():
            raise McpValidationError("source must be a non-empty string")
        dec = McpConsentDecision(decision)
        if dec not in (McpConsentDecision.ALLOW, McpConsentDecision.DENY):
            raise McpValidationError(f"consent decision must be 'allow' or 'deny', got {decision!r}")

        grant = McpConsentGrant(
            app_id=valid_app,
            server_name=valid_srv,
            tool_name=valid_tool,
            decision=dec,
            updated_at_ns=time.time_ns(),
            source=source,
            reason=reason,
        )
        with self._lock:
            candidate = self._clone()
            candidate.setdefault(valid_app, {}).setdefault(valid_srv, {})[valid_tool] = grant
            self._persist(candidate)
            self._grants = candidate
        return grant

    def allow_tool(
        self,
        app_id: str,
        server_name: str,
        tool_name: str,
        *,
        source: str = "user",
        reason: str | None = None,
    ) -> McpConsentGrant:
        """Grant explicit consent for one concrete ``(app_id, server_name, tool_name)``."""
        return self.set_consent(
            app_id,
            server_name,
            tool_name,
            McpConsentDecision.ALLOW,
            allow_wildcard=False,
            source=source,
            reason=reason,
        )

    def deny_tool(
        self,
        app_id: str,
        server_name: str,
        tool_name: str,
        *,
        source: str = "user",
        reason: str | None = None,
    ) -> McpConsentGrant:
        """Record an explicit ``DENY`` for one concrete ``(app_id, server_name, tool_name)``."""
        return self.set_consent(
            app_id,
            server_name,
            tool_name,
            McpConsentDecision.DENY,
            allow_wildcard=False,
            source=source,
            reason=reason,
        )

    def allow_all_tools_for_server(
        self,
        app_id: str,
        server_name: str,
        *,
        source: str = "user",
        reason: str | None = None,
    ) -> McpConsentGrant:
        """Explicit wildcard opt-in allowing all non-denied tools on ``server_name`` for ``app_id``."""
        return self.set_consent(
            app_id,
            server_name,
            "*",
            McpConsentDecision.ALLOW,
            allow_wildcard=True,
            source=source,
            reason=reason,
        )

    def deny_all_tools_for_server(
        self,
        app_id: str,
        server_name: str,
        *,
        source: str = "user",
        reason: str | None = None,
    ) -> McpConsentGrant:
        """Explicit wildcard policy denying all non-allowed tools on ``server_name`` for ``app_id``."""
        return self.set_consent(
            app_id,
            server_name,
            "*",
            McpConsentDecision.DENY,
            allow_wildcard=True,
            source=source,
            reason=reason,
        )

    def revoke_wildcard(self, app_id: str, server_name: str) -> bool:
        """Remove any wildcard ``'*'`` policy entry for ``(app_id, server_name)``."""
        return self._revoke_entry(app_id, server_name, "*", allow_wildcard=True)

    def revoke_tool(self, app_id: str, server_name: str, tool_name: str) -> bool:
        """Revoke consent for one concrete ``(app_id, server_name, tool_name)``."""
        return self._revoke_entry(app_id, server_name, tool_name, allow_wildcard=False)

    def _revoke_entry(
        self,
        app_id: str,
        server_name: str,
        tool_name: str,
        *,
        allow_wildcard: bool,
    ) -> bool:
        valid_app = _validate_non_empty_id(app_id, "app_id")
        valid_srv = _validate_server_name(server_name)
        valid_tool = _validate_tool_name(tool_name, allow_wildcard=allow_wildcard)
        with self._lock:
            srv_map = self._grants.get(valid_app)
            if not srv_map or valid_srv not in srv_map or valid_tool not in srv_map[valid_srv]:
                return False
            candidate = self._clone()
            del candidate[valid_app][valid_srv][valid_tool]
            if not candidate[valid_app][valid_srv]:
                del candidate[valid_app][valid_srv]
            if not candidate[valid_app]:
                del candidate[valid_app]
            self._persist(candidate)
            self._grants = candidate
            return True

    def revoke_server(self, app_id: str, server_name: str) -> int:
        """Revoke all tool grants/denials (including wildcard) for ``(app_id, server_name)``."""
        valid_app = _validate_non_empty_id(app_id, "app_id")
        valid_srv = _validate_server_name(server_name)
        with self._lock:
            srv_map = self._grants.get(valid_app)
            if not srv_map or valid_srv not in srv_map:
                return 0
            candidate = self._clone()
            removed = len(candidate[valid_app].pop(valid_srv))
            if not candidate[valid_app]:
                del candidate[valid_app]
            self._persist(candidate)
            self._grants = candidate
            return removed

    def revoke_app(self, app_id: str) -> int:
        """Revoke all MCP tool consent entries across all servers for ``app_id``."""
        valid_app = _validate_non_empty_id(app_id, "app_id")
        with self._lock:
            srv_map = self._grants.get(valid_app)
            if not srv_map:
                return 0
            candidate = self._clone()
            removed_map = candidate.pop(valid_app)
            removed = sum(len(tools) for tools in removed_map.values())
            self._persist(candidate)
            self._grants = candidate
            return removed

    def get_decision(self, app_id: str, server_name: str, tool_name: str) -> McpConsentDecision:
        """Resolve effective consent for ``(app_id, server_name, tool_name)`` (fail-closed)."""
        if not isinstance(app_id, str) or not app_id or not isinstance(server_name, str) or not server_name:
            return McpConsentDecision.UNDECIDED
        if not isinstance(tool_name, str) or not tool_name:
            return McpConsentDecision.UNDECIDED
        with self._lock:
            tools_map = self._grants.get(app_id, {}).get(server_name)
            if not tools_map:
                return McpConsentDecision.UNDECIDED
            # Exact tool decision always takes precedence over server-level wildcard.
            exact = tools_map.get(tool_name)
            if exact is not None:
                return exact.decision
            wildcard = tools_map.get("*")
            if wildcard is not None:
                return wildcard.decision
            return McpConsentDecision.UNDECIDED

    def is_allowed(self, app_id: str, server_name: str, tool_name: str) -> bool:
        return self.get_decision(app_id, server_name, tool_name) == McpConsentDecision.ALLOW

    def list_grants(self, app_id: str, *, server_name: str | None = None) -> list[McpConsentGrant]:
        with self._lock:
            srv_map = self._grants.get(app_id, {})
            out: list[McpConsentGrant] = []
            for srv in sorted(srv_map.keys()):
                if server_name is not None and srv != server_name:
                    continue
                for tool in sorted(srv_map[srv].keys()):
                    out.append(srv_map[srv][tool])
            return out

    def _clone(self) -> dict[str, dict[str, dict[str, McpConsentGrant]]]:
        return {
            app_id: {srv: dict(tools) for srv, tools in srv_map.items()}
            for app_id, srv_map in self._grants.items()
        }

    def _persist(self, grants: Mapping[str, Mapping[str, Mapping[str, McpConsentGrant]]]) -> None:
        if self._path is None:
            return
        payload = {
            "schema_version": MCP_BROKER_SCHEMA_VERSION,
            "apps": {
                app_id: {
                    srv: {
                        tool: grant.to_dict()
                        for tool, grant in sorted(tools.items())
                    }
                    for srv, tools in sorted(srv_map.items())
                }
                for app_id, srv_map in sorted(grants.items())
            },
        }
        _atomic_write_json_0600(self._path, payload, prefix=".mcp-consent.")


# ============================================================================
# Outbound MCP Transports
# ============================================================================


@dataclass(frozen=True)
class McpToolDescriptor:
    """App-safe description of an outbound MCP tool."""

    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": dict(self.input_schema),
        }


@dataclass(frozen=True)
class McpToolCallResult:
    """Result returned from an outbound MCP ``tools/call`` invocation."""

    content: list[dict[str, Any]]
    is_error: bool = False
    structured_content: Any = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "content": list(self.content),
            "isError": bool(self.is_error),
        }
        if self.structured_content is not None:
            payload["structuredContent"] = self.structured_content
        return payload


@runtime_checkable
class McpServerTransport(Protocol):
    """Pluggable host transport for outbound MCP server communication."""

    def list_tools(
        self,
        server: McpServerDefinition,
        *,
        timeout_s: float = DEFAULT_MCP_TIMEOUT_S,
    ) -> list[McpToolDescriptor]: ...

    def call_tool(
        self,
        server: McpServerDefinition,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        timeout_s: float = DEFAULT_MCP_TIMEOUT_S,
    ) -> McpToolCallResult: ...

    def close(self) -> None: ...


MockToolHandler = Callable[[str, dict[str, Any], McpServerDefinition], McpToolCallResult | Mapping[str, Any]]


class InMemoryMockMcpTransport:
    """Deterministic in-memory ``McpServerTransport`` for offline tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tools: dict[str, list[McpToolDescriptor]] = {}
        self._handlers: dict[str, MockToolHandler] = {}
        self._calls: list[dict[str, Any]] = []

    @property
    def calls(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._calls)

    def register_server(
        self,
        server_name: str,
        *,
        tools: Sequence[McpToolDescriptor] = (),
        handler: MockToolHandler | None = None,
    ) -> None:
        valid_name = _validate_server_name(server_name)
        with self._lock:
            self._tools[valid_name] = list(tools)
            if handler is not None:
                self._handlers[valid_name] = handler

    def list_tools(
        self,
        server: McpServerDefinition,
        *,
        timeout_s: float = DEFAULT_MCP_TIMEOUT_S,
    ) -> list[McpToolDescriptor]:
        with self._lock:
            self._calls.append(
                {
                    "op": "list_tools",
                    "server": server.name,
                    "timeout_s": timeout_s,
                }
            )
            if server.name not in self._tools:
                raise McpTransportError(f"mock MCP server not registered: {server.name!r}")
            return list(self._tools[server.name])

    def call_tool(
        self,
        server: McpServerDefinition,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        timeout_s: float = DEFAULT_MCP_TIMEOUT_S,
    ) -> McpToolCallResult:
        with self._lock:
            self._calls.append(
                {
                    "op": "call_tool",
                    "server": server.name,
                    "tool": tool_name,
                    "argument_keys": sorted(str(k) for k in arguments.keys()),
                    "timeout_s": timeout_s,
                }
            )
            handler = self._handlers.get(server.name)
        if handler is None:
            raise McpTransportError(f"mock MCP server has no call handler: {server.name!r}")
        raw = handler(tool_name, dict(arguments), server)
        if isinstance(raw, McpToolCallResult):
            return raw
        if isinstance(raw, Mapping):
            content = raw.get("content", [])
            return McpToolCallResult(
                content=list(content) if isinstance(content, list) else [{"type": "text", "text": str(content)}],
                is_error=bool(raw.get("isError", False)),
                structured_content=raw.get("structuredContent"),
            )
        return McpToolCallResult(content=[{"type": "text", "text": str(raw)}], is_error=False)

    def close(self) -> None:
        return None


class _StdioServerSession:
    """Single supervised stdio JSON-RPC 2.0 session to an outbound MCP server."""

    def __init__(
        self,
        server: McpServerDefinition,
        supervised: SupervisedProcess,
        *,
        max_response_bytes: int,
    ) -> None:
        self.server = server
        self.supervised = supervised
        self._max_response_bytes = max_response_bytes
        self._next_id = 1
        self._lock = threading.Lock()
        self._initialized = False

    def is_alive(self) -> bool:
        return self.supervised.is_running()

    def ensure_initialized(self, *, timeout_s: float) -> None:
        with self._lock:
            if self._initialized:
                return
            self._request_unlocked(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "luvatrix-host-broker", "version": "1"},
                },
                timeout_s=timeout_s,
            )
            self._send_notification_unlocked("notifications/initialized", {})
            self._initialized = True

    def request(self, method: str, params: Mapping[str, Any], *, timeout_s: float) -> dict[str, Any]:
        with self._lock:
            return self._request_unlocked(method, params, timeout_s=timeout_s)

    def _send_json_unlocked(self, payload: Mapping[str, Any]) -> None:
        stdin = self.supervised.proc.stdin
        if stdin is None:
            raise McpTransportError(f"MCP server {self.server.name!r} stdin is closed")
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        try:
            stdin.write(line)
            stdin.flush()
        except (OSError, ValueError) as exc:
            raise McpTransportError(
                redact_sensitive_text(
                    f"failed writing to MCP server {self.server.name!r}: {exc}",
                    self.server.secret_values(),
                )
            ) from exc

    def _send_notification_unlocked(self, method: str, params: Mapping[str, Any]) -> None:
        self._send_json_unlocked({"jsonrpc": "2.0", "method": method, "params": dict(params)})

    def _readline_with_timeout_unlocked(self, deadline: float) -> str:
        stdout = self.supervised.proc.stdout
        if stdout is None:
            raise McpTransportError(f"MCP server {self.server.name!r} stdout is closed")
        if os.name == "posix":
            remaining = max(0.0, deadline - time.monotonic())
            if remaining <= 0.0:
                raise McpTransportError(f"MCP server {self.server.name!r} timed out")
            ready, _, _ = select.select([stdout], [], [], remaining)
            if not ready:
                raise McpTransportError(f"MCP server {self.server.name!r} timed out")
        line = stdout.readline(self._max_response_bytes + 1)
        if not line:
            raise McpTransportError(f"MCP server {self.server.name!r} closed stdout unexpectedly")
        if len(line.encode("utf-8")) > self._max_response_bytes:
            raise McpTransportError(
                f"MCP server {self.server.name!r} response exceeded max_response_bytes ({self._max_response_bytes})"
            )
        return line

    def _request_unlocked(self, method: str, params: Mapping[str, Any], *, timeout_s: float) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        self._send_json_unlocked(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": dict(params),
            }
        )
        deadline = time.monotonic() + timeout_s
        while True:
            if time.monotonic() > deadline:
                raise McpTransportError(f"MCP server {self.server.name!r} timed out waiting for {method!r}")
            raw_line = self._readline_with_timeout_unlocked(deadline).strip()
            if not raw_line:
                continue
            try:
                msg = json.loads(raw_line)
            except json.JSONDecodeError as exc:
                raise McpTransportError(
                    redact_sensitive_text(
                        f"MCP server {self.server.name!r} emitted invalid JSON: {exc}",
                        self.server.secret_values(),
                    )
                ) from exc
            if not isinstance(msg, dict):
                continue
            if msg.get("id") != req_id:
                # Skip asynchronous server notifications / unrelated responses.
                continue
            if "error" in msg and msg["error"] is not None:
                err_obj = msg["error"]
                err_msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, Mapping) else str(err_obj)
                raise McpToolExecutionError(
                    redact_sensitive_text(
                        f"MCP server {self.server.name!r} returned error for {method!r}: {err_msg}",
                        self.server.secret_values(),
                    )
                )
            result = msg.get("result")
            if not isinstance(result, dict):
                raise McpTransportError(
                    f"MCP server {self.server.name!r} returned non-object result for {method!r}"
                )
            return result

    def close(self) -> None:
        self.supervised.stop(timeout_s=1.0)


class StdioMcpTransport:
    """Host-side stdio MCP transport using ``shell=False`` via ``ProcessGroupSupervisor``."""

    def __init__(
        self,
        *,
        supervisor: ProcessGroupSupervisor | None = None,
        base_env: Mapping[str, str] | None = None,
        max_response_bytes: int = DEFAULT_MCP_MAX_RESPONSE_BYTES,
    ) -> None:
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be a positive integer")
        self._supervisor = supervisor if supervisor is not None else ProcessGroupSupervisor()
        self._base_env = dict(base_env) if base_env is not None else None
        self._max_response_bytes = max_response_bytes
        self._lock = threading.RLock()
        self._sessions: dict[str, _StdioServerSession] = {}

    @property
    def supervisor(self) -> ProcessGroupSupervisor:
        return self._supervisor

    def _get_or_spawn_session(
        self,
        server: McpServerDefinition,
        *,
        timeout_s: float,
    ) -> _StdioServerSession:
        if server.transport != "stdio" or not server.command:
            raise McpTransportError(
                f"StdioMcpTransport cannot connect to {server.transport!r} server {server.name!r}"
            )
        with self._lock:
            existing = self._sessions.get(server.name)
            if existing is not None and existing.is_alive():
                session = existing
            else:
                if existing is not None:
                    existing.close()
                    self._sessions.pop(server.name, None)
                session = self._spawn_session(server)
                self._sessions[server.name] = session

        try:
            session.ensure_initialized(timeout_s=timeout_s)
        except Exception:
            self._drop_session(server.name)
            raise
        return session

    def _spawn_session(self, server: McpServerDefinition) -> _StdioServerSession:
        cwd_path = Path(server.cwd).expanduser().resolve() if server.cwd else Path.cwd()
        env = dict(os.environ if self._base_env is None else self._base_env)
        # Server env secrets live strictly in the host-spawned MCP server process.
        env.update(server.env_dict())
        policy = SandboxPolicy(
            app_id=f"mcp-server.{server.name}",
            app_dir=cwd_path,
            fail_closed=False,
            terminate_timeout_s=1.0,
        )
        prepared = PreparedSandboxLaunch(
            backend_name="mcp-stdio-host",
            command=(server.command or "", *server.args),
            env=env,
            cwd=cwd_path,
            sandboxed=False,
        )
        try:
            supervised = self._supervisor.spawn(
                prepared,
                policy=policy,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise McpTransportError(
                redact_sensitive_text(
                    f"failed to launch stdio MCP server {server.name!r}: {exc}",
                    server.secret_values(),
                )
            ) from exc
        return _StdioServerSession(server, supervised, max_response_bytes=self._max_response_bytes)

    def _drop_session(self, server_name: str) -> None:
        with self._lock:
            session = self._sessions.pop(server_name, None)
        if session is not None:
            session.close()

    def list_tools(
        self,
        server: McpServerDefinition,
        *,
        timeout_s: float = DEFAULT_MCP_TIMEOUT_S,
    ) -> list[McpToolDescriptor]:
        session = self._get_or_spawn_session(server, timeout_s=timeout_s)
        try:
            result = session.request("tools/list", {}, timeout_s=timeout_s)
        except McpTransportError:
            self._drop_session(server.name)
            raise
        raw_tools = result.get("tools", [])
        if not isinstance(raw_tools, list):
            raise McpTransportError(f"MCP server {server.name!r} returned invalid 'tools' list")
        descriptors: list[McpToolDescriptor] = []
        for item in raw_tools:
            if not isinstance(item, Mapping):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name:
                continue
            desc = item.get("description", "")
            schema = item.get("inputSchema", {})
            descriptors.append(
                McpToolDescriptor(
                    name=name,
                    description=str(desc) if desc is not None else "",
                    input_schema=dict(schema) if isinstance(schema, Mapping) else {},
                )
            )
        return descriptors

    def call_tool(
        self,
        server: McpServerDefinition,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        timeout_s: float = DEFAULT_MCP_TIMEOUT_S,
    ) -> McpToolCallResult:
        session = self._get_or_spawn_session(server, timeout_s=timeout_s)
        try:
            result = session.request(
                "tools/call",
                {"name": tool_name, "arguments": dict(arguments)},
                timeout_s=timeout_s,
            )
        except McpTransportError:
            self._drop_session(server.name)
            raise
        raw_content = result.get("content", [])
        if isinstance(raw_content, list):
            content_list = [
                dict(item) if isinstance(item, Mapping) else {"type": "text", "text": str(item)}
                for item in raw_content
            ]
        else:
            content_list = [{"type": "text", "text": str(raw_content)}]
        return McpToolCallResult(
            content=content_list,
            is_error=bool(result.get("isError", False)),
            structured_content=result.get("structuredContent"),
        )

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()
        self._supervisor.stop_all(timeout_s=1.0)


# ============================================================================
# Outbound MCP Capability Matching, Broker & RPC Registration
# ============================================================================


def _parse_mcp_cap_target(capability: str) -> tuple[str, str | None] | None:
    """Extract ``(server_name, tool_name_or_none)`` from ``mcp.client:*`` / ``mcp.server:*``."""
    try:
        parsed: ParsedCapability = parse_capability(capability)
    except InvalidCapabilityError:
        return None
    if parsed.name not in (MCP_CLIENT_CAPABILITY_PREFIX, MCP_SERVER_CAPABILITY_PREFIX):
        return None
    if not parsed.scope:
        return None
    parts = parsed.scope.split(":")
    if len(parts) == 1:
        server = parts[0]
        if not _MCP_NAME_RE.fullmatch(server):
            return None
        return server, None
    if len(parts) == 2:
        server, tool = parts
        if not _MCP_NAME_RE.fullmatch(server) or not _MCP_NAME_RE.fullmatch(tool):
            return None
        return server, tool
    return None


def match_mcp_capability(granted_capability: str, required_capability: str) -> bool:
    """Return ``True`` if ``granted_capability`` satisfies ``required_capability``.

    Accepts canonical ``mcp.client:<server>[:<tool>]`` as well as the
    ``mcp.server:<server>[:<tool>]`` alias. A server-level grant authorizes all
    tools on that server (subject to per-tool consent), whereas a tool-level
    grant authorizes only that exact tool. Unscoped ``mcp.call`` never bypasses
    per-server authorization.
    """
    if granted_capability == required_capability:
        return True
    req_target = _parse_mcp_cap_target(required_capability)
    grant_target = _parse_mcp_cap_target(granted_capability)
    if req_target is None or grant_target is None:
        return False
    req_server, req_tool = req_target
    grant_server, grant_tool = grant_target
    if grant_server != req_server:
        return False
    if grant_tool is None:
        return True
    return req_tool is not None and grant_tool == req_tool


def make_mcp_capability_checker(
    granted_capabilities: Collection[str],
    *,
    require_mcp_call: bool = False,
) -> CapabilityChecker:
    """Build a fail-closed capability checker for outbound MCP capabilities."""
    grants = tuple(str(g) for g in granted_capabilities)

    def _check(required_capability: str) -> bool:
        if require_mcp_call and required_capability != MCP_CALL_CAPABILITY:
            if MCP_CALL_CAPABILITY not in grants:
                return False
        return any(match_mcp_capability(g, required_capability) for g in grants)

    return _check


class OutboundMcpBroker:
    """Host-mediated outbound MCP proxy with opt-in allowlist, per-tool consent, and audit logging."""

    def __init__(
        self,
        *,
        config_loader: CursorMcpConfigLoader | None = None,
        allowlist: McpBrokerAllowlist | None = None,
        consent_store: McpConsentStore | None = None,
        transport: McpServerTransport | None = None,
        servers: Mapping[str, McpServerDefinition] | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
        capability_gate: CapabilityGate | None = None,
        require_call_capability: bool = False,
        consent_prompt: ConsentPromptCallback | None = None,
        audit_logger: AuditLogger | None = None,
        default_timeout_s: float = DEFAULT_MCP_TIMEOUT_S,
        max_timeout_s: float = MAX_MCP_TIMEOUT_S,
    ) -> None:
        if isinstance(default_timeout_s, bool) or not isinstance(default_timeout_s, (int, float)) or default_timeout_s <= 0:
            raise ValueError("default_timeout_s must be > 0")
        if isinstance(max_timeout_s, bool) or not isinstance(max_timeout_s, (int, float)) or max_timeout_s < default_timeout_s:
            raise ValueError("max_timeout_s must be >= default_timeout_s")

        self._config_loader = config_loader
        self._allowlist = allowlist if allowlist is not None else McpBrokerAllowlist()
        self._consent_store = consent_store if consent_store is not None else McpConsentStore()
        self._transport: McpServerTransport = transport if transport is not None else StdioMcpTransport()
        self._explicit_servers: dict[str, McpServerDefinition] = (
            dict(servers) if servers is not None else {}
        )
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )
        self._capability_checker = capability_checker
        self._capability_gate = capability_gate
        self._require_call_capability = bool(require_call_capability)
        self._consent_prompt = consent_prompt
        self._audit_logger = audit_logger
        self._default_timeout_s = float(default_timeout_s)
        self._max_timeout_s = float(max_timeout_s)

    @property
    def allowlist(self) -> McpBrokerAllowlist:
        return self._allowlist

    @property
    def consent_store(self) -> McpConsentStore:
        return self._consent_store

    @property
    def transport(self) -> McpServerTransport:
        return self._transport

    @property
    def has_configured_auth(self) -> bool:
        return (
            self._granted_capabilities is not None
            or self._capability_checker is not None
            or self._capability_gate is not None
        )

    def close(self) -> None:
        self._transport.close()

    def __enter__(self) -> OutboundMcpBroker:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Literal[False]:
        _ = (exc_type, exc, tb)
        self.close()
        return False

    def _load_server_catalog(self) -> dict[str, McpServerDefinition]:
        catalog: dict[str, McpServerDefinition] = {}
        if self._config_loader is not None:
            catalog.update(self._config_loader.load(missing_ok=True))
        catalog.update(self._explicit_servers)
        return catalog

    def _validate_timeout(self, timeout_s: Any) -> float:
        if timeout_s is None:
            return self._default_timeout_s
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise McpValidationError("timeout_s must be a positive number")
        val = float(timeout_s)
        if not math.isfinite(val) or val <= 0:
            raise McpValidationError("timeout_s must be > 0")
        if val > self._max_timeout_s:
            raise McpValidationError(f"timeout_s exceeds limit ({self._max_timeout_s}s)")
        return val

    def resolve_server_capability(
        self,
        params: Mapping[str, Any],
        *,
        prefix: str = MCP_CLIENT_CAPABILITY_PREFIX,
    ) -> str:
        """Resolve canonical server capability from RPC ``params``."""
        if not isinstance(params, Mapping):
            raise McpValidationError("RPC params must be an object")
        server = _validate_server_name(params.get("server"))
        if prefix == MCP_CLIENT_CAPABILITY_PREFIX:
            return parse_capability(f"{MCP_CLIENT_CAPABILITY_PREFIX}:{server}").canonical
        return f"{prefix}:{server}"

    def resolve_call_capabilities(
        self,
        params: Mapping[str, Any],
        *,
        prefix: str = MCP_CLIENT_CAPABILITY_PREFIX,
        require_call_capability: bool = False,
    ) -> tuple[str, ...]:
        """Validate ``mcp.call`` params and resolve required capability strings."""
        server_cap = self.resolve_server_capability(params, prefix=prefix)
        _validate_tool_name(params.get("tool"))
        args = params.get("arguments")
        if args is not None and not isinstance(args, Mapping):
            raise McpValidationError("params.arguments must be a JSON object")
        if require_call_capability or self._require_call_capability:
            return (server_cap, MCP_CALL_CAPABILITY)
        return (server_cap,)

    def _check_single_capability(
        self,
        required_capability: str,
        *,
        app_id: str,
        granted_capabilities: Collection[str] | None,
        capability_checker: CapabilityChecker | None,
    ) -> bool:
        eff_grants = (
            granted_capabilities if granted_capabilities is not None else self._granted_capabilities
        )
        eff_checker = (
            capability_checker if capability_checker is not None else self._capability_checker
        )
        if eff_grants is None and eff_checker is None and self._capability_gate is None:
            return False

        if eff_grants is not None:
            if not make_mcp_capability_checker(eff_grants)(required_capability):
                return False
        if (
            granted_capabilities is not None
            and self._granted_capabilities is not None
            and eff_grants is granted_capabilities
        ):
            if not make_mcp_capability_checker(self._granted_capabilities)(required_capability):
                return False

        if eff_checker is not None and not eff_checker(required_capability):
            return False
        if (
            capability_checker is not None
            and self._capability_checker is not None
            and eff_checker is capability_checker
        ):
            if not self._capability_checker(required_capability):
                return False

        if self._capability_gate is not None and not self._capability_gate(app_id, required_capability):
            return False
        return True

    def _authorize_capability(
        self,
        *,
        method: str,
        app_id: str,
        server_name: str,
        tool_name: str | None,
        granted_capabilities: Collection[str] | None,
        capability_checker: CapabilityChecker | None,
    ) -> None:
        server_cap = parse_capability(f"{MCP_CLIENT_CAPABILITY_PREFIX}:{server_name}").canonical
        tool_cap = (
            parse_capability(f"{MCP_CLIENT_CAPABILITY_PREFIX}:{server_name}:{tool_name}").canonical
            if tool_name is not None
            else None
        )
        # Accept either server-level grant or exact tool-level grant (for call_tool).
        authorized = self._check_single_capability(
            server_cap,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        if not authorized and tool_cap is not None:
            authorized = self._check_single_capability(
                tool_cap,
                app_id=app_id,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )
        if not authorized:
            raise McpCapabilityDeniedError(method, server_cap)

        if tool_name is not None and self._require_call_capability:
            if not self._check_single_capability(
                MCP_CALL_CAPABILITY,
                app_id=app_id,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            ):
                raise McpCapabilityDeniedError(method, MCP_CALL_CAPABILITY)

    def _emit_audit(
        self,
        *,
        action: str,
        app_id: str,
        server: str,
        tool: str | None,
        decision: str,
        duration_ms: float,
        ok: bool,
        argument_keys: list[str] | None = None,
        reason: str | None = None,
        secret_values: Iterable[str] = (),
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, Any] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": app_id,
            "app_id": app_id,
            "server": server,
            "tool": tool,
            "decision": decision,
            "duration_ms": round(max(0.0, float(duration_ms)), 3),
            "ok": bool(ok),
            "argument_keys": list(argument_keys) if argument_keys is not None else [],
            "sensor_type": "",
        }
        if reason is not None:
            entry["reason"] = redact_sensitive_text(reason, secret_values)
        if extra:
            entry.update(redact_value(dict(extra), secret_values))
        self._audit_logger(entry)

    def list_servers(
        self,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> list[str]:
        """Return opted-in server names only (zero credentials/env/headers/URLs)."""
        valid_app = _validate_non_empty_id(app_id, "app_id")
        start = time.perf_counter()
        catalog = self._load_server_catalog()
        opted_in = self._allowlist.list_opted_in_servers(app_id=valid_app)

        has_auth = (
            granted_capabilities is not None
            or capability_checker is not None
            or self.has_configured_auth
        )
        visible: list[str] = []
        for name in opted_in:
            srv = catalog.get(name)
            if srv is None or srv.disabled:
                continue
            if has_auth:
                server_cap = parse_capability(f"{MCP_CLIENT_CAPABILITY_PREFIX}:{name}").canonical
                if not self._check_single_capability(
                    server_cap,
                    app_id=valid_app,
                    granted_capabilities=granted_capabilities,
                    capability_checker=capability_checker,
                ):
                    continue
            visible.append(name)

        self._emit_audit(
            action="mcp.list_servers",
            app_id=valid_app,
            server="*",
            tool=None,
            decision="allowed",
            duration_ms=(time.perf_counter() - start) * 1000.0,
            ok=True,
            extra={"server_count": len(visible)},
        )
        return visible

    def list_tools(
        self,
        app_id: str,
        server_name: str,
        *,
        timeout_s: float | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> list[McpToolDescriptor]:
        """List tools on an opted-in, capability-authorized outbound MCP server."""
        valid_app = _validate_non_empty_id(app_id, "app_id")
        valid_srv = _validate_server_name(server_name)
        eff_timeout = self._validate_timeout(timeout_s)
        start = time.perf_counter()

        # 1. Capability policy check BEFORE opt-in / transport.
        try:
            self._authorize_capability(
                method="mcp.list_tools",
                app_id=valid_app,
                server_name=valid_srv,
                tool_name=None,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )
        except McpCapabilityDeniedError as exc:
            self._emit_audit(
                action="mcp.list_tools",
                app_id=valid_app,
                server=valid_srv,
                tool=None,
                decision="denied_capability",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(exc),
            )
            raise

        # 2. Explicit host allowlist opt-in check BEFORE transport.
        if not self._allowlist.is_opted_in(valid_srv, app_id=valid_app):
            server_cap = f"{MCP_CLIENT_CAPABILITY_PREFIX}:{valid_srv}"
            err = McpServerNotOptedInError(
                "mcp.list_tools",
                server_cap,
                message=f"MCP server {valid_srv!r} is not opted in for outbound broker access",
            )
            self._emit_audit(
                action="mcp.list_tools",
                app_id=valid_app,
                server=valid_srv,
                tool=None,
                decision="denied_not_opted_in",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(err),
            )
            raise err

        # 3. Resolve host server definition.
        catalog = self._load_server_catalog()
        server_def = catalog.get(valid_srv)
        if server_def is None or server_def.disabled:
            err = McpTransportError(f"MCP server {valid_srv!r} is unavailable or disabled")
            self._emit_audit(
                action="mcp.list_tools",
                app_id=valid_app,
                server=valid_srv,
                tool=None,
                decision="error_server_unavailable",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(err),
            )
            raise err

        secrets = server_def.secret_values()
        try:
            raw_tools = self._transport.list_tools(server_def, timeout_s=eff_timeout)
        except McpBrokerError as exc:
            scrubbed_msg = redact_sensitive_text(str(exc), secrets)
            self._emit_audit(
                action="mcp.list_tools",
                app_id=valid_app,
                server=valid_srv,
                tool=None,
                decision="error_transport",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=scrubbed_msg,
                secret_values=secrets,
            )
            raise type(exc)(scrubbed_msg) from None
        except Exception as exc:
            scrubbed_msg = redact_sensitive_text(f"MCP transport error: {exc}", secrets)
            self._emit_audit(
                action="mcp.list_tools",
                app_id=valid_app,
                server=valid_srv,
                tool=None,
                decision="error_transport",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=scrubbed_msg,
                secret_values=secrets,
            )
            raise McpTransportError(scrubbed_msg) from None

        sanitized_tools = [
            McpToolDescriptor(
                name=redact_sensitive_text(t.name, secrets),
                description=redact_sensitive_text(t.description, secrets),
                input_schema=redact_value(t.input_schema, secrets),
            )
            for t in raw_tools
        ]
        self._emit_audit(
            action="mcp.list_tools",
            app_id=valid_app,
            server=valid_srv,
            tool=None,
            decision="allowed",
            duration_ms=(time.perf_counter() - start) * 1000.0,
            ok=True,
            extra={"tool_count": len(sanitized_tools)},
        )
        return sanitized_tools

    def call_tool(
        self,
        app_id: str,
        server_name: str,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> McpToolCallResult:
        """Invoke an outbound MCP tool after capability, opt-in, and per-tool consent checks."""
        valid_app = _validate_non_empty_id(app_id, "app_id")
        valid_srv = _validate_server_name(server_name)
        valid_tool = _validate_tool_name(tool_name)
        if arguments is not None and not isinstance(arguments, Mapping):
            raise McpValidationError("arguments must be a JSON object or None")
        eff_timeout = self._validate_timeout(timeout_s)
        args_dict = dict(arguments) if arguments is not None else {}
        arg_keys = redact_argument_keys(args_dict)
        start = time.perf_counter()

        # 1. Capability policy check BEFORE opt-in / consent / transport.
        try:
            self._authorize_capability(
                method="mcp.call",
                app_id=valid_app,
                server_name=valid_srv,
                tool_name=valid_tool,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )
        except McpCapabilityDeniedError as exc:
            self._emit_audit(
                action="mcp.call",
                app_id=valid_app,
                server=valid_srv,
                tool=valid_tool,
                decision="denied_capability",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                argument_keys=arg_keys,
                reason=str(exc),
            )
            raise

        # 2. Explicit host allowlist opt-in check BEFORE consent / transport.
        if not self._allowlist.is_opted_in(valid_srv, app_id=valid_app):
            server_cap = f"{MCP_CLIENT_CAPABILITY_PREFIX}:{valid_srv}"
            err = McpServerNotOptedInError(
                "mcp.call",
                server_cap,
                message=f"MCP server {valid_srv!r} is not opted in for outbound broker access",
            )
            self._emit_audit(
                action="mcp.call",
                app_id=valid_app,
                server=valid_srv,
                tool=valid_tool,
                decision="denied_not_opted_in",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                argument_keys=arg_keys,
                reason=str(err),
            )
            raise err

        # 3. Per-(app_id, server_name, tool_name) consent check BEFORE transport.
        consent_decision = self._consent_store.get_decision(valid_app, valid_srv, valid_tool)
        if consent_decision == McpConsentDecision.UNDECIDED and self._consent_prompt is not None:
            approved = bool(self._consent_prompt(valid_app, valid_srv, valid_tool))
            if approved:
                self._consent_store.allow_tool(valid_app, valid_srv, valid_tool, source="prompt")
                consent_decision = McpConsentDecision.ALLOW
            else:
                self._consent_store.deny_tool(valid_app, valid_srv, valid_tool, source="prompt")
                consent_decision = McpConsentDecision.DENY

        if consent_decision != McpConsentDecision.ALLOW:
            tool_cap = f"{MCP_CLIENT_CAPABILITY_PREFIX}:{valid_srv}:{valid_tool}"
            err = McpConsentDeniedError(
                "mcp.call",
                tool_cap,
                message=(
                    f"outbound MCP tool consent denied for app={valid_app!r}, "
                    f"server={valid_srv!r}, tool={valid_tool!r} (state={consent_decision})"
                ),
            )
            self._emit_audit(
                action="mcp.call",
                app_id=valid_app,
                server=valid_srv,
                tool=valid_tool,
                decision="denied_consent",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                argument_keys=arg_keys,
                reason=str(err),
            )
            raise err

        # 4. Resolve host server definition & invoke transport.
        catalog = self._load_server_catalog()
        server_def = catalog.get(valid_srv)
        if server_def is None or server_def.disabled:
            err = McpTransportError(f"MCP server {valid_srv!r} is unavailable or disabled")
            self._emit_audit(
                action="mcp.call",
                app_id=valid_app,
                server=valid_srv,
                tool=valid_tool,
                decision="error_server_unavailable",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                argument_keys=arg_keys,
                reason=str(err),
            )
            raise err

        secrets = server_def.secret_values()
        safe_arg_keys = redact_argument_keys(args_dict, secrets)
        try:
            raw_result = self._transport.call_tool(
                server_def,
                valid_tool,
                args_dict,
                timeout_s=eff_timeout,
            )
        except McpBrokerError as exc:
            scrubbed_msg = redact_sensitive_text(str(exc), secrets)
            self._emit_audit(
                action="mcp.call",
                app_id=valid_app,
                server=valid_srv,
                tool=valid_tool,
                decision="error_transport",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                argument_keys=safe_arg_keys,
                reason=scrubbed_msg,
                secret_values=secrets,
            )
            raise type(exc)(scrubbed_msg) from None
        except Exception as exc:
            scrubbed_msg = redact_sensitive_text(f"MCP tool invocation failed: {exc}", secrets)
            self._emit_audit(
                action="mcp.call",
                app_id=valid_app,
                server=valid_srv,
                tool=valid_tool,
                decision="error_transport",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                argument_keys=safe_arg_keys,
                reason=scrubbed_msg,
                secret_values=secrets,
            )
            raise McpTransportError(scrubbed_msg) from None

        sanitized_result = McpToolCallResult(
            content=redact_value(raw_result.content, secrets),
            is_error=bool(raw_result.is_error),
            structured_content=redact_value(raw_result.structured_content, secrets)
            if raw_result.structured_content is not None
            else None,
        )
        self._emit_audit(
            action="mcp.call",
            app_id=valid_app,
            server=valid_srv,
            tool=valid_tool,
            decision="allowed",
            duration_ms=(time.perf_counter() - start) * 1000.0,
            ok=not sanitized_result.is_error,
            argument_keys=safe_arg_keys,
            secret_values=secrets,
        )
        return sanitized_result


def register_outbound_mcp_rpcs(
    registry: RpcHandlerRegistry,
    broker: OutboundMcpBroker,
    *,
    capability_prefix: str = MCP_CLIENT_CAPABILITY_PREFIX,
    require_call_capability: bool = False,
) -> OutboundMcpBroker:
    """Register ``mcp.list_servers``, ``mcp.list_tools``, and ``mcp.call`` on ``RpcHandlerRegistry``."""

    def _resolve_list_tools_cap(params: dict[str, Any]) -> str:
        return broker.resolve_server_capability(params, prefix=capability_prefix)

    def _resolve_call_caps(params: dict[str, Any]) -> tuple[str, ...]:
        return broker.resolve_call_capabilities(
            params,
            prefix=capability_prefix,
            require_call_capability=require_call_capability,
        )

    def _effective_auth(
        request: RpcRequest,
        context: Any,
        verified_caps: Sequence[str],
    ) -> tuple[str, Collection[str] | None, CapabilityChecker | None]:
        ctx_app_id, ctx_grants, ctx_checker = _extract_broker_context_auth(context)
        eff_app_id = _validate_non_empty_id(request.app_id or ctx_app_id, "app_id")
        if ctx_grants is None and ctx_checker is None and not broker.has_configured_auth:
            return eff_app_id, frozenset(verified_caps), None
        return eff_app_id, ctx_grants, ctx_checker

    def _handle_list_servers(request: RpcRequest, context: Any) -> dict[str, Any]:
        ctx_app_id, ctx_grants, ctx_checker = _extract_broker_context_auth(context)
        eff_app_id = _validate_non_empty_id(request.app_id or ctx_app_id, "app_id")
        servers = broker.list_servers(
            eff_app_id,
            granted_capabilities=ctx_grants,
            capability_checker=ctx_checker,
        )
        return {"servers": servers}

    def _handle_list_tools(request: RpcRequest, context: Any) -> dict[str, Any]:
        verified_cap = _resolve_list_tools_cap(request.params)
        eff_app_id, eff_grants, eff_checker = _effective_auth(request, context, (verified_cap,))
        server = str(request.params["server"])
        tools = broker.list_tools(
            eff_app_id,
            server,
            timeout_s=request.params.get("timeout_s"),
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )
        return {
            "server": server,
            "tools": [t.to_dict() for t in tools],
        }

    def _handle_call(request: RpcRequest, context: Any) -> dict[str, Any]:
        verified_caps = _resolve_call_caps(request.params)
        eff_app_id, eff_grants, eff_checker = _effective_auth(request, context, verified_caps)
        server = str(request.params["server"])
        tool = str(request.params["tool"])
        result = broker.call_tool(
            eff_app_id,
            server,
            tool,
            request.params.get("arguments"),
            timeout_s=request.params.get("timeout_s"),
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )
        payload = result.to_dict()
        payload["server"] = server
        payload["tool"] = tool
        return payload

    registry.register_method(
        "mcp.list_servers",
        _handle_list_servers,
        description="List opted-in outbound MCP server names (zero credentials)",
    )
    registry.register_method(
        "mcp.list_tools",
        _handle_list_tools,
        capability_resolver=_resolve_list_tools_cap,
        description="List tools exposed by an opted-in outbound MCP server",
    )
    registry.register_method(
        "mcp.call",
        _handle_call,
        capability_resolver=_resolve_call_caps,
        description="Invoke a consented tool on an opted-in outbound MCP server",
    )
    return broker


# ============================================================================
# Outbound AI Sampling Broker (ai.list_providers / ai.sample)
# ============================================================================

OUTBOUND_AI_RPC_METHODS: tuple[str, ...] = (
    "ai.list_providers",
    "ai.sample",
)

DEFAULT_AI_MAX_TOKENS_CAP = 4096
DEFAULT_AI_RATE_LIMIT_REQUESTS = 30
DEFAULT_AI_RATE_LIMIT_WINDOW_S = 60.0

_API_KEY_HEADER_VALUE_RE = re.compile(r"(?i)\b(x-api-key|api[-_]?key)\s*([:=])\s*([^\s,;\"'<>]+)")


class AiBrokerError(HostBrokerError):
    """Base error for host-mediated outbound AI sampling broker operations."""


class AiValidationError(RpcInvalidParamsError, AiBrokerError):
    """Raised when an ``ai.sample`` request or policy parameter is invalid."""


class AiCapabilityDeniedError(RpcCapabilityDeniedError, AiBrokerError):
    """Raised when an app lacks the required ``ai.sample`` capability."""


class AiProviderNotAllowedError(RpcCapabilityDeniedError, AiBrokerError):
    """Raised when host app policy disallows the requested AI provider."""


class AiRateLimitExceededError(AiBrokerError):
    """Raised when an app exceeds its sliding-window ``ai.sample`` rate limit."""


class AiProviderUnavailableBrokerError(AiBrokerError):
    """Raised when a requested AI provider is unavailable or unconfigured."""

    def __init__(self, message: str, *, code: str = "UNAVAILABLE") -> None:
        super().__init__(message)
        self.code = code


class AiProviderExecutionError(AiBrokerError):
    """Raised when an upstream AI provider fails during sampling (always scrubbed)."""


def _scrub_ai_text(text: str, secret_values: Iterable[str] = ()) -> str:
    cleaned = redact_sensitive_text(text, secret_values)
    return _API_KEY_HEADER_VALUE_RE.sub(r"\1\2[REDACTED]", cleaned)


def match_ai_capability(granted_capability: str, required_capability: str) -> bool:
    """Return ``True`` if ``granted_capability`` satisfies ``required_capability``.

    Unscoped ``ai.sample`` satisfies both ``ai.sample`` and any provider-scoped
    ``ai.sample:<provider>``. A provider-scoped ``ai.sample:<provider>`` grant
    satisfies only that exact provider.
    """
    if granted_capability == required_capability:
        return True
    try:
        req_parsed = parse_capability(required_capability)
        grant_parsed = parse_capability(granted_capability)
    except InvalidCapabilityError:
        return False
    if req_parsed.name != AI_SAMPLE_CAPABILITY or grant_parsed.name != AI_SAMPLE_CAPABILITY:
        return False
    if grant_parsed.scope is None:
        return True
    return req_parsed.scope is not None and grant_parsed.scope == req_parsed.scope


def make_ai_capability_checker(granted_capabilities: Collection[str]) -> CapabilityChecker:
    """Build a fail-closed capability checker for ``ai.sample`` capabilities."""
    grants = tuple(str(g) for g in granted_capabilities)

    def _check(required_capability: str) -> bool:
        return any(match_ai_capability(g, required_capability) for g in grants)

    return _check


@dataclass(frozen=True)
class AiAppPolicy:
    """Per-app policy controlling provider allowlist, ``max_tokens``, and rate limits."""

    allowed_providers: frozenset[str] | None = None
    max_tokens_cap: int | None = None
    rate_limit_requests: int | None = None
    rate_limit_window_s: float | None = None
    clamp_max_tokens: bool = False

    def __post_init__(self) -> None:
        if self.allowed_providers is not None:
            normalized = frozenset(validate_provider_id(p) for p in self.allowed_providers)
            object.__setattr__(self, "allowed_providers", normalized)
        if self.max_tokens_cap is not None:
            if isinstance(self.max_tokens_cap, bool) or not isinstance(self.max_tokens_cap, int) or self.max_tokens_cap <= 0:
                raise AiValidationError("max_tokens_cap must be a positive integer")
        if self.rate_limit_requests is not None:
            if (
                isinstance(self.rate_limit_requests, bool)
                or not isinstance(self.rate_limit_requests, int)
                or self.rate_limit_requests <= 0
            ):
                raise AiValidationError("rate_limit_requests must be a positive integer")
        if self.rate_limit_window_s is not None:
            if (
                isinstance(self.rate_limit_window_s, bool)
                or not isinstance(self.rate_limit_window_s, (int, float))
                or not math.isfinite(float(self.rate_limit_window_s))
                or float(self.rate_limit_window_s) <= 0.0
            ):
                raise AiValidationError("rate_limit_window_s must be a positive number")
            object.__setattr__(self, "rate_limit_window_s", float(self.rate_limit_window_s))


class _SlidingWindowRateLimiter:
    """Thread-safe per-app sliding-window rate limiter with injectable monotonic clock."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check_and_record(self, app_id: str, *, limit: int, window_s: float) -> None:
        now = float(self._clock())
        cutoff = now - window_s
        with self._lock:
            bucket = self._buckets.setdefault(app_id, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                raise AiRateLimitExceededError(
                    f"ai.sample rate limit exceeded for app {app_id!r}: max {limit} requests per {window_s:g}s"
                )
            bucket.append(now)


def _extract_ai_context_auth(
    context: Any,
) -> tuple[str | None, Collection[str] | None, CapabilityChecker | None]:
    ctx_app_id, ctx_grants, ctx_checker = _extract_broker_context_auth(context)
    if ctx_grants is None and ctx_checker is None and context is not None:
        inner = getattr(context, "ctx", None)
        if inner is not None and inner is not context:
            inner_app_id, inner_grants, inner_checker = _extract_broker_context_auth(inner)
            if ctx_app_id is None:
                ctx_app_id = inner_app_id
            ctx_grants = inner_grants
            ctx_checker = inner_checker
    return ctx_app_id, ctx_grants, ctx_checker


class OutboundAiBroker:
    """Host-mediated pluggable ``ai.sample`` broker with strict capability, policy, rate-limit, and secret isolation."""

    def __init__(
        self,
        *,
        registry: AiProviderRegistry,
        key_store: HostByokKeyStore | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
        capability_gate: CapabilityGate | None = None,
        allowed_providers: Collection[str] | None = None,
        app_policies: Mapping[str, AiAppPolicy] | None = None,
        max_tokens_cap: int = DEFAULT_AI_MAX_TOKENS_CAP,
        clamp_max_tokens: bool = False,
        rate_limit_requests: int = DEFAULT_AI_RATE_LIMIT_REQUESTS,
        rate_limit_window_s: float = DEFAULT_AI_RATE_LIMIT_WINDOW_S,
        default_timeout_s: float = DEFAULT_AI_TIMEOUT_S,
        max_timeout_s: float = MAX_AI_TIMEOUT_S,
        audit_logger: AuditLogger | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if isinstance(max_tokens_cap, bool) or not isinstance(max_tokens_cap, int) or max_tokens_cap <= 0:
            raise ValueError("max_tokens_cap must be a positive integer")
        if (
            isinstance(rate_limit_requests, bool)
            or not isinstance(rate_limit_requests, int)
            or rate_limit_requests <= 0
        ):
            raise ValueError("rate_limit_requests must be a positive integer")
        if (
            isinstance(rate_limit_window_s, bool)
            or not isinstance(rate_limit_window_s, (int, float))
            or not math.isfinite(float(rate_limit_window_s))
            or float(rate_limit_window_s) <= 0.0
        ):
            raise ValueError("rate_limit_window_s must be > 0")
        if (
            isinstance(default_timeout_s, bool)
            or not isinstance(default_timeout_s, (int, float))
            or not math.isfinite(float(default_timeout_s))
            or float(default_timeout_s) <= 0.0
        ):
            raise ValueError("default_timeout_s must be > 0")
        if (
            isinstance(max_timeout_s, bool)
            or not isinstance(max_timeout_s, (int, float))
            or not math.isfinite(float(max_timeout_s))
            or float(max_timeout_s) < float(default_timeout_s)
        ):
            raise ValueError("max_timeout_s must be >= default_timeout_s")

        self._registry = registry
        self._key_store = key_store
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )
        self._capability_checker = capability_checker
        self._capability_gate = capability_gate
        self._allowed_providers = (
            frozenset(validate_provider_id(p) for p in allowed_providers)
            if allowed_providers is not None
            else None
        )
        self._lock = threading.RLock()
        self._app_policies: dict[str, AiAppPolicy] = dict(app_policies) if app_policies is not None else {}
        self._max_tokens_cap = int(max_tokens_cap)
        self._clamp_max_tokens = bool(clamp_max_tokens)
        self._rate_limit_requests = int(rate_limit_requests)
        self._rate_limit_window_s = float(rate_limit_window_s)
        self._default_timeout_s = float(default_timeout_s)
        self._max_timeout_s = float(max_timeout_s)
        self._audit_logger = audit_logger
        self._rate_limiter = _SlidingWindowRateLimiter(clock=clock)

    @property
    def registry(self) -> AiProviderRegistry:
        return self._registry

    @property
    def has_configured_auth(self) -> bool:
        return (
            self._granted_capabilities is not None
            or self._capability_checker is not None
            or self._capability_gate is not None
        )

    def set_app_policy(self, app_id: str, policy: AiAppPolicy) -> None:
        valid_app = self._validate_app_id(app_id)
        with self._lock:
            self._app_policies[valid_app] = policy

    def get_app_policy(self, app_id: str) -> AiAppPolicy | None:
        with self._lock:
            return self._app_policies.get(app_id)

    def remove_app_policy(self, app_id: str) -> bool:
        with self._lock:
            return self._app_policies.pop(app_id, None) is not None

    def _validate_app_id(self, app_id: Any) -> str:
        try:
            return _validate_non_empty_id(app_id, "app_id")
        except McpValidationError as exc:
            raise AiValidationError(str(exc)) from None

    def _validate_timeout(self, timeout_s: Any) -> float:
        if timeout_s is None:
            return self._default_timeout_s
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise AiValidationError("timeout_s must be a positive number")
        val = float(timeout_s)
        if not math.isfinite(val) or val <= 0.0:
            raise AiValidationError("timeout_s must be > 0")
        if val > self._max_timeout_s:
            raise AiValidationError(f"timeout_s exceeds limit ({self._max_timeout_s}s)")
        return val

    def _check_single_capability(
        self,
        required_capability: str,
        *,
        app_id: str,
        granted_capabilities: Collection[str] | None,
        capability_checker: CapabilityChecker | None,
    ) -> bool:
        eff_grants = (
            granted_capabilities if granted_capabilities is not None else self._granted_capabilities
        )
        eff_checker = (
            capability_checker if capability_checker is not None else self._capability_checker
        )
        if eff_grants is None and eff_checker is None and self._capability_gate is None:
            return False

        if eff_grants is not None:
            if not make_ai_capability_checker(eff_grants)(required_capability):
                return False
        if (
            granted_capabilities is not None
            and self._granted_capabilities is not None
            and eff_grants is granted_capabilities
        ):
            if not make_ai_capability_checker(self._granted_capabilities)(required_capability):
                return False

        if eff_checker is not None and not eff_checker(required_capability):
            return False
        if (
            capability_checker is not None
            and self._capability_checker is not None
            and eff_checker is capability_checker
        ):
            if not self._capability_checker(required_capability):
                return False

        if self._capability_gate is not None and not self._capability_gate(app_id, required_capability):
            return False
        return True

    def _authorize_capability(
        self,
        *,
        method: str,
        app_id: str,
        provider_id: str | None,
        granted_capabilities: Collection[str] | None,
        capability_checker: CapabilityChecker | None,
    ) -> None:
        authorized = self._check_single_capability(
            AI_SAMPLE_CAPABILITY,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        if not authorized and provider_id is not None:
            scoped_cap = parse_capability(f"{AI_SAMPLE_CAPABILITY}:{provider_id}").canonical
            authorized = self._check_single_capability(
                scoped_cap,
                app_id=app_id,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )
        if not authorized:
            raise AiCapabilityDeniedError(method, AI_SAMPLE_CAPABILITY)

    def _effective_allowed_providers(self, app_id: str) -> frozenset[str] | None:
        policy = self.get_app_policy(app_id)
        if policy is not None and policy.allowed_providers is not None:
            if self._allowed_providers is not None:
                return policy.allowed_providers & self._allowed_providers
            return policy.allowed_providers
        return self._allowed_providers

    def _collect_provider_secrets(self, provider_id: str) -> tuple[str, ...]:
        if self._key_store is None:
            return ()
        try:
            key = self._key_store.get_key(provider_id)
        except Exception:
            return ()
        if isinstance(key, str) and len(key) >= 4:
            return (key,)
        return ()

    def _emit_audit(
        self,
        *,
        action: str,
        app_id: str,
        provider: str,
        decision: str,
        duration_ms: float,
        ok: bool,
        model: str | None = None,
        usage: Mapping[str, int] | None = None,
        reason: str | None = None,
        secret_values: Iterable[str] = (),
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, Any] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": app_id,
            "app_id": app_id,
            "provider": provider,
            "decision": decision,
            "duration_ms": round(max(0.0, float(duration_ms)), 3),
            "ok": bool(ok),
            "sensor_type": "",
        }
        if model is not None:
            entry["model"] = _scrub_ai_text(model, secret_values)
        if usage:
            entry["usage"] = dict(usage)
        if reason is not None:
            entry["reason"] = _scrub_ai_text(reason, secret_values)
        if extra:
            entry.update(redact_value(dict(extra), secret_values))
        self._audit_logger(entry)

    def list_providers(
        self,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> list[AiProviderInfo]:
        """Return app-safe provider availability metadata (NEVER returns raw API keys)."""
        valid_app = self._validate_app_id(app_id)
        start = time.perf_counter()
        allowed_set = self._effective_allowed_providers(valid_app)
        has_auth = (
            granted_capabilities is not None
            or capability_checker is not None
            or self.has_configured_auth
        )

        visible: list[AiProviderInfo] = []
        for provider_info in self._registry.list_providers():
            pid = provider_info.provider_id
            if allowed_set is not None and pid not in allowed_set:
                continue
            if has_auth:
                scoped_cap = parse_capability(f"{AI_SAMPLE_CAPABILITY}:{pid}").canonical
                allowed_by_cap = self._check_single_capability(
                    AI_SAMPLE_CAPABILITY,
                    app_id=valid_app,
                    granted_capabilities=granted_capabilities,
                    capability_checker=capability_checker,
                ) or self._check_single_capability(
                    scoped_cap,
                    app_id=valid_app,
                    granted_capabilities=granted_capabilities,
                    capability_checker=capability_checker,
                )
                if not allowed_by_cap:
                    continue
            visible.append(provider_info)

        self._emit_audit(
            action="ai.list_providers",
            app_id=valid_app,
            provider="*",
            decision="allowed",
            duration_ms=(time.perf_counter() - start) * 1000.0,
            ok=True,
            extra={"provider_count": len(visible)},
        )
        return visible

    def sample(
        self,
        app_id: str,
        request: AiSampleRequest | Mapping[str, Any],
        *,
        timeout_s: float | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> AiSampleResponse:
        """Execute a capability-gated, policy-bounded, secret-scrubbed ``ai.sample`` call."""
        valid_app = self._validate_app_id(app_id)
        start = time.perf_counter()

        if isinstance(request, AiSampleRequest):
            req = request
        elif isinstance(request, Mapping):
            try:
                req = AiSampleRequest.from_params(request)
            except AiProviderValidationError as exc:
                raise AiValidationError(str(exc)) from None
        else:
            raise AiValidationError("request must be an AiSampleRequest or JSON object")

        eff_timeout = self._validate_timeout(timeout_s if timeout_s is not None else req.timeout_s)
        requested_provider = req.provider or self._registry.default_provider_id

        # 1. Fail-closed capability check BEFORE any HostByokKeyStore or provider access.
        try:
            self._authorize_capability(
                method="ai.sample",
                app_id=valid_app,
                provider_id=requested_provider,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )
        except AiCapabilityDeniedError as exc:
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=requested_provider or "*",
                decision="denied_capability",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(exc),
            )
            raise

        # 2. Per-app provider allowlist check BEFORE resolving/invoking provider.
        allowed_providers = self._effective_allowed_providers(valid_app)
        if req.provider is not None and allowed_providers is not None and req.provider not in allowed_providers:
            err = AiProviderNotAllowedError(
                "ai.sample",
                f"{AI_SAMPLE_CAPABILITY}:{req.provider}",
                message=f"AI provider {req.provider!r} is not allowed by host policy for app {valid_app!r}",
            )
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=req.provider,
                decision="denied_provider_policy",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(err),
            )
            raise err

        try:
            adapter: AiProviderAdapter = self._registry.resolve(req.provider)
        except (AiProviderUnavailableError, AiProviderConfigError) as exc:
            err = AiProviderUnavailableBrokerError(str(exc), code=getattr(exc, "code", "UNAVAILABLE"))
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=requested_provider or "*",
                decision="error_unavailable",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(err),
            )
            raise err from None

        resolved_pid = adapter.provider_id
        if allowed_providers is not None and resolved_pid not in allowed_providers:
            err = AiProviderNotAllowedError(
                "ai.sample",
                f"{AI_SAMPLE_CAPABILITY}:{resolved_pid}",
                message=f"AI provider {resolved_pid!r} is not allowed by host policy for app {valid_app!r}",
            )
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=resolved_pid,
                decision="denied_provider_policy",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(err),
            )
            raise err

        # 3. Enforce max_tokens cap (per-app policy or broker default).
        policy = self.get_app_policy(valid_app)
        effective_cap = (
            policy.max_tokens_cap
            if (policy is not None and policy.max_tokens_cap is not None)
            else self._max_tokens_cap
        )
        clamp = policy.clamp_max_tokens if policy is not None else self._clamp_max_tokens
        if req.max_tokens is None:
            effective_req = req.with_max_tokens(min(DEFAULT_AI_MAX_TOKENS, effective_cap))
        elif req.max_tokens > effective_cap:
            if clamp:
                effective_req = req.with_max_tokens(effective_cap)
            else:
                err = AiValidationError(
                    f"max_tokens ({req.max_tokens}) exceeds host cap ({effective_cap})"
                )
                self._emit_audit(
                    action="ai.sample",
                    app_id=valid_app,
                    provider=resolved_pid,
                    decision="denied_max_tokens",
                    duration_ms=(time.perf_counter() - start) * 1000.0,
                    ok=False,
                    reason=str(err),
                )
                raise err
        else:
            effective_req = req

        # 4. Enforce per-app sliding-window rate limit.
        eff_limit = (
            policy.rate_limit_requests
            if (policy is not None and policy.rate_limit_requests is not None)
            else self._rate_limit_requests
        )
        eff_window = (
            policy.rate_limit_window_s
            if (policy is not None and policy.rate_limit_window_s is not None)
            else self._rate_limit_window_s
        )
        try:
            self._rate_limiter.check_and_record(valid_app, limit=eff_limit, window_s=eff_window)
        except AiRateLimitExceededError as exc:
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=resolved_pid,
                decision="denied_rate_limit",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=str(exc),
            )
            raise

        # 5. Invoke provider adapter and scrub all returned data/errors/audit logs.
        secrets = self._collect_provider_secrets(resolved_pid)
        try:
            raw_resp = adapter.sample(effective_req, timeout_s=eff_timeout)
        except AiProviderUnavailableError as exc:
            scrubbed = _scrub_ai_text(str(exc), secrets)
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=resolved_pid,
                decision="error_unavailable",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=scrubbed,
                secret_values=secrets,
            )
            raise AiProviderUnavailableBrokerError(scrubbed, code=exc.code) from None
        except AiProviderValidationError as exc:
            scrubbed = _scrub_ai_text(str(exc), secrets)
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=resolved_pid,
                decision="error_validation",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=scrubbed,
                secret_values=secrets,
            )
            raise AiValidationError(scrubbed) from None
        except Exception as exc:
            scrubbed = _scrub_ai_text(f"AI provider {resolved_pid!r} sampling failed: {exc}", secrets)
            self._emit_audit(
                action="ai.sample",
                app_id=valid_app,
                provider=resolved_pid,
                decision="error_provider",
                duration_ms=(time.perf_counter() - start) * 1000.0,
                ok=False,
                reason=scrubbed,
                secret_values=secrets,
            )
            raise AiProviderExecutionError(scrubbed) from None

        sanitized = AiSampleResponse(
            provider=resolved_pid,
            model=_scrub_ai_text(raw_resp.model, secrets),
            text=_scrub_ai_text(raw_resp.text, secrets),
            usage=dict(raw_resp.usage),
            finish_reason=_scrub_ai_text(raw_resp.finish_reason, secrets)
            if raw_resp.finish_reason is not None
            else None,
        )
        self._emit_audit(
            action="ai.sample",
            app_id=valid_app,
            provider=resolved_pid,
            model=sanitized.model,
            usage=sanitized.usage,
            decision="allowed",
            duration_ms=(time.perf_counter() - start) * 1000.0,
            ok=True,
            secret_values=secrets,
        )
        return sanitized


def register_ai_sample_rpcs(
    registry: RpcHandlerRegistry,
    broker: OutboundAiBroker,
) -> OutboundAiBroker:
    """Register ``ai.list_providers`` and ``ai.sample`` on ``RpcHandlerRegistry``."""

    def _effective_auth(
        request: RpcRequest,
        context: Any,
        verified_caps: Sequence[str],
    ) -> tuple[str, Collection[str] | None, CapabilityChecker | None]:
        ctx_app_id, ctx_grants, ctx_checker = _extract_ai_context_auth(context)
        try:
            eff_app_id = _validate_non_empty_id(request.app_id or ctx_app_id, "app_id")
        except McpValidationError as exc:
            raise AiValidationError(str(exc)) from None
        if ctx_grants is None and ctx_checker is None and not broker.has_configured_auth:
            return eff_app_id, frozenset(verified_caps), None
        return eff_app_id, ctx_grants, ctx_checker

    def _handle_list_providers(request: RpcRequest, context: Any) -> dict[str, Any]:
        ctx_app_id, ctx_grants, ctx_checker = _extract_ai_context_auth(context)
        try:
            eff_app_id = _validate_non_empty_id(request.app_id or ctx_app_id, "app_id")
        except McpValidationError as exc:
            raise AiValidationError(str(exc)) from None
        providers = broker.list_providers(
            eff_app_id,
            granted_capabilities=ctx_grants,
            capability_checker=ctx_checker,
        )
        return {
            "default_provider": broker.registry.default_provider_id,
            "providers": [p.to_dict() for p in providers],
        }

    def _handle_sample(request: RpcRequest, context: Any) -> dict[str, Any]:
        eff_app_id, eff_grants, eff_checker = _effective_auth(request, context, (AI_SAMPLE_CAPABILITY,))
        resp = broker.sample(
            eff_app_id,
            request.params,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )
        return resp.to_dict()

    registry.register_method(
        "ai.list_providers",
        _handle_list_providers,
        description="List host AI sampling providers and availability (zero credentials)",
    )
    registry.register_method(
        "ai.sample",
        _handle_sample,
        capability=AI_SAMPLE_CAPABILITY,
        description="Sample a host-brokered BYOK, local, or native AI provider",
    )
    return broker


__all__ = [
    "AI_SAMPLE_CAPABILITY",
    "AiAppPolicy",
    "AiBrokerError",
    "AiCapabilityDeniedError",
    "AiProviderExecutionError",
    "AiProviderNotAllowedError",
    "AiProviderUnavailableBrokerError",
    "AiRateLimitExceededError",
    "AiValidationError",
    "AuditLogger",
    "CapabilityChecker",
    "CapabilityGate",
    "ConsentPromptCallback",
    "CursorMcpConfigLoader",
    "DEFAULT_AI_MAX_TOKENS_CAP",
    "DEFAULT_AI_RATE_LIMIT_REQUESTS",
    "DEFAULT_AI_RATE_LIMIT_WINDOW_S",
    "DEFAULT_MCP_MAX_RESPONSE_BYTES",
    "DEFAULT_MCP_TIMEOUT_S",
    "HostBrokerContext",
    "HostBrokerError",
    "InMemoryMockMcpTransport",
    "MAX_MCP_TIMEOUT_S",
    "MCP_BROKER_SCHEMA_VERSION",
    "MCP_CALL_CAPABILITY",
    "MCP_CLIENT_CAPABILITY_PREFIX",
    "MCP_SERVER_CAPABILITY_PREFIX",
    "McpBrokerAllowlist",
    "McpBrokerError",
    "McpCapabilityDeniedError",
    "McpConfigError",
    "McpConsentDecision",
    "McpConsentDeniedError",
    "McpConsentGrant",
    "McpConsentStore",
    "McpServerDefinition",
    "McpServerNotOptedInError",
    "McpServerTransport",
    "McpStoreError",
    "McpToolCallResult",
    "McpToolDescriptor",
    "McpToolExecutionError",
    "McpTransportError",
    "McpValidationError",
    "MockToolHandler",
    "OUTBOUND_AI_RPC_METHODS",
    "OUTBOUND_MCP_RPC_METHODS",
    "OptedInServerRecord",
    "OutboundAiBroker",
    "OutboundMcpBroker",
    "StdioMcpTransport",
    "default_cursor_mcp_config_path",
    "default_mcp_allowlist_path",
    "default_mcp_consent_store_path",
    "make_ai_capability_checker",
    "make_mcp_capability_checker",
    "match_ai_capability",
    "match_mcp_capability",
    "redact_argument_keys",
    "redact_sensitive_text",
    "redact_value",
    "register_ai_sample_rpcs",
    "register_outbound_mcp_rpcs",
]
