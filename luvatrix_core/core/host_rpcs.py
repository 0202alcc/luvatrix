"""Host-mediated Tier 2 scoped filesystem and HTTP proxy RPC services.

Provides fail-closed, auditable host RPC handlers so OS-sandboxed child apps
can remain networkless and filesystem-jailed while performing explicitly
authorized Tier 2 operations:

- Scoped filesystem service (`fs.read_file`, `fs.write_file`, `fs.list_dir`,
  `fs.stat`) enforcing `fs.read:<scope>` / `fs.write:<scope>` (or
  `host.fs.full`), strict step-by-step symlink canonicalization, NUL-byte and
  traversal rejection, atomic writes, byte/entry limits, and audit logging.
- Host HTTP proxy (`net.http_request`, `network.fetch`) enforcing
  `network.hosts:<domain[:port]>` (exact or `*.domain` wildcard) / `network.any`,
  strict `http`/`https` scheme validation, per-hop SSRF redirect verification,
  cross-origin secret header stripping, timeout and response size caps,
  injectable transport for offline deterministic testing, and secret-redacted
  audit logging.
- Registration via ``register_host_rpcs(registry, ...)`` on P1-PR0's
  ``RpcHandlerRegistry`` using dynamic ``capability_resolver`` hooks.

Stdlib-only; zero eager platform or torch imports.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
import errno
import math
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
import time
from typing import Any, Literal
import urllib.error
import urllib.parse
import urllib.request

from .capability_policy import InvalidCapabilityError, ParsedCapability, parse_capability
from .rpc_registry import (
    RpcCapabilityDeniedError,
    RpcHandlerRegistry,
    RpcInvalidParamsError,
    RpcRequest,
)

DEFAULT_FS_MAX_READ_BYTES = 16 * 1024 * 1024
DEFAULT_FS_MAX_WRITE_BYTES = 16 * 1024 * 1024
DEFAULT_FS_MAX_LIST_ENTRIES = 10_000

DEFAULT_HTTP_TIMEOUT_S = 15.0
MAX_HTTP_TIMEOUT_S = 120.0
DEFAULT_HTTP_MAX_RESPONSE_BYTES = 10 * 1024 * 1024
DEFAULT_HTTP_MAX_REQUEST_BYTES = 10 * 1024 * 1024
DEFAULT_HTTP_MAX_REDIRECTS = 5
MAX_HTTP_REDIRECTS_CAP = 10

ALLOWED_HTTP_SCHEMES: frozenset[str] = frozenset({"http", "https"})
ALLOWED_HTTP_METHODS: frozenset[str] = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
)
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})

HOST_FS_RPC_METHODS: tuple[str, ...] = (
    "fs.read_file",
    "fs.write_file",
    "fs.list_dir",
    "fs.stat",
)
HOST_NET_RPC_METHODS: tuple[str, ...] = (
    "net.http_request",
    "network.fetch",
)
HOST_RPC_METHODS: tuple[str, ...] = HOST_FS_RPC_METHODS + HOST_NET_RPC_METHODS

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_SENSITIVE_HEADER_EXACT: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "x-access-token",
        "x-csrf-token",
        "x-xsrf-token",
        "x-secret-key",
        "private-token",
        "x-amz-security-token",
    }
)
_SENSITIVE_HEADER_KEYWORDS: tuple[str, ...] = (
    "auth",
    "cookie",
    "token",
    "secret",
    "key",
    "password",
    "passwd",
    "credential",
    "signature",
)
_SENSITIVE_QUERY_KEYWORDS: tuple[str, ...] = (
    "token",
    "secret",
    "key",
    "password",
    "passwd",
    "auth",
    "sig",
    "signature",
    "session",
    "credential",
)
_CROSS_ORIGIN_STRIP_HEADERS: frozenset[str] = frozenset(
    {"authorization", "proxy-authorization", "cookie"}
)

AuditLogger = Callable[[dict[str, Any]], None]
CapabilityChecker = Callable[[str], bool]
CapabilityGate = Callable[[str, str], bool]


class HostRpcError(RuntimeError):
    """Base error for host-mediated Tier 2 filesystem and HTTP proxy services."""


class HostCapabilityDeniedError(RpcCapabilityDeniedError, HostRpcError):
    """Raised when a host-mediated FS or HTTP operation lacks required capability."""


class HostValidationError(RpcInvalidParamsError, HostRpcError):
    """Raised when a host-mediated RPC carries invalid or unsafe parameters."""


class FilesystemScopeError(HostValidationError):
    """Raised when a scoped filesystem request has an invalid scope or path."""


class FilesystemPathEscapeError(FilesystemScopeError):
    """Raised when a path attempts traversal, NUL injection, or symlink escape."""


class FilesystemSizeLimitError(HostValidationError):
    """Raised when a file read or write exceeds configured byte limits."""


class NetworkPolicyError(HostValidationError):
    """Raised when an HTTP request violates URL, scheme, header, redirect, or size policy."""


class NetworkTransportError(HostRpcError):
    """Raised when the underlying HTTP transport fails (timeout, connection error)."""


@dataclass(frozen=True)
class HostRpcContext:
    """Optional authorization context passed through ``RpcHandlerRegistry.dispatch``."""

    app_id: str | None = None
    granted_capabilities: frozenset[str] | None = None
    capability_checker: CapabilityChecker | None = None


@dataclass(frozen=True)
class ValidatedHttpUrl:
    """Canonicalized, policy-validated HTTP(S) URL and its required capability."""

    original_url: str
    canonical_url: str
    scheme: Literal["http", "https"]
    host: str
    port: int
    is_default_port: bool
    required_capability: str

    @property
    def origin(self) -> tuple[str, str, int]:
        return (self.scheme, self.host, self.port)


@dataclass(frozen=True)
class HttpTransportRequest:
    """Single-hop HTTP request passed to an injectable transport callable."""

    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None
    timeout_s: float
    max_response_bytes: int


@dataclass(frozen=True)
class HttpTransportResponse:
    """Single-hop HTTP response returned by a transport callable."""

    status_code: int
    headers: dict[str, str]
    body: bytes
    url: str = ""


HttpTransport = Callable[[HttpTransportRequest], HttpTransportResponse]


def _is_sensitive_header(name: str) -> bool:
    lower = name.lower()
    if lower in _SENSITIVE_HEADER_EXACT:
        return True
    return any(keyword in lower for keyword in _SENSITIVE_HEADER_KEYWORDS)


def redact_headers_for_audit(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Return a copy of HTTP headers with sensitive credentials replaced by ``[REDACTED]``."""
    if not headers:
        return {}
    out: dict[str, str] = {}
    for key, value in headers.items():
        key_str = str(key)
        if _is_sensitive_header(key_str):
            out[key_str] = "[REDACTED]"
        else:
            out[key_str] = str(value)
    return out


def sanitize_url_for_audit(url: str) -> str:
    """Strip any userinfo and redact sensitive query parameters before audit logging."""
    if not isinstance(url, str):
        return ""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return "<invalid-url>"

    netloc = parsed.netloc
    if "@" in netloc:
        _, host_part = netloc.rsplit("@", 1)
        netloc = f"[REDACTED]@{host_part}"

    sanitized_query = ""
    if parsed.query:
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        redacted_pairs: list[tuple[str, str]] = []
        for k, v in pairs:
            lower_k = k.lower()
            if any(token in lower_k for token in _SENSITIVE_QUERY_KEYWORDS):
                redacted_pairs.append((k, "[REDACTED]"))
            else:
                redacted_pairs.append((k, v))
        sanitized_query = urllib.parse.urlencode(redacted_pairs)

    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, sanitized_query, ""))


