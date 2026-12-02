"""Host-mediated per-app secrets service (`secrets.app`) backed by macOS Keychain.

Provides strict per-app Keychain namespace isolation (case-collision-safe via
``app_storage_dir_name``), a pluggable ``KeychainBackend`` interface with lazy
macOS ``Security.framework`` / ``/usr/bin/security -i`` support and a
deterministic ``InMemoryKeychainBackend`` for cross-platform tests, fail-closed
``secrets.app`` capability gating, and audit logging that never emits secret
values.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
import importlib
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Literal, Protocol

from luvatrix_core.core.app_storage import (
    AuditCallback,
    CapabilityGate,
    InvalidAppIdError,
    app_storage_dir_name,
    sanitize_app_id,
)

SECRETS_CAPABILITY = "secrets.app"
KEYCHAIN_SERVICE_PREFIX = "com.luvatrix.app."

SecretsStatus = Literal["OK", "DENIED", "NOT_FOUND", "ERROR"]
KeychainRunner = Callable[..., subprocess.CompletedProcess[str]]

_MAX_SECRET_KEY_LEN = 1024
_SECURITY_EXECUTABLE = "/usr/bin/security"
_SECURITY_ERR_ITEM_NOT_FOUND = 44
_ATTR_BLOB_RE = re.compile(r'^\s*"(acct|svce)"<blob>=(.+)$')
_HEX_PREFIX_RE = re.compile(r"^0x([0-9A-Fa-f]+)")
_MISSING = object()


class AppSecretsError(RuntimeError):
    """Base error for host-mediated app secrets operations."""


class KeychainBackendError(AppSecretsError):
    """Raised when the underlying Keychain backend fails (never includes secret values)."""


class KeychainUnavailableError(KeychainBackendError):
    """Raised when the macOS Keychain backend is unavailable on the current host."""


@dataclass(frozen=True)
class SecretsResult:
    """Structured outcome returned by RPC-style secrets dispatch."""

    status: SecretsStatus
    value: Any = None
    error: str | None = None
    capability: str = SECRETS_CAPABILITY

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "capability": self.capability,
            "value": self.value,
        }
        if self.error is not None:
            payload["error"] = self.error
        return payload


class SecretsPermissionDeniedError(PermissionError, AppSecretsError):
    """Raised when ``secrets.app`` capability enforcement denies an operation."""

    status: Literal["DENIED"] = "DENIED"

    def __init__(
        self,
        message: str,
        *,
        app_id: str,
        operation: str,
        capability: str = SECRETS_CAPABILITY,
    ) -> None:
        super().__init__(message)
        self.app_id = app_id
        self.operation = operation
        self.capability = capability

    def to_result(self) -> SecretsResult:
        return SecretsResult(
            status="DENIED",
            value=None,
            error=str(self),
            capability=self.capability,
        )


def keychain_service_name(app_id: str) -> str:
    """Return a deterministic, case-collision-safe Keychain service name for ``app_id``."""
    return f"{KEYCHAIN_SERVICE_PREFIX}{app_storage_dir_name(app_id)}"


def _validate_secret_key(key: str) -> str:
    if not isinstance(key, str) or not key:
        raise ValueError("secret key must be a non-empty string")
    if len(key) > _MAX_SECRET_KEY_LEN:
        raise ValueError(f"secret key exceeds maximum length ({_MAX_SECRET_KEY_LEN})")
    if "\x00" in key or "\n" in key or "\r" in key:
        raise ValueError("secret key must not contain NUL or newline characters")
    return key


def _validate_prefix(prefix: str | None) -> str | None:
    if prefix is None:
        return None
    if not isinstance(prefix, str):
        raise ValueError("prefix must be a string or None")
    if "\x00" in prefix or "\n" in prefix or "\r" in prefix:
        raise ValueError("prefix must not contain NUL or newline characters")
    return prefix


def _validate_secret_value(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("secret value must be a string")
    if "\x00" in value:
        raise ValueError("secret value must not contain NUL bytes")
    return value


def _validate_service_name(service: str) -> str:
    if not isinstance(service, str) or not service:
        raise ValueError("keychain service must be a non-empty string")
    if "\x00" in service or "\n" in service or "\r" in service:
        raise ValueError("keychain service must not contain NUL or newline characters")
    return service


def _quote_security_arg(arg: str) -> str:
    if "\x00" in arg or "\n" in arg or "\r" in arg:
        raise ValueError("security command argument must not contain NUL or newline characters")
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _decode_dump_blob(raw_value: str) -> str | None:
    text = raw_value.strip()
    if text == "<NULL>":
        return None
    hex_match = _HEX_PREFIX_RE.match(text)
    if hex_match is not None:
        try:
            return bytes.fromhex(hex_match.group(1)).decode("utf-8", errors="replace")
        except ValueError:
            return None
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        inner = text[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\")
    return None


def _parse_dump_keychain_accounts(output: str, service: str) -> list[str]:
    """Extract account keys for generic-password items matching ``service``."""
    accounts: set[str] = set()
    item_class: str | None = None
    svce: str | None = None
    acct: str | None = None

    def flush() -> None:
        nonlocal item_class, svce, acct
        if item_class in ('"genp"', "genp", "0x67656E70", "0x67656e70") and svce == service and acct is not None:
            accounts.add(acct)
        item_class = None
        svce = None
        acct = None

    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("keychain:"):
            if item_class is not None:
                flush()
            continue
        if stripped.startswith("class:"):
            if item_class is not None:
                flush()
            item_class = stripped[len("class:") :].strip()
            continue
        match = _ATTR_BLOB_RE.match(line)
        if match is not None:
            attr_name, raw_val = match.group(1), match.group(2)
            decoded = _decode_dump_blob(raw_val)
            if attr_name == "svce":
                svce = decoded
            elif attr_name == "acct":
                acct = decoded

    if item_class is not None:
        flush()

    return sorted(accounts)


def _strip_single_trailing_newline(text: str) -> str:
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith("\n"):
        return text[:-1]
    return text


def _extract_osstatus(result: Any) -> int:
    if isinstance(result, tuple) and result:
        return int(result[0])
    return int(result)


class KeychainBackend(Protocol):
    """Pluggable Keychain storage backend contract."""

    def get_secret(self, service: str, key: str) -> str | None: ...

    def set_secret(self, service: str, key: str, value: str) -> None: ...

    def delete_secret(self, service: str, key: str) -> bool: ...

    def list_keys(self, service: str, *, prefix: str | None = None) -> list[str]: ...


class InMemoryKeychainBackend:
    """Thread-safe in-memory Keychain backend for deterministic cross-platform tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._store: dict[str, dict[str, str]] = {}

    def get_secret(self, service: str, key: str) -> str | None:
        valid_service = _validate_service_name(service)
        valid_key = _validate_secret_key(key)
        with self._lock:
            bucket = self._store.get(valid_service)
            if bucket is None:
                return None
            return bucket.get(valid_key)

    def set_secret(self, service: str, key: str, value: str) -> None:
        valid_service = _validate_service_name(service)
        valid_key = _validate_secret_key(key)
        valid_value = _validate_secret_value(value)
        with self._lock:
            bucket = self._store.setdefault(valid_service, {})
            bucket[valid_key] = valid_value

    def delete_secret(self, service: str, key: str) -> bool:
        valid_service = _validate_service_name(service)
        valid_key = _validate_secret_key(key)
        with self._lock:
            bucket = self._store.get(valid_service)
            if bucket is None or valid_key not in bucket:
                return False
            del bucket[valid_key]
            if not bucket:
                del self._store[valid_service]
            return True

    def list_keys(self, service: str, *, prefix: str | None = None) -> list[str]:
        valid_service = _validate_service_name(service)
        valid_prefix = _validate_prefix(prefix)
        with self._lock:
            bucket = self._store.get(valid_service)
            if not bucket:
                return []
            if valid_prefix:
                return sorted(k for k in bucket if k.startswith(valid_prefix))
            return sorted(bucket.keys())

    def clear_service(self, service: str) -> int:
        valid_service = _validate_service_name(service)
        with self._lock:
            bucket = self._store.pop(valid_service, None)
            return len(bucket) if bucket is not None else 0


class MacOSKeychainBackend:
    """macOS Keychain backend using strictly lazy Security.framework or ``/usr/bin/security -i``.

    Zero PyObjC or macOS frameworks are imported at module import time. When
    executing via ``/usr/bin/security -i``, commands are transmitted solely over
    stdin (with hex-encoded ``-X`` payloads) so secret values never appear on
    CLI argv, and error messages never echo secret values, stdout, or stderr.
    """

    def __init__(
        self,
        *,
        mode: Literal["auto", "framework", "cli"] = "auto",
        runner: KeychainRunner | None = None,
        security_framework: Any | None = None,
        platform_name: str | None = None,
        keychain_path: str | None = None,
    ) -> None:
        if mode not in ("auto", "framework", "cli"):
            raise ValueError(f"unsupported keychain mode: {mode!r}")
        self._mode = mode
        self._runner = runner
        self._security_framework = security_framework
        self._platform_name = platform_name
        self._keychain_path = keychain_path
        self._resolved_framework: Any | None = None
        self._framework_checked = False
        self._lock = threading.RLock()

    def _is_macos(self) -> bool:
        plat = (self._platform_name if self._platform_name is not None else sys.platform).lower()
        return plat in ("darwin", "macos")

    def _ensure_available(self) -> None:
        if self._security_framework is not None or self._runner is not None:
            return
        if not self._is_macos():
            raise KeychainUnavailableError("macOS Keychain backend is only available on macOS (darwin)")

    def _get_security_framework(self) -> Any | None:
        if self._security_framework is not None:
            return self._security_framework
        if self._mode == "cli":
            return None
        if self._mode == "auto" and self._runner is not None:
            return None
        with self._lock:
            if not self._framework_checked:
                self._framework_checked = True
                try:
                    self._resolved_framework = importlib.import_module("Security")
                except ImportError:
                    self._resolved_framework = None
            return self._resolved_framework

    def _select_framework_or_none(self) -> Any | None:
        self._ensure_available()
        sec = self._get_security_framework()
        if self._mode == "framework" and sec is None:
            raise KeychainUnavailableError("macOS Security.framework PyObjC bindings are unavailable")
        return sec

    # ------------------------------------------------------------------
    # /usr/bin/security -i stdin execution (zero secrets on CLI argv)
    # ------------------------------------------------------------------

    def _run_security_stdin(self, command_line: str) -> subprocess.CompletedProcess[str]:
        argv = [_SECURITY_EXECUTABLE, "-i"]
        payload = f"{command_line}\n"
        try:
            if self._runner is not None:
                return self._runner(argv, input=payload)
            return subprocess.run(  # noqa: S603
                argv,
                input=payload,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            raise KeychainUnavailableError("macOS /usr/bin/security executable is unavailable") from None

    def _append_keychain_path(self, command_line: str) -> str:
        if self._keychain_path is None:
            return command_line
        return f"{command_line} {_quote_security_arg(self._keychain_path)}"

    # ------------------------------------------------------------------
    # KeychainBackend interface
    # ------------------------------------------------------------------

    def get_secret(self, service: str, key: str) -> str | None:
        valid_service = _validate_service_name(service)
        valid_key = _validate_secret_key(key)
        sec = self._select_framework_or_none()
        if sec is not None:
            return self._framework_get(sec, valid_service, valid_key)
        return self._cli_get(valid_service, valid_key)

    def set_secret(self, service: str, key: str, value: str) -> None:
        valid_service = _validate_service_name(service)
        valid_key = _validate_secret_key(key)
        valid_value = _validate_secret_value(value)
        sec = self._select_framework_or_none()
        if sec is not None:
            self._framework_set(sec, valid_service, valid_key, valid_value)
            return
        self._cli_set(valid_service, valid_key, valid_value)

    def delete_secret(self, service: str, key: str) -> bool:
        valid_service = _validate_service_name(service)
        valid_key = _validate_secret_key(key)
        sec = self._select_framework_or_none()
        if sec is not None:
            return self._framework_delete(sec, valid_service, valid_key)
        return self._cli_delete(valid_service, valid_key)

    def list_keys(self, service: str, *, prefix: str | None = None) -> list[str]:
        valid_service = _validate_service_name(service)
        valid_prefix = _validate_prefix(prefix)
        sec = self._select_framework_or_none()
        if sec is not None:
            return self._framework_list_keys(sec, valid_service, valid_prefix)
        return self._cli_list_keys(valid_service, valid_prefix)

    # ------------------------------------------------------------------
    # Security.framework implementation
    # ------------------------------------------------------------------

    def _framework_get(self, sec: Any, service: str, key: str) -> str | None:
        query = {
            sec.kSecClass: sec.kSecClassGenericPassword,
            sec.kSecAttrService: service,
            sec.kSecAttrAccount: key,
            sec.kSecReturnData: True,
            sec.kSecMatchLimit: sec.kSecMatchLimitOne,
        }
        status, data = sec.SecItemCopyMatching(query, None)
        if status == sec.errSecItemNotFound:
            return None
        if status != sec.errSecSuccess:
            raise KeychainBackendError(f"macOS Keychain get failed (OSStatus={status})")
        if data is None:
            return None
        try:
            return bytes(data).decode("utf-8")
        except (TypeError, UnicodeDecodeError):
            raise KeychainBackendError("macOS Keychain returned non-UTF-8 secret payload") from None

    def _framework_set(self, sec: Any, service: str, key: str, value: str) -> None:
        encoded = value.encode("utf-8")
        add_query = {
            sec.kSecClass: sec.kSecClassGenericPassword,
            sec.kSecAttrService: service,
            sec.kSecAttrAccount: key,
            sec.kSecValueData: encoded,
        }
        status = _extract_osstatus(sec.SecItemAdd(add_query, None))
        if status == sec.errSecDuplicateItem:
            match_query = {
                sec.kSecClass: sec.kSecClassGenericPassword,
                sec.kSecAttrService: service,
                sec.kSecAttrAccount: key,
            }
            update_status = _extract_osstatus(sec.SecItemUpdate(match_query, {sec.kSecValueData: encoded}))
            if update_status != sec.errSecSuccess:
                raise KeychainBackendError(f"macOS Keychain update failed (OSStatus={update_status})")
            return
        if status != sec.errSecSuccess:
            raise KeychainBackendError(f"macOS Keychain set failed (OSStatus={status})")

    def _framework_delete(self, sec: Any, service: str, key: str) -> bool:
        query = {
            sec.kSecClass: sec.kSecClassGenericPassword,
            sec.kSecAttrService: service,
            sec.kSecAttrAccount: key,
        }
        status = _extract_osstatus(sec.SecItemDelete(query))
        if status == sec.errSecItemNotFound:
            return False
        if status == sec.errSecSuccess:
            return True
        raise KeychainBackendError(f"macOS Keychain delete failed (OSStatus={status})")

    def _framework_list_keys(self, sec: Any, service: str, prefix: str | None) -> list[str]:
        # Intentionally request attributes only (never kSecReturnData).
        query = {
            sec.kSecClass: sec.kSecClassGenericPassword,
            sec.kSecAttrService: service,
            sec.kSecReturnAttributes: True,
            sec.kSecMatchLimit: sec.kSecMatchLimitAll,
        }
        status, items = sec.SecItemCopyMatching(query, None)
        if status == sec.errSecItemNotFound or items is None:
            return []
        if status != sec.errSecSuccess:
            raise KeychainBackendError(f"macOS Keychain list_keys failed (OSStatus={status})")

        entries = [items] if isinstance(items, Mapping) else list(items)
        keys: set[str] = set()
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            raw_acct = entry.get(sec.kSecAttrAccount)
            if isinstance(raw_acct, bytes):
                acct = raw_acct.decode("utf-8", errors="replace")
            elif isinstance(raw_acct, str):
                acct = raw_acct
            else:
                continue
            if prefix is None or acct.startswith(prefix):
                keys.add(acct)
        return sorted(keys)

    # ------------------------------------------------------------------
    # /usr/bin/security -i CLI implementation
    # ------------------------------------------------------------------

    def _cli_get(self, service: str, key: str) -> str | None:
        cmd = self._append_keychain_path(
            f"find-generic-password -s {_quote_security_arg(service)} -a {_quote_security_arg(key)} -w"
        )
        proc = self._run_security_stdin(cmd)
        if proc.returncode == _SECURITY_ERR_ITEM_NOT_FOUND:
            return None
        if proc.returncode != 0:
            raise KeychainBackendError(f"macOS Keychain get failed (exit_code={proc.returncode})")
        return _strip_single_trailing_newline(proc.stdout)

    def _cli_set(self, service: str, key: str, value: str) -> None:
        hex_value = value.encode("utf-8").hex()
        if hex_value:
            payload_flag = f"-X {hex_value}"
        else:
            payload_flag = '-w ""'
        cmd = self._append_keychain_path(
            f"add-generic-password -U -s {_quote_security_arg(service)} -a {_quote_security_arg(key)} {payload_flag}"
        )
        proc = self._run_security_stdin(cmd)
        if proc.returncode != 0:
            raise KeychainBackendError(f"macOS Keychain set failed (exit_code={proc.returncode})")

    def _cli_delete(self, service: str, key: str) -> bool:
        cmd = self._append_keychain_path(
            f"delete-generic-password -s {_quote_security_arg(service)} -a {_quote_security_arg(key)}"
        )
        proc = self._run_security_stdin(cmd)
        if proc.returncode == _SECURITY_ERR_ITEM_NOT_FOUND:
            return False
        if proc.returncode == 0:
            return True
        raise KeychainBackendError(f"macOS Keychain delete failed (exit_code={proc.returncode})")

    def _cli_list_keys(self, service: str, prefix: str | None) -> list[str]:
        # dump-keychain without -d returns item metadata only (never secret data).
        cmd = self._append_keychain_path("dump-keychain")
        proc = self._run_security_stdin(cmd)
        if proc.returncode != 0:
            raise KeychainBackendError(f"macOS Keychain list_keys failed (exit_code={proc.returncode})")
        keys = _parse_dump_keychain_accounts(proc.stdout, service)
        if prefix:
            return [k for k in keys if k.startswith(prefix)]
        return keys


class AppSecretsService:
    """Host-mediated per-app secrets service enforcing ``secrets.app`` isolation.

    Mirrors ``AppStorageService``'s fail-closed capability gating, audit callback
    contract (compatible with ``SQLiteAuditSink.log`` and ``JsonlAuditSink.log``),
    and structured ``dispatch()`` envelope while ensuring secret values are never
    written to audit logs or exception messages.
    """

    def __init__(
        self,
        *,
        backend: KeychainBackend | None = None,
        capability_gate: CapabilityGate | None = None,
        audit_logger: AuditCallback | None = None,
    ) -> None:
        self._backend: KeychainBackend = backend if backend is not None else MacOSKeychainBackend()
        self._capability_gate = capability_gate
        self._audit_logger = audit_logger

    @property
    def backend(self) -> KeychainBackend:
        return self._backend

    def service_name(self, app_id: str) -> str:
        """Return the isolated Keychain service name for ``app_id``."""
        return keychain_service_name(app_id)

    def for_app(
        self,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> "AppScopedSecrets":
        """Return an app-bound secrets facade for ``AppContext`` or ``SecureTokenStore``."""
        safe_id = sanitize_app_id(app_id)
        frozen_caps = frozenset(granted_capabilities) if granted_capabilities is not None else None
        return AppScopedSecrets(self, safe_id, granted_capabilities=frozen_caps)

    # ------------------------------------------------------------------
    # Capability enforcement & zero-secret audit logging
    # ------------------------------------------------------------------

    def _require_capability(
        self,
        app_id: str,
        operation: str,
        *,
        granted_capabilities: Collection[str] | None = None,
        target: str | None = None,
    ) -> str:
        safe_id = sanitize_app_id(app_id)

        if granted_capabilities is None and self._capability_gate is None:
            reason = f"missing capability {SECRETS_CAPABILITY!r} (no capability gate or grant set configured)"
            self._emit_audit(
                app_id=safe_id,
                operation=operation,
                status="DENIED",
                target=target,
                reason=reason,
            )
            raise SecretsPermissionDeniedError(reason, app_id=safe_id, operation=operation)

        if granted_capabilities is not None and SECRETS_CAPABILITY not in granted_capabilities:
            reason = f"missing capability {SECRETS_CAPABILITY!r} in granted capabilities"
            self._emit_audit(
                app_id=safe_id,
                operation=operation,
                status="DENIED",
                target=target,
                reason=reason,
            )
            raise SecretsPermissionDeniedError(reason, app_id=safe_id, operation=operation)

        if self._capability_gate is not None:
            allowed = bool(self._capability_gate(safe_id, SECRETS_CAPABILITY))
            if not allowed:
                reason = f"capability gate denied {SECRETS_CAPABILITY!r} for app {safe_id!r}"
                self._emit_audit(
                    app_id=safe_id,
                    operation=operation,
                    status="DENIED",
                    target=target,
                    reason=reason,
                )
                raise SecretsPermissionDeniedError(reason, app_id=safe_id, operation=operation)

        return safe_id

    def _emit_audit(
        self,
        *,
        app_id: str,
        operation: str,
        status: SecretsStatus,
        target: str | None = None,
        reason: str | None = None,
        extra: Mapping[str, object] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, object] = {
            "ts_ns": time.time_ns(),
            "action": f"secrets.{operation}",
            "actor": app_id,
            "app_id": app_id,
            "capability": SECRETS_CAPABILITY,
            "status": status,
        }
        if target is not None:
            entry["target"] = target
        if reason is not None:
            entry["reason"] = reason
        if extra:
            entry.update(extra)
        self._audit_logger(entry)

    # ------------------------------------------------------------------
    # Secrets CRUD API
    # ------------------------------------------------------------------

    def get(
        self,
        app_id: str,
        key: str,
        default: str | None = None,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> str | None:
        """Read a secret string by ``key`` from ``app_id``'s isolated Keychain namespace."""
        safe_id = self._require_capability(
            app_id,
            "get",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        valid_key = _validate_secret_key(key)
        service = keychain_service_name(safe_id)
        try:
            value = self._backend.get_secret(service, valid_key)
        except KeychainBackendError as exc:
            self._emit_audit(
                app_id=safe_id,
                operation="get",
                status="ERROR",
                target=valid_key,
                reason=str(exc),
            )
            raise

        found = value is not None
        self._emit_audit(
            app_id=safe_id,
            operation="get",
            status="OK" if found else "NOT_FOUND",
            target=valid_key,
        )
        return value if found else default

    def exists(
        self,
        app_id: str,
        key: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        """Return ``True`` if ``key`` exists in ``app_id``'s isolated Keychain namespace."""
        safe_id = self._require_capability(
            app_id,
            "exists",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        valid_key = _validate_secret_key(key)
        service = keychain_service_name(safe_id)
        try:
            found = self._backend.get_secret(service, valid_key) is not None
        except KeychainBackendError as exc:
            self._emit_audit(
                app_id=safe_id,
                operation="exists",
                status="ERROR",
                target=valid_key,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            operation="exists",
            status="OK",
            target=valid_key,
            extra={"found": found},
        )
        return found

    def set(
        self,
        app_id: str,
        key: str,
        value: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        """Store or update a secret string under ``key`` in ``app_id``'s isolated namespace."""
        safe_id = self._require_capability(
            app_id,
            "set",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        valid_key = _validate_secret_key(key)
        valid_value = _validate_secret_value(value)
        service = keychain_service_name(safe_id)
        try:
            self._backend.set_secret(service, valid_key, valid_value)
        except KeychainBackendError as exc:
            self._emit_audit(
                app_id=safe_id,
                operation="set",
                status="ERROR",
                target=valid_key,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            operation="set",
            status="OK",
            target=valid_key,
        )

    def delete(
        self,
        app_id: str,
        key: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        """Delete ``key`` from ``app_id``'s namespace; return ``True`` if removed."""
        safe_id = self._require_capability(
            app_id,
            "delete",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        valid_key = _validate_secret_key(key)
        service = keychain_service_name(safe_id)
        try:
            deleted = bool(self._backend.delete_secret(service, valid_key))
        except KeychainBackendError as exc:
            self._emit_audit(
                app_id=safe_id,
                operation="delete",
                status="ERROR",
                target=valid_key,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            operation="delete",
            status="OK",
            target=valid_key,
            extra={"deleted": deleted},
        )
        return deleted

    def list_keys(
        self,
        app_id: str,
        *,
        prefix: str | None = None,
        granted_capabilities: Collection[str] | None = None,
    ) -> list[str]:
        """List sorted secret key names (never values) for ``app_id``."""
        safe_id = self._require_capability(
            app_id,
            "list_keys",
            granted_capabilities=granted_capabilities,
            target=prefix if isinstance(prefix, str) else None,
        )
        valid_prefix = _validate_prefix(prefix)
        service = keychain_service_name(safe_id)
        try:
            keys = sorted(str(k) for k in self._backend.list_keys(service, prefix=valid_prefix))
        except KeychainBackendError as exc:
            self._emit_audit(
                app_id=safe_id,
                operation="list_keys",
                status="ERROR",
                target=valid_prefix,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            operation="list_keys",
            status="OK",
            target=valid_prefix,
            extra={"count": len(keys)},
        )
        return keys

    # ------------------------------------------------------------------
    # Structured RPC dispatch (for Process-Lane IPC v3 wiring)
    # ------------------------------------------------------------------

    def dispatch(
        self,
        app_id: str,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> SecretsResult:
        """Execute a secrets RPC operation and return a structured ``SecretsResult``.

        Fail-closed capability enforcement runs before parameter validation.
        """
        args = dict(params) if params is not None else {}
        normalized = method[len("secrets.") :] if method.startswith("secrets.") else method

        try:
            if normalized == "get":
                key = args.get("key")
                val = self.get(
                    app_id,
                    key,  # type: ignore[arg-type]
                    default=_MISSING,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                if val is _MISSING:
                    return SecretsResult(status="NOT_FOUND", value=None)
                return SecretsResult(status="OK", value=val)

            if normalized == "set":
                key = args.get("key")
                if "value" not in args:
                    self._require_capability(
                        app_id,
                        "set",
                        granted_capabilities=granted_capabilities,
                        target=key if isinstance(key, str) else None,
                    )
                    return SecretsResult(status="ERROR", error="missing required parameter: 'value'")
                self.set(
                    app_id,
                    key,  # type: ignore[arg-type]
                    args["value"],
                    granted_capabilities=granted_capabilities,
                )
                return SecretsResult(status="OK", value={"key": key})

            if normalized == "delete":
                key = args.get("key")
                deleted = self.delete(
                    app_id,
                    key,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                return SecretsResult(status="OK", value={"deleted": deleted})

            if normalized in ("list", "list_keys"):
                prefix = args.get("prefix")
                keys = self.list_keys(
                    app_id,
                    prefix=prefix,
                    granted_capabilities=granted_capabilities,
                )
                return SecretsResult(status="OK", value={"keys": keys})

            # Enforce capability check before disclosing unknown operation names.
            self._require_capability(
                app_id,
                normalized or "unknown",
                granted_capabilities=granted_capabilities,
            )
            return SecretsResult(status="ERROR", error=f"unknown secrets operation: {method!r}")

        except SecretsPermissionDeniedError as exc:
            return exc.to_result()
        except (AppSecretsError, InvalidAppIdError, ValueError, TypeError) as exc:
            return SecretsResult(status="ERROR", value=None, error=str(exc))


class AppScopedSecrets:
    """App-bound view over ``AppSecretsService`` for ``AppContext`` and ``SecureTokenStore``."""

    def __init__(
        self,
        service: AppSecretsService,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        self._service = service
        self._app_id = sanitize_app_id(app_id)
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )

    @property
    def app_id(self) -> str:
        return self._app_id

    @property
    def service_name(self) -> str:
        return self._service.service_name(self._app_id)

    def get(self, key: str, default: str | None = None) -> str | None:
        return self._service.get(
            self._app_id,
            key,
            default=default,
            granted_capabilities=self._granted_capabilities,
        )

    def exists(self, key: str) -> bool:
        return self._service.exists(
            self._app_id,
            key,
            granted_capabilities=self._granted_capabilities,
        )

    def set(self, key: str, value: str) -> None:
        self._service.set(
            self._app_id,
            key,
            value,
            granted_capabilities=self._granted_capabilities,
        )

    def delete(self, key: str) -> bool:
        return self._service.delete(
            self._app_id,
            key,
            granted_capabilities=self._granted_capabilities,
        )

    def list_keys(self, *, prefix: str | None = None) -> list[str]:
        return self._service.list_keys(
            self._app_id,
            prefix=prefix,
            granted_capabilities=self._granted_capabilities,
        )

    def dispatch(self, method: str, params: Mapping[str, Any] | None = None) -> SecretsResult:
        return self._service.dispatch(
            self._app_id,
            method,
            params,
            granted_capabilities=self._granted_capabilities,
        )


__all__ = [
    "AppScopedSecrets",
    "AppSecretsError",
    "AppSecretsService",
    "AuditCallback",
    "CapabilityGate",
    "InMemoryKeychainBackend",
    "InvalidAppIdError",
    "KEYCHAIN_SERVICE_PREFIX",
    "KeychainBackend",
    "KeychainBackendError",
    "KeychainRunner",
    "KeychainUnavailableError",
    "MacOSKeychainBackend",
    "SECRETS_CAPABILITY",
    "SecretsPermissionDeniedError",
    "SecretsResult",
    "SecretsStatus",
    "keychain_service_name",
]