def _split_host_port_scope(scope: str) -> tuple[str, int | None]:
    if ":" in scope:
        host_part, port_part = scope.rsplit(":", 1)
        return host_part.lower(), int(port_part)
    return scope.lower(), None


def match_fs_capability(granted_capability: str, required_capability: str) -> bool:
    """Return ``True`` if ``granted_capability`` authorizes ``required_capability`` for FS access."""
    try:
        granted = parse_capability(granted_capability)
        required = parse_capability(required_capability)
    except InvalidCapabilityError:
        return False

    if required.name not in ("fs.read", "fs.write") or required.scope is None:
        return False
    if granted.canonical == "host.fs.full":
        return True
    if granted.name != required.name or granted.scope is None:
        return False

    grant_real = Path(os.path.realpath(os.path.expanduser(granted.scope)))
    req_real = Path(os.path.realpath(os.path.expanduser(required.scope)))
    return req_real.is_relative_to(grant_real)


def match_network_capability(granted_capability: str, required_capability: str) -> bool:
    """Return ``True`` if ``granted_capability`` authorizes ``required_capability`` for HTTP access."""
    try:
        granted = parse_capability(granted_capability)
        required = parse_capability(required_capability)
    except InvalidCapabilityError:
        return False

    if required.name != "network.hosts" or required.scope is None:
        return False
    if granted.canonical == "network.any":
        return True
    if granted.name != "network.hosts" or granted.scope is None:
        return False

    grant_host, grant_port = _split_host_port_scope(granted.scope)
    req_host, req_port = _split_host_port_scope(required.scope)

    if grant_port != req_port:
        return False

    if grant_host.startswith("*."):
        base_domain = grant_host[2:]
        return (
            not req_host.startswith("*.")
            and req_host.endswith("." + base_domain)
            and len(req_host) > len(base_domain) + 1
        )
    return req_host == grant_host


def make_host_capability_checker(
    granted_capabilities: Collection[str],
    *,
    audit_logger: AuditLogger | None = None,
    app_id: str | None = None,
) -> CapabilityChecker:
    """Build a fail-closed capability checker supporting scoped FS containment and wildcard hosts."""
    parsed_grants: list[ParsedCapability] = []
    canonical_exact: set[str] = set()
    for raw in granted_capabilities:
        try:
            parsed = parse_capability(raw)
        except InvalidCapabilityError:
            continue
        parsed_grants.append(parsed)
        canonical_exact.add(parsed.canonical)

    def _check(required_capability: str) -> bool:
        try:
            required = parse_capability(required_capability)
        except InvalidCapabilityError:
            allowed = False
            canonical_req = str(required_capability)
        else:
            canonical_req = required.canonical
            if canonical_req in canonical_exact:
                allowed = True
            elif required.name in ("fs.read", "fs.write"):
                allowed = any(
                    match_fs_capability(g.canonical, canonical_req) for g in parsed_grants
                )
            elif required.name == "network.hosts":
                allowed = any(
                    match_network_capability(g.canonical, canonical_req) for g in parsed_grants
                )
            else:
                allowed = False

        if audit_logger is not None and not allowed:
            audit_logger(
                {
                    "ts_ns": time.time_ns(),
                    "action": "host_rpc.capability_check",
                    "actor": app_id or "host_rpc",
                    "app_id": app_id or "",
                    "capability": canonical_req,
                    "status": "DENIED",
                    "sensor_type": "",
                }
            )
        return allowed

    return _check


def validate_http_url(url: str) -> ValidatedHttpUrl:
    """Validate an HTTP(S) URL and compute its canonical form and required capability."""
    if not isinstance(url, str) or not url:
        raise NetworkPolicyError("URL must be a non-empty string")
    if url != url.strip() or _CONTROL_CHARS_RE.search(url):
        raise NetworkPolicyError("URL must not contain control characters or surrounding whitespace")

    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise NetworkPolicyError(f"malformed URL: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_HTTP_SCHEMES:
        raise NetworkPolicyError(
            f"unsupported URL scheme {parsed.scheme!r}; only 'http' and 'https' are allowed"
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise NetworkPolicyError("URL userinfo credentials are not allowed")

    raw_host = parsed.hostname
    if not raw_host:
        raise NetworkPolicyError("URL must include a hostname")
    if raw_host.endswith(".."):
        raise NetworkPolicyError(f"invalid hostname in URL: {raw_host!r}")
    host = raw_host.rstrip(".").lower()
    if not host or "*" in host:
        raise NetworkPolicyError(f"URL must include a valid concrete hostname: {raw_host!r}")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise NetworkPolicyError(f"invalid port in URL: {exc}") from exc

    default_port = 443 if scheme == "https" else 80
    effective_port = explicit_port if explicit_port is not None else default_port
    if effective_port < 1 or effective_port > 65535:
        raise NetworkPolicyError(f"URL port out of range: {effective_port}")
    is_default_port = effective_port == default_port

    scope = host if is_default_port else f"{host}:{effective_port}"
    try:
        cap = parse_capability(f"network.hosts:{scope}")
    except InvalidCapabilityError as exc:
        raise NetworkPolicyError(f"invalid target host {host!r}: {exc}") from exc

    canonical_netloc = host if is_default_port else f"{host}:{effective_port}"
    canonical_url = urllib.parse.urlunsplit(
        (scheme, canonical_netloc, parsed.path, parsed.query, "")
    )
    return ValidatedHttpUrl(
        original_url=url,
        canonical_url=canonical_url,
        scheme=scheme,  # type: ignore[arg-type]
        host=host,
        port=effective_port,
        is_default_port=is_default_port,
        required_capability=cap.canonical,
    )


def _check_authorization(
    *,
    method: str,
    required_capability: str,
    app_id: str | None,
    granted_capabilities: Collection[str] | None,
    capability_checker: CapabilityChecker | None,
    capability_gate: CapabilityGate | None,
) -> None:
    """Fail-closed authorization check across grant set, checker, and gate."""
    if granted_capabilities is None and capability_checker is None and capability_gate is None:
        raise HostCapabilityDeniedError(method, required_capability)

    if granted_capabilities is not None:
        checker = make_host_capability_checker(granted_capabilities)
        if not checker(required_capability):
            raise HostCapabilityDeniedError(method, required_capability)

    if capability_checker is not None and not capability_checker(required_capability):
        raise HostCapabilityDeniedError(method, required_capability)

    if capability_gate is not None and not capability_gate(app_id or "", required_capability):
        raise HostCapabilityDeniedError(method, required_capability)


def _extract_context_auth(
    context: Any,
) -> tuple[str | None, Collection[str] | None, CapabilityChecker | None]:
    if context is None:
        return None, None, None
    if isinstance(context, HostRpcContext):
        return context.app_id, context.granted_capabilities, context.capability_checker
    if isinstance(context, Mapping):
        ctx_app_id = context.get("app_id")
        ctx_grants = context.get("granted_capabilities")
        ctx_checker = context.get("capability_checker")
        return (
            str(ctx_app_id) if isinstance(ctx_app_id, str) else None,
            ctx_grants if isinstance(ctx_grants, Collection) and not isinstance(ctx_grants, (str, bytes)) else None,
            ctx_checker if callable(ctx_checker) else None,
        )

    ctx_app_id = getattr(context, "app_id", None)
    ctx_grants = getattr(context, "granted_capabilities", None)
    has_cap = getattr(context, "has_capability", None)
    ctx_checker = has_cap if callable(has_cap) else getattr(context, "capability_checker", None)
    return (
        str(ctx_app_id) if isinstance(ctx_app_id, str) else None,
        ctx_grants if isinstance(ctx_grants, Collection) and not isinstance(ctx_grants, (str, bytes)) else None,
        ctx_checker if callable(ctx_checker) else None,
    )


class ScopedFilesystemService:
    """Host-mediated Tier 2 scoped filesystem service (`fs.read:<scope>`, `fs.write:<scope>`)."""

    def __init__(
        self,
        *,
        max_read_bytes: int = DEFAULT_FS_MAX_READ_BYTES,
        max_write_bytes: int = DEFAULT_FS_MAX_WRITE_BYTES,
        max_list_entries: int = DEFAULT_FS_MAX_LIST_ENTRIES,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
        capability_gate: CapabilityGate | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        if isinstance(max_read_bytes, bool) or not isinstance(max_read_bytes, int) or max_read_bytes <= 0:
            raise ValueError("max_read_bytes must be a positive integer")
        if isinstance(max_write_bytes, bool) or not isinstance(max_write_bytes, int) or max_write_bytes <= 0:
            raise ValueError("max_write_bytes must be a positive integer")
        if isinstance(max_list_entries, bool) or not isinstance(max_list_entries, int) or max_list_entries <= 0:
            raise ValueError("max_list_entries must be a positive integer")
        self._max_read_bytes = max_read_bytes
        self._max_write_bytes = max_write_bytes
        self._max_list_entries = max_list_entries
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )
        self._capability_checker = capability_checker
        self._capability_gate = capability_gate
        self._audit_logger = audit_logger

    @property
    def max_read_bytes(self) -> int:
        return self._max_read_bytes

    @property
    def max_write_bytes(self) -> int:
        return self._max_write_bytes

    @property
    def max_list_entries(self) -> int:
        return self._max_list_entries

    @property
    def has_configured_auth(self) -> bool:
        return (
            self._granted_capabilities is not None
            or self._capability_checker is not None
            or self._capability_gate is not None
        )

    def resolve_capability(self, mode: Literal["read", "write"], params: Mapping[str, Any]) -> str:
        """Resolve the canonical ``fs.<mode>:<scope>`` capability from RPC ``params``."""
        if not isinstance(params, Mapping):
            raise FilesystemScopeError("RPC params must be an object")
        scope = params.get("scope")
        return self._normalize_scope_capability(mode, scope)[0]

    def resolve_read_capability(self, params: Mapping[str, Any]) -> str:
        return self.resolve_capability("read", params)

    def resolve_write_capability(self, params: Mapping[str, Any]) -> str:
        return self.resolve_capability("write", params)

    def _normalize_scope_capability(
        self,
        mode: Literal["read", "write"],
        scope: Any,
    ) -> tuple[str, str]:
        if not isinstance(scope, str) or not scope:
            raise FilesystemScopeError("params.scope must be a non-empty string")
        if "\x00" in scope:
            raise FilesystemPathEscapeError("scope must not contain NUL bytes")
        if _CONTROL_CHARS_RE.search(scope):
            raise FilesystemScopeError("scope must not contain control characters")
        try:
            parsed = parse_capability(f"fs.{mode}:{scope}")
        except InvalidCapabilityError as exc:
            raise FilesystemScopeError(str(exc)) from exc
        if parsed.scope is None:
            raise FilesystemScopeError(f"capability fs.{mode} requires a scope")
        return parsed.canonical, parsed.scope

    def _authorize(
        self,
        *,
        method: str,
        required_capability: str,
        scope: str,
        rel_path: str,
        app_id: str | None,
        granted_capabilities: Collection[str] | None,
        capability_checker: CapabilityChecker | None,
    ) -> None:
        eff_grants = (
            granted_capabilities if granted_capabilities is not None else self._granted_capabilities
        )
        eff_checker = (
            capability_checker if capability_checker is not None else self._capability_checker
        )
        try:
            _check_authorization(
                method=method,
                required_capability=required_capability,
                app_id=app_id,
                granted_capabilities=eff_grants,
                capability_checker=eff_checker,
                capability_gate=self._capability_gate,
            )
            if (
                granted_capabilities is not None
                and self._granted_capabilities is not None
                and eff_grants is granted_capabilities
            ):
                _check_authorization(
                    method=method,
                    required_capability=required_capability,
                    app_id=app_id,
                    granted_capabilities=self._granted_capabilities,
                    capability_checker=None,
                    capability_gate=None,
                )
            if (
                capability_checker is not None
                and self._capability_checker is not None
                and eff_checker is capability_checker
            ):
                _check_authorization(
                    method=method,
                    required_capability=required_capability,
                    app_id=app_id,
                    granted_capabilities=None,
                    capability_checker=self._capability_checker,
                    capability_gate=None,
                )
        except HostCapabilityDeniedError as exc:
            self._emit_audit(
                action=method,
                app_id=app_id,
                capability=required_capability,
                scope=scope,
                path=rel_path,
                status="DENIED",
                reason=str(exc),
            )
            raise

    def _resolve_scope_root(self, canonical_scope: str) -> Path:
        expanded = Path(os.path.expanduser(canonical_scope))
        scope_root = Path(os.path.realpath(expanded))
        if not scope_root.exists():
            raise FilesystemScopeError(f"scope directory does not exist: {canonical_scope!r}")
        if not scope_root.is_dir():
            raise FilesystemScopeError(f"scope path is not a directory: {canonical_scope!r}")
        return scope_root

    def _resolve_target(
        self,
        canonical_scope: str,
        raw_path: Any,
        *,
        allow_root: bool,
        reject_final_symlink: bool = False,
    ) -> tuple[Path, Path, str]:
        if not isinstance(raw_path, str):
            raise FilesystemPathEscapeError("params.path must be a string")
        if "\x00" in raw_path:
            raise FilesystemPathEscapeError("path must not contain NUL bytes")
        if "\\" in raw_path:
            raise FilesystemPathEscapeError("path must use POSIX '/' separators without backslashes")

        scope_root = self._resolve_scope_root(canonical_scope)
        expanded_scope = Path(os.path.expanduser(canonical_scope))

        if raw_path in ("", ".", "./"):
            if allow_root:
                return scope_root, scope_root, ""
            raise FilesystemPathEscapeError("path must reference a file inside scope")

        # Reject '..' segments anywhere before any path manipulation.
        if ".." in raw_path.split("/"):
            raise FilesystemPathEscapeError(f"path traversal '..' rejected: {raw_path!r}")

        if raw_path.startswith("/") or PureWindowsPath(raw_path).drive:
            candidate = Path(raw_path)
            if candidate.is_relative_to(expanded_scope):
                rel_posix = candidate.relative_to(expanded_scope).as_posix()
            elif candidate.is_relative_to(scope_root):
                rel_posix = candidate.relative_to(scope_root).as_posix()
            else:
                raise FilesystemPathEscapeError(f"absolute path escapes scope: {raw_path!r}")
            if rel_posix == ".":
                if allow_root:
                    return scope_root, scope_root, ""
                raise FilesystemPathEscapeError("path must reference a file inside scope")
        else:
            rel_posix = raw_path[2:] if raw_path.startswith("./") else raw_path
            if allow_root:
                rel_posix = rel_posix.rstrip("/")
            elif rel_posix.endswith("/"):
                raise FilesystemPathEscapeError(f"file path must not end with '/': {raw_path!r}")
            if not rel_posix:
                if allow_root:
                    return scope_root, scope_root, ""
                raise FilesystemPathEscapeError("path must reference a file inside scope")

        parts = rel_posix.split("/")
        for part in parts:
            if part in ("", ".", ".."):
                raise FilesystemPathEscapeError(f"invalid path segment in {raw_path!r}")

        # Step-by-step parent and symlink containment verification.
        current = scope_root
        for part in parts:
            current = current / part
            try:
                if os.path.islink(current):
                    try:
                        os.stat(current)
                    except OSError as exc:
                        if exc.errno == errno.ELOOP:
                            raise FilesystemPathEscapeError(
                                f"symlink loop rejected: {raw_path!r}"
                            ) from exc
                real_step = Path(os.path.realpath(current))
            except FilesystemPathEscapeError:
                raise
            except (OSError, RuntimeError) as exc:
                raise FilesystemPathEscapeError(f"failed to canonicalize path {raw_path!r}: {exc}") from exc

            if not real_step.is_relative_to(scope_root):
                raise FilesystemPathEscapeError(f"symlink or path escapes scope: {raw_path!r}")
            if not allow_root and real_step == scope_root:
                raise FilesystemPathEscapeError(f"path resolves to scope root: {raw_path!r}")

        if reject_final_symlink and os.path.islink(current):
            raise FilesystemPathEscapeError(f"refusing to write through symlink: {raw_path!r}")

        real_target = Path(os.path.realpath(current))
        if not real_target.is_relative_to(scope_root):
            raise FilesystemPathEscapeError(f"canonical path escapes scope: {raw_path!r}")
        if not allow_root and real_target == scope_root:
            raise FilesystemPathEscapeError(f"canonical path resolves to scope root: {raw_path!r}")

        normalized_rel = "/".join(parts)
        return scope_root, current, normalized_rel

    def _emit_audit(
        self,
        *,
        action: str,
        app_id: str | None,
        capability: str,
        scope: str,
        path: str,
        status: Literal["OK", "DENIED", "ERROR"],
        reason: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, Any] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": app_id or "host_rpc",
            "app_id": app_id or "",
            "capability": capability,
            "scope": scope,
            "path": path,
            "status": status,
            "sensor_type": "",
        }
        if reason is not None:
            entry["reason"] = reason
        if extra:
            entry.update(extra)
        self._audit_logger(entry)

    def read_file(
        self,
        scope: str,
        path: str,
        *,
        encoding: str = "utf-8",
        max_bytes: int | None = None,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Read a file within ``scope``, enforcing ``fs.read:<scope>`` and size limits."""
        required_cap, canonical_scope = self._normalize_scope_capability("read", scope)
        path_label = path if isinstance(path, str) else ""
        self._authorize(
            method="fs.read_file",
            required_capability=required_cap,
            scope=canonical_scope,
            rel_path=path_label,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )

        if not isinstance(encoding, str) or not encoding.strip():
            raise FilesystemScopeError("params.encoding must be a non-empty string")
        eff_max = self._max_read_bytes
        if max_bytes is not None:
            if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
                raise FilesystemScopeError("params.max_bytes must be a positive integer")
            eff_max = min(max_bytes, self._max_read_bytes)

        try:
            scope_root, target, rel_posix = self._resolve_target(
                canonical_scope, path, allow_root=False
            )
            real_target = Path(os.path.realpath(target))
            if not real_target.is_relative_to(scope_root) or real_target == scope_root:
                raise FilesystemPathEscapeError(f"canonical path escapes scope: {path!r}")
            if not real_target.exists():
                raise FileNotFoundError(f"file not found: {rel_posix}")

            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(real_target, flags)
            try:
                st = os.fstat(fd)
                if stat.S_ISDIR(st.st_mode):
                    raise IsADirectoryError(f"path is a directory: {rel_posix}")
                if not stat.S_ISREG(st.st_mode):
                    raise FilesystemScopeError(f"refusing to read non-regular file: {rel_posix}")
                if st.st_size > eff_max:
                    raise FilesystemSizeLimitError(
                        f"file size {st.st_size} exceeds max_read_bytes ({eff_max})"
                    )
                with os.fdopen(fd, "rb") as fh:
                    fd = -1
                    raw = fh.read(eff_max + 1)
                if len(raw) > eff_max:
                    raise FilesystemSizeLimitError(
                        f"file exceeds max_read_bytes ({eff_max})"
                    )
            finally:
                if fd >= 0:
                    os.close(fd)

            enc_lower = encoding.lower()
            if enc_lower == "base64":
                content = base64.b64encode(raw).decode("ascii")
                out_encoding = "base64"
            else:
                content = raw.decode(encoding)
                out_encoding = encoding
        except Exception as exc:
            self._emit_audit(
                action="fs.read_file",
                app_id=app_id,
                capability=required_cap,
                scope=canonical_scope,
                path=path_label,
                status="ERROR",
                reason=str(exc),
            )
            raise

        self._emit_audit(
            action="fs.read_file",
            app_id=app_id,
            capability=required_cap,
            scope=canonical_scope,
            path=rel_posix,
            status="OK",
            extra={"bytes_read": len(raw)},
        )
        return {
            "scope": canonical_scope,
            "path": rel_posix,
            "encoding": out_encoding,
            "content": content,
            "size": len(raw),
        }

    def write_file(
        self,
        scope: str,
        path: str,
        content: str | bytes | bytearray | memoryview,
        *,
        encoding: str = "utf-8",
        create_parents: bool = True,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Atomically write a file within ``scope``, enforcing ``fs.write:<scope>`` and size limits."""
        required_cap, canonical_scope = self._normalize_scope_capability("write", scope)
        path_label = path if isinstance(path, str) else ""
        self._authorize(
            method="fs.write_file",
            required_capability=required_cap,
            scope=canonical_scope,
            rel_path=path_label,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )

        if not isinstance(encoding, str) or not encoding.strip():
            raise FilesystemScopeError("params.encoding must be a non-empty string")
        if not isinstance(create_parents, bool):
            raise FilesystemScopeError("params.create_parents must be a boolean")

        try:
            enc_lower = encoding.lower()
            if isinstance(content, (bytes, bytearray, memoryview)):
                raw = bytes(content)
            elif isinstance(content, str):
                if enc_lower == "base64":
                    try:
                        raw = base64.b64decode(content.encode("ascii"), validate=True)
                    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                        raise FilesystemScopeError(f"invalid base64 content: {exc}") from exc
                else:
                    raw = content.encode(encoding)
            else:
                raise FilesystemScopeError("params.content must be a string or bytes")

            if len(raw) > self._max_write_bytes:
                raise FilesystemSizeLimitError(
                    f"write size {len(raw)} exceeds max_write_bytes ({self._max_write_bytes})"
                )

            scope_root, target, rel_posix = self._resolve_target(
                canonical_scope,
                path,
                allow_root=False,
                reject_final_symlink=True,
            )
            if target.exists() and target.is_dir():
                raise IsADirectoryError(f"target path is a directory: {rel_posix}")

            parent = target.parent
            if not parent.exists():
                if not create_parents:
                    raise FileNotFoundError(f"parent directory does not exist: {rel_posix}")
                parent.mkdir(parents=True, exist_ok=True)

            real_parent = Path(os.path.realpath(parent))
            if not real_parent.is_relative_to(scope_root):
                raise FilesystemPathEscapeError(f"parent directory escapes scope: {path!r}")
            real_target = real_parent / target.name
            if os.path.islink(real_target):
                raise FilesystemPathEscapeError(f"refusing to write through symlink: {path!r}")

            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=real_parent,
                    prefix=".luvatrix-fs-",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    tmp_file.write(raw)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(tmp_path, real_target)
                tmp_path = None
            finally:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
        except Exception as exc:
            self._emit_audit(
                action="fs.write_file",
                app_id=app_id,
                capability=required_cap,
                scope=canonical_scope,
                path=path_label,
                status="ERROR",
                reason=str(exc),
            )
            raise

        self._emit_audit(
            action="fs.write_file",
            app_id=app_id,
            capability=required_cap,
            scope=canonical_scope,
            path=rel_posix,
            status="OK",
            extra={"bytes_written": len(raw)},
        )
        return {
            "scope": canonical_scope,
            "path": rel_posix,
            "bytes_written": len(raw),
        }

    def list_dir(
        self,
        scope: str,
        path: str = "",
        *,
        max_entries: int | None = None,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """List directory entries within ``scope``, excluding symlinks that escape scope."""
        required_cap, canonical_scope = self._normalize_scope_capability("read", scope)
        path_label = path if isinstance(path, str) else ""
        self._authorize(
            method="fs.list_dir",
            required_capability=required_cap,
            scope=canonical_scope,
            rel_path=path_label,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )

        eff_max = self._max_list_entries
        if max_entries is not None:
            if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries <= 0:
                raise FilesystemScopeError("params.max_entries must be a positive integer")
            eff_max = min(max_entries, self._max_list_entries)

        try:
            scope_root, target, rel_posix = self._resolve_target(
                canonical_scope, path, allow_root=True
            )
            real_target = Path(os.path.realpath(target))
            if not real_target.is_relative_to(scope_root):
                raise FilesystemPathEscapeError(f"canonical path escapes scope: {path!r}")
            if not real_target.exists():
                raise FileNotFoundError(f"directory not found: {rel_posix or '.'}")
            if not real_target.is_dir():
                raise NotADirectoryError(f"path is not a directory: {rel_posix or '.'}")

            raw_entries: list[dict[str, Any]] = []
            with os.scandir(real_target) as it:
                sorted_items = sorted(it, key=lambda e: e.name)
            truncated = False
            for entry in sorted_items:
                entry_path = Path(entry.path)
                if entry.is_symlink():
                    try:
                        resolved_entry = Path(os.path.realpath(entry_path))
                    except (OSError, RuntimeError):
                        continue
                    if not resolved_entry.is_relative_to(scope_root):
                        # Omit symlinks escaping scope so outside metadata never leaks.
                        continue
                    lst = os.lstat(entry.path)
                    entry_type = "symlink"
                    entry_size = int(lst.st_size)
                else:
                    lst = os.lstat(entry.path)
                    if stat.S_ISDIR(lst.st_mode):
                        entry_type = "dir"
                    elif stat.S_ISREG(lst.st_mode):
                        entry_type = "file"
                    else:
                        entry_type = "other"
                    entry_size = int(lst.st_size)

                if len(raw_entries) >= eff_max:
                    truncated = True
                    break
                entry_rel = f"{rel_posix}/{entry.name}" if rel_posix else entry.name
                raw_entries.append(
                    {
                        "name": entry.name,
                        "path": entry_rel,
                        "type": entry_type,
                        "size": entry_size,
                    }
                )
        except Exception as exc:
            self._emit_audit(
                action="fs.list_dir",
                app_id=app_id,
                capability=required_cap,
                scope=canonical_scope,
                path=path_label,
                status="ERROR",
                reason=str(exc),
            )
            raise

        self._emit_audit(
            action="fs.list_dir",
            app_id=app_id,
            capability=required_cap,
            scope=canonical_scope,
            path=rel_posix,
            status="OK",
            extra={"entry_count": len(raw_entries), "truncated": truncated},
        )
        return {
            "scope": canonical_scope,
            "path": rel_posix,
            "entries": raw_entries,
            "truncated": truncated,
        }

    def stat(
        self,
        scope: str,
        path: str = "",
        *,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Return safe file metadata within ``scope``, rejecting escapes before checking existence."""
        required_cap, canonical_scope = self._normalize_scope_capability("read", scope)
        path_label = path if isinstance(path, str) else ""
        self._authorize(
            method="fs.stat",
            required_capability=required_cap,
            scope=canonical_scope,
            rel_path=path_label,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )

        try:
            scope_root, target, rel_posix = self._resolve_target(
                canonical_scope, path, allow_root=True
            )
            real_target = Path(os.path.realpath(target))
            if not real_target.is_relative_to(scope_root):
                raise FilesystemPathEscapeError(f"canonical path escapes scope: {path!r}")

            if not real_target.exists():
                result: dict[str, Any] = {
                    "scope": canonical_scope,
                    "path": rel_posix,
                    "exists": False,
                    "type": None,
                    "size": None,
                    "mtime_ns": None,
                }
            else:
                st = real_target.stat()
                if stat.S_ISDIR(st.st_mode):
                    entry_type = "dir"
                elif stat.S_ISREG(st.st_mode):
                    entry_type = "file"
                else:
                    entry_type = "other"
                result = {
                    "scope": canonical_scope,
                    "path": rel_posix,
                    "exists": True,
                    "type": entry_type,
                    "size": int(st.st_size),
                    "mtime_ns": int(st.st_mtime_ns),
                }
        except Exception as exc:
            self._emit_audit(
                action="fs.stat",
                app_id=app_id,
                capability=required_cap,
                scope=canonical_scope,
                path=path_label,
                status="ERROR",
                reason=str(exc),
            )
            raise

        self._emit_audit(
            action="fs.stat",
            app_id=app_id,
            capability=required_cap,
            scope=canonical_scope,
            path=rel_posix,
            status="OK",
            extra={"exists": result["exists"]},
        )
        return result


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent urllib from blindly following redirects before per-hop policy checks."""

    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _default_urllib_transport(request: HttpTransportRequest) -> HttpTransportResponse:
    """Stdlib single-hop HTTP transport with bounded response reads and no auto-redirects."""
    opener = urllib.request.build_opener(_NoRedirectHandler())
    url_req = urllib.request.Request(
        request.url,
        data=request.body,
        headers=dict(request.headers),
        method=request.method,
    )

    def _read_bounded(stream: Any) -> bytes:
        chunks: list[bytes] = []
        total = 0
        limit = request.max_response_bytes
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise NetworkPolicyError(
                    f"response exceeds max_response_bytes ({limit})"
                )
            chunks.append(chunk)
        return b"".join(chunks)

    try:
        with opener.open(url_req, timeout=request.timeout_s) as resp:
            status_code = int(getattr(resp, "status", resp.getcode()))
            headers = {str(k): str(v) for k, v in resp.headers.items()}
            body = _read_bounded(resp)
            final_url = str(resp.geturl() or request.url)
            return HttpTransportResponse(
                status_code=status_code,
                headers=headers,
                body=body,
                url=final_url,
            )
    except urllib.error.HTTPError as exc:
        try:
            headers = {str(k): str(v) for k, v in exc.headers.items()} if exc.headers else {}
            body = _read_bounded(exc)
            return HttpTransportResponse(
                status_code=int(exc.code),
                headers=headers,
                body=body,
                url=str(exc.geturl() or request.url),
            )
        finally:
            exc.close()
    except NetworkPolicyError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise NetworkTransportError(f"HTTP transport error: {exc}") from exc


class HostHttpProxy:
    """Host-mediated Tier 2 HTTP proxy enforcing ``network.hosts:<domain>`` per hop."""

    def __init__(
        self,
        *,
        transport: HttpTransport | None = None,
        default_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
        max_timeout_s: float = MAX_HTTP_TIMEOUT_S,
        max_response_bytes: int = DEFAULT_HTTP_MAX_RESPONSE_BYTES,
        max_request_bytes: int = DEFAULT_HTTP_MAX_REQUEST_BYTES,
        max_redirects: int = DEFAULT_HTTP_MAX_REDIRECTS,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
        capability_gate: CapabilityGate | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        if isinstance(default_timeout_s, bool) or not isinstance(default_timeout_s, (int, float)) or default_timeout_s <= 0:
            raise ValueError("default_timeout_s must be > 0")
        if isinstance(max_timeout_s, bool) or not isinstance(max_timeout_s, (int, float)) or max_timeout_s < default_timeout_s:
            raise ValueError("max_timeout_s must be >= default_timeout_s")
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be a positive integer")
        if isinstance(max_request_bytes, bool) or not isinstance(max_request_bytes, int) or max_request_bytes <= 0:
            raise ValueError("max_request_bytes must be a positive integer")
        if isinstance(max_redirects, bool) or not isinstance(max_redirects, int) or max_redirects < 0 or max_redirects > MAX_HTTP_REDIRECTS_CAP:
            raise ValueError(f"max_redirects must be between 0 and {MAX_HTTP_REDIRECTS_CAP}")

        self._transport: HttpTransport = transport if transport is not None else _default_urllib_transport
        self._default_timeout_s = float(default_timeout_s)
        self._max_timeout_s = float(max_timeout_s)
        self._max_response_bytes = max_response_bytes
        self._max_request_bytes = max_request_bytes
        self._max_redirects = max_redirects
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )
        self._capability_checker = capability_checker
        self._capability_gate = capability_gate
        self._audit_logger = audit_logger

    @property
    def has_configured_auth(self) -> bool:
        return (
            self._granted_capabilities is not None
            or self._capability_checker is not None
            or self._capability_gate is not None
        )

    def resolve_capability(self, params: Mapping[str, Any]) -> str:
        """Validate ``params['url']`` and return its required ``network.hosts:<domain[:port]>``."""
        if not isinstance(params, Mapping):
            raise NetworkPolicyError("RPC params must be an object")
        url = params.get("url")
        validated = validate_http_url(url)  # type: ignore[arg-type]
        return validated.required_capability

    def _validate_method(self, method: Any) -> str:
        if not isinstance(method, str) or not method.strip():
            raise NetworkPolicyError("params.method must be a non-empty string")
        normalized = method.strip().upper()
        if normalized not in ALLOWED_HTTP_METHODS:
            raise NetworkPolicyError(f"unsupported HTTP method: {method!r}")
        return normalized

    def _validate_headers(self, headers: Any) -> dict[str, str]:
        if headers is None:
            return {}
        if not isinstance(headers, Mapping):
            raise NetworkPolicyError("params.headers must be a mapping of string to string")
        out: dict[str, str] = {}
        for k, v in headers.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise NetworkPolicyError("HTTP header names and values must be strings")
            if not k or _CONTROL_CHARS_RE.search(k) or ":" in k or any(ch.isspace() for ch in k):
                raise NetworkPolicyError(f"invalid HTTP header name: {k!r}")
            if "\r" in v or "\n" in v or "\x00" in v:
                raise NetworkPolicyError(f"invalid HTTP header value for {k!r}")
            out[k] = v
        return out

    def _validate_timeout(self, timeout_s: Any) -> float:
        if timeout_s is None:
            return self._default_timeout_s
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise NetworkPolicyError("params.timeout_s must be a positive number")
        val = float(timeout_s)
        if not math.isfinite(val) or val <= 0:
            raise NetworkPolicyError("params.timeout_s must be > 0")
        if val > self._max_timeout_s:
            raise NetworkPolicyError(f"params.timeout_s exceeds limit ({self._max_timeout_s}s)")
        return val

    def _validate_max_response_bytes(self, max_response_bytes: Any) -> int:
        if max_response_bytes is None:
            return self._max_response_bytes
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes <= 0:
            raise NetworkPolicyError("params.max_response_bytes must be a positive integer")
        return min(max_response_bytes, self._max_response_bytes)

    def _validate_max_redirects(self, max_redirects: Any) -> int:
        if max_redirects is None:
            return self._max_redirects
        if isinstance(max_redirects, bool) or not isinstance(max_redirects, int) or max_redirects < 0:
            raise NetworkPolicyError("params.max_redirects must be a non-negative integer")
        return min(max_redirects, self._max_redirects)

    def _encode_request_body(self, body: Any, body_encoding: str) -> bytes | None:
        if body is None:
            return None
        if isinstance(body, (bytes, bytearray, memoryview)):
            raw = bytes(body)
        elif isinstance(body, str):
            enc_lower = body_encoding.lower()
            if enc_lower == "base64":
                try:
                    raw = base64.b64decode(body.encode("ascii"), validate=True)
                except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                    raise NetworkPolicyError(f"invalid base64 request body: {exc}") from exc
            else:
                raw = body.encode(body_encoding)
        else:
            raise NetworkPolicyError("params.body must be a string, bytes, or null")
        if len(raw) > self._max_request_bytes:
            raise NetworkPolicyError(
                f"request body exceeds max_request_bytes ({self._max_request_bytes})"
            )
        return raw

    def _authorize_hop(
        self,
        *,
        rpc_method: str,
        validated: ValidatedHttpUrl,
        http_method: str,
        headers: Mapping[str, str],
        app_id: str | None,
        granted_capabilities: Collection[str] | None,
        capability_checker: CapabilityChecker | None,
    ) -> None:
        eff_grants = (
            granted_capabilities if granted_capabilities is not None else self._granted_capabilities
        )
        eff_checker = (
            capability_checker if capability_checker is not None else self._capability_checker
        )
        try:
            _check_authorization(
                method=rpc_method,
                required_capability=validated.required_capability,
                app_id=app_id,
                granted_capabilities=eff_grants,
                capability_checker=eff_checker,
                capability_gate=self._capability_gate,
            )
            if (
                granted_capabilities is not None
                and self._granted_capabilities is not None
                and eff_grants is granted_capabilities
            ):
                _check_authorization(
                    method=rpc_method,
                    required_capability=validated.required_capability,
                    app_id=app_id,
                    granted_capabilities=self._granted_capabilities,
                    capability_checker=None,
                    capability_gate=None,
                )
            if (
                capability_checker is not None
                and self._capability_checker is not None
                and eff_checker is capability_checker
            ):
                _check_authorization(
                    method=rpc_method,
                    required_capability=validated.required_capability,
                    app_id=app_id,
                    granted_capabilities=None,
                    capability_checker=self._capability_checker,
                    capability_gate=None,
                )
        except HostCapabilityDeniedError as exc:
            self._emit_audit(
                action=rpc_method,
                app_id=app_id,
                capability=validated.required_capability,
                http_method=http_method,
                url=validated.canonical_url,
                host=validated.host,
                request_headers=headers,
                status="DENIED",
                reason=str(exc),
            )
            raise

    def _emit_audit(
        self,
        *,
        action: str,
        app_id: str | None,
        capability: str,
        http_method: str,
        url: str,
        host: str,
        request_headers: Mapping[str, str],
        status: Literal["OK", "DENIED", "ERROR"],
        reason: str | None = None,
        response_headers: Mapping[str, str] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, Any] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": app_id or "host_rpc",
            "app_id": app_id or "",
            "capability": capability,
            "method": http_method,
            "url": sanitize_url_for_audit(url),
            "host": host,
            "request_headers": redact_headers_for_audit(request_headers),
            "status": status,
            "sensor_type": "",
        }
        if response_headers is not None:
            entry["response_headers"] = redact_headers_for_audit(response_headers)
        if reason is not None:
            entry["reason"] = reason
        if extra:
            entry.update(extra)
        self._audit_logger(entry)

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        body: str | bytes | bytearray | memoryview | None = None,
        body_encoding: str = "utf-8",
        response_encoding: str = "utf-8",
        timeout_s: float | None = None,
        max_response_bytes: int | None = None,
        follow_redirects: bool = True,
        max_redirects: int | None = None,
        rpc_method: str = "net.http_request",
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Perform an audited, capability-enforced HTTP request with per-hop SSRF checks."""
        if not isinstance(follow_redirects, bool):
            raise NetworkPolicyError("params.follow_redirects must be a boolean")
        if not isinstance(body_encoding, str) or not body_encoding.strip():
            raise NetworkPolicyError("params.body_encoding must be a non-empty string")
        if not isinstance(response_encoding, str) or not response_encoding.strip():
            raise NetworkPolicyError("params.response_encoding must be a non-empty string")

        validated = validate_http_url(url)
        http_method = self._validate_method(method)
        req_headers = self._validate_headers(headers)
        eff_timeout = self._validate_timeout(timeout_s)
        eff_max_resp = self._validate_max_response_bytes(max_response_bytes)
        eff_max_redirects = self._validate_max_redirects(max_redirects)
        req_body = self._encode_request_body(body, body_encoding)

        current_validated = validated
        current_method = http_method
        current_headers = dict(req_headers)
        current_body = req_body
        redirects = 0

        while True:
            self._authorize_hop(
                rpc_method=rpc_method,
                validated=current_validated,
                http_method=current_method,
                headers=current_headers,
                app_id=app_id,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )

            transport_req = HttpTransportRequest(
                method=current_method,
                url=current_validated.canonical_url,
                headers=dict(current_headers),
                body=current_body,
                timeout_s=eff_timeout,
                max_response_bytes=eff_max_resp,
            )
            try:
                resp = self._transport(transport_req)
                if not isinstance(resp.body, (bytes, bytearray, memoryview)):
                    raise NetworkTransportError("transport response body must be bytes")
                resp_body = bytes(resp.body)
                if len(resp_body) > eff_max_resp:
                    raise NetworkPolicyError(
                        f"response exceeds max_response_bytes ({eff_max_resp})"
                    )
            except Exception as exc:
                self._emit_audit(
                    action=rpc_method,
                    app_id=app_id,
                    capability=current_validated.required_capability,
                    http_method=current_method,
                    url=current_validated.canonical_url,
                    host=current_validated.host,
                    request_headers=current_headers,
                    status="ERROR",
                    reason=str(exc),
                )
                raise

            resp_headers = {str(k): str(v) for k, v in (resp.headers or {}).items()}
            location = _find_header_ci(resp_headers, "location")

            if follow_redirects and resp.status_code in _REDIRECT_STATUS_CODES and location:
                if redirects >= eff_max_redirects:
                    err = NetworkPolicyError(
                        f"maximum redirects exceeded ({eff_max_redirects})"
                    )
                    self._emit_audit(
                        action=rpc_method,
                        app_id=app_id,
                        capability=current_validated.required_capability,
                        http_method=current_method,
                        url=current_validated.canonical_url,
                        host=current_validated.host,
                        request_headers=current_headers,
                        response_headers=resp_headers,
                        status="ERROR",
                        reason=str(err),
                        extra={"redirect_count": redirects},
                    )
                    raise err

                next_raw_url = urllib.parse.urljoin(current_validated.canonical_url, location)
                try:
                    next_validated = validate_http_url(next_raw_url)
                except NetworkPolicyError as exc:
                    self._emit_audit(
                        action=rpc_method,
                        app_id=app_id,
                        capability=current_validated.required_capability,
                        http_method=current_method,
                        url=next_raw_url,
                        host=current_validated.host,
                        request_headers=current_headers,
                        response_headers=resp_headers,
                        status="ERROR",
                        reason=f"redirect rejected: {exc}",
                        extra={"redirect_count": redirects + 1},
                    )
                    raise

                # Strip credential headers when crossing origin boundaries.
                if next_validated.origin != current_validated.origin:
                    current_headers = {
                        k: v
                        for k, v in current_headers.items()
                        if k.lower() not in _CROSS_ORIGIN_STRIP_HEADERS
                    }

                # Apply standard HTTP redirect method/body semantics.
                if resp.status_code == 303 or (
                    resp.status_code in (301, 302) and current_method == "POST"
                ):
                    current_method = "GET"
                    current_body = None
                    current_headers = {
                        k: v
                        for k, v in current_headers.items()
                        if k.lower() not in ("content-length", "content-type")
                    }

                current_validated = next_validated
                redirects += 1
                continue

            resp_enc_lower = response_encoding.lower()
            if resp_enc_lower == "base64":
                body_out = base64.b64encode(resp_body).decode("ascii")
                out_encoding = "base64"
            else:
                try:
                    body_out = resp_body.decode(response_encoding)
                    out_encoding = response_encoding
                except UnicodeDecodeError:
                    body_out = base64.b64encode(resp_body).decode("ascii")
                    out_encoding = "base64"

            final_url = resp.url or current_validated.canonical_url
            self._emit_audit(
                action=rpc_method,
                app_id=app_id,
                capability=current_validated.required_capability,
                http_method=current_method,
                url=current_validated.canonical_url,
                host=current_validated.host,
                request_headers=current_headers,
                response_headers=resp_headers,
                status="OK",
                extra={
                    "status_code": int(resp.status_code),
                    "response_bytes": len(resp_body),
                    "redirect_count": redirects,
                    "final_url": sanitize_url_for_audit(final_url),
                },
            )
            return {
                "status_code": int(resp.status_code),
                "url": final_url,
                "headers": resp_headers,
                "body": body_out,
                "encoding": out_encoding,
                "size": len(resp_body),
                "redirect_count": redirects,
            }


def _find_header_ci(headers: Mapping[str, str], target_lower: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == target_lower:
            return value
    return None


def register_host_rpcs(
    registry: RpcHandlerRegistry,
    *,
    fs_service: ScopedFilesystemService | None = None,
    http_proxy: HostHttpProxy | None = None,
    audit_logger: AuditLogger | None = None,
    transport: HttpTransport | None = None,
    fs_max_read_bytes: int = DEFAULT_FS_MAX_READ_BYTES,
    fs_max_write_bytes: int = DEFAULT_FS_MAX_WRITE_BYTES,
    fs_max_list_entries: int = DEFAULT_FS_MAX_LIST_ENTRIES,
    http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    http_max_response_bytes: int = DEFAULT_HTTP_MAX_RESPONSE_BYTES,
    http_max_redirects: int = DEFAULT_HTTP_MAX_REDIRECTS,
) -> tuple[ScopedFilesystemService, HostHttpProxy]:
    """Register Tier 2 scoped FS and HTTP proxy RPC methods on ``RpcHandlerRegistry``.

    Each method installs a dynamic ``capability_resolver`` so fail-closed
    capability enforcement runs in ``RpcHandlerRegistry`` before handler
    execution. Redirect hops inside ``net.http_request`` / ``network.fetch``
    are additionally re-validated against the active policy (defaulting strictly
    to the initially authorized host when no broader context policy is present).
    """
    fs = fs_service or ScopedFilesystemService(
        max_read_bytes=fs_max_read_bytes,
        max_write_bytes=fs_max_write_bytes,
        max_list_entries=fs_max_list_entries,
        audit_logger=audit_logger,
    )
    proxy = http_proxy or HostHttpProxy(
        transport=transport,
        default_timeout_s=http_timeout_s,
        max_response_bytes=http_max_response_bytes,
        max_redirects=http_max_redirects,
        audit_logger=audit_logger,
    )

    def _effective_auth(
        request: RpcRequest,
        context: Any,
        initial_cap: str,
        service_has_auth: bool,
    ) -> tuple[str | None, Collection[str] | None, CapabilityChecker | None]:
        ctx_app_id, ctx_grants, ctx_checker = _extract_context_auth(context)
        eff_app_id = request.app_id or ctx_app_id
        # RpcHandlerRegistry has already verified `initial_cap` prior to invoking
        # the handler. If neither `context` nor the service carries a broader
        # authorization policy, scope the handler strictly to `{initial_cap}` so
        # cross-host redirects still fail closed.
        if ctx_grants is None and ctx_checker is None and not service_has_auth:
            return eff_app_id, frozenset({initial_cap}), None
        return eff_app_id, ctx_grants, ctx_checker

    def _handle_fs_read(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        cap = fs.resolve_read_capability(params)
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, cap, fs.has_configured_auth
        )
        return fs.read_file(
            params.get("scope"),  # type: ignore[arg-type]
            params.get("path"),  # type: ignore[arg-type]
            encoding=params.get("encoding", "utf-8"),
            max_bytes=params.get("max_bytes"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_fs_write(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        cap = fs.resolve_write_capability(params)
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, cap, fs.has_configured_auth
        )
        if "content" in params:
            payload = params["content"]
        elif "data" in params:
            payload = params["data"]
        else:
            raise FilesystemScopeError("params.content is required for fs.write_file")
        return fs.write_file(
            params.get("scope"),  # type: ignore[arg-type]
            params.get("path"),  # type: ignore[arg-type]
            payload,
            encoding=params.get("encoding", "utf-8"),
            create_parents=params.get("create_parents", True),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_fs_list(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        cap = fs.resolve_read_capability(params)
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, cap, fs.has_configured_auth
        )
        return fs.list_dir(
            params.get("scope"),  # type: ignore[arg-type]
            params.get("path", ""),
            max_entries=params.get("max_entries"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_fs_stat(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        cap = fs.resolve_read_capability(params)
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, cap, fs.has_configured_auth
        )
        return fs.stat(
            params.get("scope"),  # type: ignore[arg-type]
            params.get("path", ""),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_http(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        cap = proxy.resolve_capability(params)
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, cap, proxy.has_configured_auth
        )
        return proxy.request(
            params.get("url"),  # type: ignore[arg-type]
            method=params.get("method", "GET"),
            headers=params.get("headers"),
            body=params.get("body"),
            body_encoding=params.get("body_encoding", "utf-8"),
            response_encoding=params.get("response_encoding", "utf-8"),
            timeout_s=params.get("timeout_s"),
            max_response_bytes=params.get("max_response_bytes"),
            follow_redirects=params.get("follow_redirects", True),
            max_redirects=params.get("max_redirects"),
            rpc_method=request.method,
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    registry.register_method(
        "fs.read_file",
        _handle_fs_read,
        capability_resolver=fs.resolve_read_capability,
        description="Read a file inside an authorized fs.read:<scope> directory",
    )
    registry.register_method(
        "fs.write_file",
        _handle_fs_write,
        capability_resolver=fs.resolve_write_capability,
        description="Atomically write a file inside an authorized fs.write:<scope> directory",
    )
    registry.register_method(
        "fs.list_dir",
        _handle_fs_list,
        capability_resolver=fs.resolve_read_capability,
        description="List entries inside an authorized fs.read:<scope> directory",
    )
    registry.register_method(
        "fs.stat",
        _handle_fs_stat,
        capability_resolver=fs.resolve_read_capability,
        description="Stat a path inside an authorized fs.read:<scope> directory",
    )
    registry.register_method(
        "net.http_request",
        _handle_http,
        capability_resolver=proxy.resolve_capability,
        description="Execute a host-mediated HTTP(S) request authorized by network.hosts:<domain>",
    )
    registry.register_method(
        "network.fetch",
        _handle_http,
        capability_resolver=proxy.resolve_capability,
        description="Alias for net.http_request enforcing network.hosts:<domain>",
    )

    return fs, proxy


__all__ = [
    "ALLOWED_HTTP_METHODS",
    "ALLOWED_HTTP_SCHEMES",
    "AuditLogger",
    "CapabilityChecker",
    "CapabilityGate",
    "DEFAULT_FS_MAX_LIST_ENTRIES",
    "DEFAULT_FS_MAX_READ_BYTES",
    "DEFAULT_FS_MAX_WRITE_BYTES",
    "DEFAULT_HTTP_MAX_REDIRECTS",
    "DEFAULT_HTTP_MAX_REQUEST_BYTES",
    "DEFAULT_HTTP_MAX_RESPONSE_BYTES",
    "DEFAULT_HTTP_TIMEOUT_S",
    "FilesystemPathEscapeError",
    "FilesystemScopeError",
    "FilesystemSizeLimitError",
    "HOST_FS_RPC_METHODS",
    "HOST_NET_RPC_METHODS",
    "HOST_RPC_METHODS",
    "HostCapabilityDeniedError",
    "HostHttpProxy",
    "HostRpcContext",
    "HostRpcError",
    "HostValidationError",
    "HttpTransport",
    "HttpTransportRequest",
    "HttpTransportResponse",
    "MAX_HTTP_REDIRECTS_CAP",
    "MAX_HTTP_TIMEOUT_S",
    "NetworkPolicyError",
    "NetworkTransportError",
    "ScopedFilesystemService",
    "ValidatedHttpUrl",
    "make_host_capability_checker",
    "match_fs_capability",
    "match_network_capability",
    "redact_headers_for_audit",
    "register_host_rpcs",
    "sanitize_url_for_audit",
    "validate_http_url",
]
