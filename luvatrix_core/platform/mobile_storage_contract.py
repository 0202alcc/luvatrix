"""Shared mobile contract for ``storage.app`` and ``secrets.app`` native bridges.

Reuses ``luvatrix_core.core.app_storage`` (P2-PR1) so method names, error codes,
app-id sanitization, namespace hashing, path-escape rejection, fail-closed
capability gating, and secret-free auditing are 100% consistent across desktop,
iOS, and Android.

This module sits directly under ``luvatrix_core/platform/`` (outside any single
OS runtime directory) so ``copy_package_tree_for_target`` preserves it on both
iOS and Android builds with zero cross-platform imports.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Collection, Mapping
from dataclasses import dataclass
import json
from pathlib import Path
import time
from typing import Any, Literal, Protocol

from luvatrix_core.core.app_storage import (
    STORAGE_CAPABILITY,
    AppStorageError,
    AppStorageService,
    AuditCallback,
    CapabilityGate,
    InvalidAppIdError,
    StoragePathEscapeError,
    StoragePermissionDeniedError,
    StorageResult,
    StorageStatus,
    app_storage_dir_name,
    sanitize_app_id,
)

SECRETS_CAPABILITY = "secrets.app"

BridgeErrorCode = Literal[
    "DENIED",
    "INVALID_PARAM",
    "NOT_FOUND",
    "PATH_ESCAPE",
    "UNAVAILABLE",
]

BRIDGE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "DENIED",
        "INVALID_PARAM",
        "NOT_FOUND",
        "PATH_ESCAPE",
        "UNAVAILABLE",
    }
)

MOBILE_BRIDGE_METHODS: frozenset[str] = frozenset(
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

_METHOD_ALIASES: Mapping[str, str] = {
    # Canonical mobile/IPC names
    "storage.kv.get": "storage.kv.get",
    "storage.kv.set": "storage.kv.set",
    "storage.kv.delete": "storage.kv.delete",
    "storage.kv.list": "storage.kv.list",
    "storage.file.read": "storage.file.read",
    "storage.file.write": "storage.file.write",
    "storage.file.delete": "storage.file.delete",
    "storage.file.list": "storage.file.list",
    "secrets.get": "secrets.get",
    "secrets.set": "secrets.set",
    "secrets.delete": "secrets.delete",
    "secrets.list_keys": "secrets.list_keys",
    # P2-PR1 desktop AppStorageService.dispatch aliases
    "storage.get": "storage.kv.get",
    "storage.set": "storage.kv.set",
    "storage.delete": "storage.kv.delete",
    "storage.list": "storage.kv.list",
    "storage.list_keys": "storage.kv.list",
    "storage.file_read": "storage.file.read",
    "storage.read_file": "storage.file.read",
    "storage.file_write": "storage.file.write",
    "storage.write_file": "storage.file.write",
    "storage.file_delete": "storage.file.delete",
    "storage.delete_file": "storage.file.delete",
    "storage.file_list": "storage.file.list",
    "storage.list_files": "storage.file.list",
}

_MAX_SECRET_KEY_LEN = 1024
_MISSING = object()


class MobileBridgeError(RuntimeError):
    """Base error for mobile storage and secrets bridge operations."""

    error_code: BridgeErrorCode = "UNAVAILABLE"


class SecretsInvalidParamError(ValueError, MobileBridgeError):
    """Raised when a secrets operation receives invalid parameters."""

    error_code: BridgeErrorCode = "INVALID_PARAM"


class SecretsUnavailableError(MobileBridgeError):
    """Raised when the platform Keychain/Keystore backend is unavailable."""

    error_code: BridgeErrorCode = "UNAVAILABLE"


@dataclass(frozen=True)
class BridgeResult:
    """Structured outcome returned by mobile ``storage.app`` / ``secrets.app`` bridges."""

    status: StorageStatus
    value: Any = None
    error: str | None = None
    error_code: BridgeErrorCode | None = None
    capability: str = STORAGE_CAPABILITY

    def to_storage_result(self) -> StorageResult:
        """Convert to a P2-PR1 ``StorageResult`` envelope."""
        return StorageResult(
            status=self.status,
            value=self.value,
            error=self.error,
            capability=self.capability,
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "capability": self.capability,
            "value": self.value,
        }
        if self.error_code is not None:
            payload["error_code"] = self.error_code
        if self.error is not None:
            payload["error"] = self.error
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "BridgeResult":
        status = str(payload.get("status", "ERROR"))
        if status not in ("OK", "DENIED", "NOT_FOUND", "ERROR"):
            raise ValueError(f"unsupported bridge status: {status!r}")
        raw_code = payload.get("error_code")
        error_code: BridgeErrorCode | None = None
        if raw_code is not None:
            code_str = str(raw_code)
            if code_str not in BRIDGE_ERROR_CODES:
                raise ValueError(f"unsupported bridge error_code: {code_str!r}")
            error_code = code_str  # type: ignore[assignment]
        error = payload.get("error")
        return cls(
            status=status,  # type: ignore[arg-type]
            value=payload.get("value"),
            error=str(error) if error is not None else None,
            error_code=error_code,
            capability=str(payload.get("capability") or STORAGE_CAPABILITY),
        )


class SecretsPermissionDeniedError(PermissionError, MobileBridgeError):
    """Raised when ``secrets.app`` capability enforcement denies an operation."""

    status: Literal["DENIED"] = "DENIED"
    error_code: BridgeErrorCode = "DENIED"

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

    def to_result(self) -> BridgeResult:
        return BridgeResult(
            status="DENIED",
            value=None,
            error=str(self),
            error_code="DENIED",
            capability=self.capability,
        )


class MobileSecretsBackend(Protocol):
    """Platform-native secrets backend contract (Keychain / AndroidKeyStore)."""

    def get_secret(self, app_id: str, key: str) -> str | None: ...

    def set_secret(self, app_id: str, key: str, value: str) -> None: ...

    def delete_secret(self, app_id: str, key: str) -> bool: ...

    def list_secret_keys(self, app_id: str, *, prefix: str | None = None) -> list[str]: ...


def normalize_bridge_method(method: str) -> str:
    """Resolve canonical mobile method name or raise ``ValueError``."""
    if not isinstance(method, str) or not method:
        raise ValueError("method must be a non-empty string")
    canonical = _METHOD_ALIASES.get(method)
    if canonical is None:
        raise ValueError(f"unknown mobile storage/secrets method: {method!r}")
    return canonical


def required_capability_for_method(method: str) -> str:
    """Return ``storage.app`` or ``secrets.app`` for a canonical bridge method."""
    canonical = normalize_bridge_method(method)
    return SECRETS_CAPABILITY if canonical.startswith("secrets.") else STORAGE_CAPABILITY


def validate_secret_key(key: object) -> str:
    if not isinstance(key, str) or not key:
        raise SecretsInvalidParamError("secret key must be a non-empty string")
    if len(key) > _MAX_SECRET_KEY_LEN:
        raise SecretsInvalidParamError(f"secret key exceeds maximum length ({_MAX_SECRET_KEY_LEN})")
    if "\x00" in key:
        raise SecretsInvalidParamError("secret key must not contain NUL bytes")
    return key


def validate_secret_value(value: object) -> str:
    if not isinstance(value, str):
        raise SecretsInvalidParamError("secret value must be a string")
    if "\x00" in value:
        raise SecretsInvalidParamError("secret value must not contain NUL bytes")
    return value


def validate_key_prefix(prefix: object) -> str | None:
    if prefix is None:
        return None
    if not isinstance(prefix, str):
        raise SecretsInvalidParamError("prefix must be a string or None")
    if "\x00" in prefix:
        raise SecretsInvalidParamError("prefix must not contain NUL bytes")
    return prefix


class MobileStorageSecretsBridge:
    """Unified host-side mobile bridge for ``storage.app`` and ``secrets.app``.

    Subclasses (``IOSStorageSecretsBridge``, ``AndroidStorageSecretsBridge``)
    supply platform base-directory resolution and platform-native secrets
    backends while sharing identical capability gating, namespace isolation,
    path-escape rejection, error codes, and secret-free audit logging.
    """

    platform: str = "mobile"

    def __init__(
        self,
        *,
        base_dir: str | Path,
        secrets_backend: MobileSecretsBackend,
        capability_gate: CapabilityGate | None = None,
        audit_logger: AuditCallback | None = None,
    ) -> None:
        self._storage = AppStorageService(
            base_dir=base_dir,
            capability_gate=None,
            audit_logger=None,
        )
        self._secrets_backend = secrets_backend
        self._capability_gate = capability_gate
        self._audit_logger = audit_logger
        self._internal_storage_caps = frozenset({STORAGE_CAPABILITY})

    @property
    def base_dir(self) -> Path:
        return self._storage.base_dir

    def __enter__(self) -> "MobileStorageSecretsBridge":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._storage.close()

    def close_app(self, app_id: str) -> None:
        self._storage.close_app(app_id)

    def app_root(self, app_id: str) -> Path:
        return self._storage.app_root(app_id)

    def storage_for_app(
        self,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> "AppScopedMobileStorage":
        safe_id = sanitize_app_id(app_id)
        frozen = frozenset(granted_capabilities) if granted_capabilities is not None else None
        return AppScopedMobileStorage(self, safe_id, granted_capabilities=frozen)

    def secrets_for_app(
        self,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> "AppScopedMobileSecrets":
        safe_id = sanitize_app_id(app_id)
        frozen = frozenset(granted_capabilities) if granted_capabilities is not None else None
        return AppScopedMobileSecrets(self, safe_id, granted_capabilities=frozen)

    # ------------------------------------------------------------------
    # Fail-closed capability enforcement & secret-free auditing
    # ------------------------------------------------------------------

    def _require_capability(
        self,
        app_id: str,
        *,
        capability: str,
        action: str,
        granted_capabilities: Collection[str] | None = None,
        target: str | None = None,
    ) -> str:
        safe_id = sanitize_app_id(app_id)
        denied_reason: str | None = None

        if granted_capabilities is None and self._capability_gate is None:
            denied_reason = f"missing capability {capability!r} (no capability gate or grant set configured)"
        elif granted_capabilities is not None and capability not in granted_capabilities:
            denied_reason = f"missing capability {capability!r} in granted capabilities"
        elif self._capability_gate is not None and not bool(self._capability_gate(safe_id, capability)):
            denied_reason = f"capability gate denied {capability!r} for app {safe_id!r}"

        if denied_reason is not None:
            self._emit_audit(
                app_id=safe_id,
                action=action,
                capability=capability,
                status="DENIED",
                error_code="DENIED",
                target=target,
                reason=denied_reason,
            )
            if capability == SECRETS_CAPABILITY:
                raise SecretsPermissionDeniedError(denied_reason, app_id=safe_id, operation=action)
            raise StoragePermissionDeniedError(denied_reason, app_id=safe_id, operation=action)

        return safe_id

    def _emit_audit(
        self,
        *,
        app_id: str,
        action: str,
        capability: str,
        status: StorageStatus,
        error_code: BridgeErrorCode | None = None,
        target: str | None = None,
        reason: str | None = None,
        extra: Mapping[str, object] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, object] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": app_id,
            "app_id": app_id,
            "capability": capability,
            "platform": self.platform,
            "status": status,
        }
        if error_code is not None:
            entry["error_code"] = error_code
        if target is not None:
            entry["target"] = target
        if reason is not None:
            entry["reason"] = reason
        if extra:
            entry.update(extra)
        self._audit_logger(entry)

    # ------------------------------------------------------------------
    # Direct secrets API (never logs or embeds secret values in errors)
    # ------------------------------------------------------------------

    def get_secret(
        self,
        app_id: str,
        key: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> str | None:
        safe_id = self._require_capability(
            app_id,
            capability=SECRETS_CAPABILITY,
            action="secrets.get",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        valid_key = validate_secret_key(key)
        try:
            value = self._secrets_backend.get_secret(safe_id, valid_key)
        except SecretsInvalidParamError:
            raise
        except Exception:
            reason = f"{self.platform} secrets backend unavailable during secrets.get"
            self._emit_audit(
                app_id=safe_id,
                action="secrets.get",
                capability=SECRETS_CAPABILITY,
                status="ERROR",
                error_code="UNAVAILABLE",
                target=valid_key,
                reason=reason,
            )
            raise SecretsUnavailableError(reason) from None

        if value is None:
            self._emit_audit(
                app_id=safe_id,
                action="secrets.get",
                capability=SECRETS_CAPABILITY,
                status="NOT_FOUND",
                error_code="NOT_FOUND",
                target=valid_key,
            )
            return None

        self._emit_audit(
            app_id=safe_id,
            action="secrets.get",
            capability=SECRETS_CAPABILITY,
            status="OK",
            target=valid_key,
            extra={"found": True, "size_bytes": len(value.encode("utf-8"))},
        )
        return value

    def set_secret(
        self,
        app_id: str,
        key: str,
        value: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        safe_id = self._require_capability(
            app_id,
            capability=SECRETS_CAPABILITY,
            action="secrets.set",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        valid_key = validate_secret_key(key)
        valid_value = validate_secret_value(value)
        try:
            self._secrets_backend.set_secret(safe_id, valid_key, valid_value)
        except SecretsInvalidParamError:
            raise
        except Exception:
            reason = f"{self.platform} secrets backend unavailable during secrets.set"
            self._emit_audit(
                app_id=safe_id,
                action="secrets.set",
                capability=SECRETS_CAPABILITY,
                status="ERROR",
                error_code="UNAVAILABLE",
                target=valid_key,
                reason=reason,
            )
            # Suppress __cause__ so raw backend exception text cannot leak secret values.
            raise SecretsUnavailableError(reason) from None

        self._emit_audit(
            app_id=safe_id,
            action="secrets.set",
            capability=SECRETS_CAPABILITY,
            status="OK",
            target=valid_key,
            extra={"size_bytes": len(valid_value.encode("utf-8"))},
        )

    def delete_secret(
        self,
        app_id: str,
        key: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        safe_id = self._require_capability(
            app_id,
            capability=SECRETS_CAPABILITY,
            action="secrets.delete",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        valid_key = validate_secret_key(key)
        try:
            deleted = bool(self._secrets_backend.delete_secret(safe_id, valid_key))
        except SecretsInvalidParamError:
            raise
        except Exception:
            reason = f"{self.platform} secrets backend unavailable during secrets.delete"
            self._emit_audit(
                app_id=safe_id,
                action="secrets.delete",
                capability=SECRETS_CAPABILITY,
                status="ERROR",
                error_code="UNAVAILABLE",
                target=valid_key,
                reason=reason,
            )
            raise SecretsUnavailableError(reason) from None

        self._emit_audit(
            app_id=safe_id,
            action="secrets.delete",
            capability=SECRETS_CAPABILITY,
            status="OK",
            target=valid_key,
            extra={"deleted": deleted},
        )
        return deleted

    def list_secret_keys(
        self,
        app_id: str,
        *,
        prefix: str | None = None,
        granted_capabilities: Collection[str] | None = None,
    ) -> list[str]:
        safe_id = self._require_capability(
            app_id,
            capability=SECRETS_CAPABILITY,
            action="secrets.list_keys",
            granted_capabilities=granted_capabilities,
            target=prefix if isinstance(prefix, str) else None,
        )
        valid_prefix = validate_key_prefix(prefix)
        try:
            keys = sorted(self._secrets_backend.list_secret_keys(safe_id, prefix=valid_prefix))
        except SecretsInvalidParamError:
            raise
        except Exception:
            reason = f"{self.platform} secrets backend unavailable during secrets.list_keys"
            self._emit_audit(
                app_id=safe_id,
                action="secrets.list_keys",
                capability=SECRETS_CAPABILITY,
                status="ERROR",
                error_code="UNAVAILABLE",
                target=valid_prefix,
                reason=reason,
            )
            raise SecretsUnavailableError(reason) from None

        if valid_prefix:
            keys = [k for k in keys if k.startswith(valid_prefix)]

        self._emit_audit(
            app_id=safe_id,
            action="secrets.list_keys",
            capability=SECRETS_CAPABILITY,
            status="OK",
            target=valid_prefix,
            extra={"count": len(keys)},
        )
        return keys

    # ------------------------------------------------------------------
    # Direct storage API (backed by P2-PR1 AppStorageService)
    # ------------------------------------------------------------------

    def kv_get(
        self,
        app_id: str,
        key: str,
        default: Any = None,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> Any:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.kv.get",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        val = self._storage.get(
            safe_id,
            key,
            default=_MISSING,
            granted_capabilities=self._internal_storage_caps,
        )
        found = val is not _MISSING
        self._emit_audit(
            app_id=safe_id,
            action="storage.kv.get",
            capability=STORAGE_CAPABILITY,
            status="OK" if found else "NOT_FOUND",
            error_code=None if found else "NOT_FOUND",
            target=key,
        )
        return val if found else default

    def kv_exists(
        self,
        app_id: str,
        key: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.kv.exists",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        found = self._storage.exists(
            safe_id,
            key,
            granted_capabilities=self._internal_storage_caps,
        )
        self._emit_audit(
            app_id=safe_id,
            action="storage.kv.exists",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=key,
            extra={"found": found},
        )
        return found

    def kv_set(
        self,
        app_id: str,
        key: str,
        value: Any,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.kv.set",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        self._storage.set(
            safe_id,
            key,
            value,
            granted_capabilities=self._internal_storage_caps,
        )
        self._emit_audit(
            app_id=safe_id,
            action="storage.kv.set",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=key,
        )

    def kv_delete(
        self,
        app_id: str,
        key: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.kv.delete",
            granted_capabilities=granted_capabilities,
            target=key if isinstance(key, str) else None,
        )
        deleted = self._storage.delete(
            safe_id,
            key,
            granted_capabilities=self._internal_storage_caps,
        )
        self._emit_audit(
            app_id=safe_id,
            action="storage.kv.delete",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=key,
            extra={"deleted": deleted},
        )
        return deleted

    def kv_list(
        self,
        app_id: str,
        *,
        prefix: str | None = None,
        granted_capabilities: Collection[str] | None = None,
    ) -> list[str]:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.kv.list",
            granted_capabilities=granted_capabilities,
            target=prefix if isinstance(prefix, str) else None,
        )
        keys = self._storage.list_keys(
            safe_id,
            prefix=prefix,
            granted_capabilities=self._internal_storage_caps,
        )
        self._emit_audit(
            app_id=safe_id,
            action="storage.kv.list",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=prefix,
            extra={"count": len(keys)},
        )
        return keys

    def file_read(
        self,
        app_id: str,
        rel_path: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bytes:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.file.read",
            granted_capabilities=granted_capabilities,
            target=rel_path if isinstance(rel_path, str) else None,
        )
        try:
            raw = self._storage.read_file(
                safe_id,
                rel_path,
                granted_capabilities=self._internal_storage_caps,
            )
        except FileNotFoundError:
            self._emit_audit(
                app_id=safe_id,
                action="storage.file.read",
                capability=STORAGE_CAPABILITY,
                status="NOT_FOUND",
                error_code="NOT_FOUND",
                target=rel_path,
            )
            raise
        except StoragePathEscapeError as exc:
            self._emit_audit(
                app_id=safe_id,
                action="storage.file.read",
                capability=STORAGE_CAPABILITY,
                status="ERROR",
                error_code="PATH_ESCAPE",
                target=rel_path if isinstance(rel_path, str) else None,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            action="storage.file.read",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=rel_path,
            extra={"bytes_read": len(raw)},
        )
        return raw

    def file_write(
        self,
        app_id: str,
        rel_path: str,
        data: bytes | bytearray | memoryview | str,
        *,
        encoding: str = "utf-8",
        granted_capabilities: Collection[str] | None = None,
    ) -> int:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.file.write",
            granted_capabilities=granted_capabilities,
            target=rel_path if isinstance(rel_path, str) else None,
        )
        try:
            written = self._storage.write_file(
                safe_id,
                rel_path,
                data,
                encoding=encoding,
                granted_capabilities=self._internal_storage_caps,
            )
        except StoragePathEscapeError as exc:
            self._emit_audit(
                app_id=safe_id,
                action="storage.file.write",
                capability=STORAGE_CAPABILITY,
                status="ERROR",
                error_code="PATH_ESCAPE",
                target=rel_path if isinstance(rel_path, str) else None,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            action="storage.file.write",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=rel_path,
            extra={"bytes_written": written},
        )
        return written

    def file_delete(
        self,
        app_id: str,
        rel_path: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.file.delete",
            granted_capabilities=granted_capabilities,
            target=rel_path if isinstance(rel_path, str) else None,
        )
        try:
            deleted = self._storage.delete_file(
                safe_id,
                rel_path,
                granted_capabilities=self._internal_storage_caps,
            )
        except StoragePathEscapeError as exc:
            self._emit_audit(
                app_id=safe_id,
                action="storage.file.delete",
                capability=STORAGE_CAPABILITY,
                status="ERROR",
                error_code="PATH_ESCAPE",
                target=rel_path if isinstance(rel_path, str) else None,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            action="storage.file.delete",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=rel_path,
            extra={"deleted": deleted},
        )
        return deleted

    def file_list(
        self,
        app_id: str,
        prefix: str = "",
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> list[str]:
        safe_id = self._require_capability(
            app_id,
            capability=STORAGE_CAPABILITY,
            action="storage.file.list",
            granted_capabilities=granted_capabilities,
            target=prefix if isinstance(prefix, str) else None,
        )
        try:
            files = self._storage.list_files(
                safe_id,
                prefix=prefix,
                granted_capabilities=self._internal_storage_caps,
            )
        except StoragePathEscapeError as exc:
            self._emit_audit(
                app_id=safe_id,
                action="storage.file.list",
                capability=STORAGE_CAPABILITY,
                status="ERROR",
                error_code="PATH_ESCAPE",
                target=prefix if isinstance(prefix, str) else None,
                reason=str(exc),
            )
            raise

        self._emit_audit(
            app_id=safe_id,
            action="storage.file.list",
            capability=STORAGE_CAPABILITY,
            status="OK",
            target=prefix,
            extra={"count": len(files)},
        )
        return files

    # ------------------------------------------------------------------
    # Structured RPC dispatch & JSON wire envelope
    # ------------------------------------------------------------------

    def dispatch(
        self,
        app_id: str,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> BridgeResult:
        """Dispatch a ``storage.*`` or ``secrets.*`` RPC with canonical error codes."""
        if params is not None and not isinstance(params, Mapping):
            return BridgeResult(
                status="ERROR",
                value=None,
                error="params must be a mapping",
                error_code="INVALID_PARAM",
                capability=STORAGE_CAPABILITY,
            )

        try:
            canonical = normalize_bridge_method(method)
        except ValueError as exc:
            return BridgeResult(
                status="ERROR",
                value=None,
                error=str(exc),
                error_code="INVALID_PARAM",
                capability=STORAGE_CAPABILITY,
            )

        capability = required_capability_for_method(canonical)
        args = dict(params) if params is not None else {}

        try:
            if canonical == "storage.kv.get":
                key = args.get("key")
                val = self.kv_get(
                    app_id,
                    key,  # type: ignore[arg-type]
                    default=_MISSING,
                    granted_capabilities=granted_capabilities,
                )
                if val is _MISSING:
                    return BridgeResult(
                        status="NOT_FOUND",
                        value=None,
                        error_code="NOT_FOUND",
                        capability=STORAGE_CAPABILITY,
                    )
                return BridgeResult(status="OK", value=val, capability=STORAGE_CAPABILITY)

            if canonical == "storage.kv.set":
                key = args.get("key")
                if "value" not in args:
                    self._require_capability(
                        app_id,
                        capability=STORAGE_CAPABILITY,
                        action="storage.kv.set",
                        granted_capabilities=granted_capabilities,
                        target=key if isinstance(key, str) else None,
                    )
                    return BridgeResult(
                        status="ERROR",
                        value=None,
                        error="missing required parameter: 'value'",
                        error_code="INVALID_PARAM",
                        capability=STORAGE_CAPABILITY,
                    )
                self.kv_set(
                    app_id,
                    key,  # type: ignore[arg-type]
                    args["value"],
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"key": key}, capability=STORAGE_CAPABILITY)

            if canonical == "storage.kv.delete":
                key = args.get("key")
                deleted = self.kv_delete(
                    app_id,
                    key,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"deleted": deleted}, capability=STORAGE_CAPABILITY)

            if canonical == "storage.kv.list":
                keys = self.kv_list(
                    app_id,
                    prefix=args.get("prefix"),
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"keys": keys}, capability=STORAGE_CAPABILITY)

            if canonical == "storage.file.read":
                rel_path = args.get("path")
                encoding = str(args.get("encoding", "base64")).lower()
                raw = self.file_read(
                    app_id,
                    rel_path,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                encoded = base64.b64encode(raw).decode("ascii") if encoding == "base64" else raw.decode(encoding)
                return BridgeResult(
                    status="OK",
                    value={"path": rel_path, "encoding": encoding, "data": encoded},
                    capability=STORAGE_CAPABILITY,
                )

            if canonical == "storage.file.write":
                rel_path = args.get("path")
                if "data" not in args:
                    self._require_capability(
                        app_id,
                        capability=STORAGE_CAPABILITY,
                        action="storage.file.write",
                        granted_capabilities=granted_capabilities,
                        target=rel_path if isinstance(rel_path, str) else None,
                    )
                    return BridgeResult(
                        status="ERROR",
                        value=None,
                        error="missing required parameter: 'data'",
                        error_code="INVALID_PARAM",
                        capability=STORAGE_CAPABILITY,
                    )
                data = args["data"]
                encoding = str(args.get("encoding", "utf-8")).lower()
                if isinstance(data, str) and encoding == "base64":
                    self._require_capability(
                        app_id,
                        capability=STORAGE_CAPABILITY,
                        action="storage.file.write",
                        granted_capabilities=granted_capabilities,
                        target=rel_path if isinstance(rel_path, str) else None,
                    )
                    raw_payload: bytes | str = base64.b64decode(data.encode("ascii"), validate=True)
                else:
                    raw_payload = data
                written = self.file_write(
                    app_id,
                    rel_path,  # type: ignore[arg-type]
                    raw_payload,
                    encoding=encoding if encoding != "base64" else "utf-8",
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(
                    status="OK",
                    value={"path": rel_path, "bytes_written": written},
                    capability=STORAGE_CAPABILITY,
                )

            if canonical == "storage.file.delete":
                rel_path = args.get("path")
                deleted = self.file_delete(
                    app_id,
                    rel_path,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"deleted": deleted}, capability=STORAGE_CAPABILITY)

            if canonical == "storage.file.list":
                prefix = args.get("prefix", "")
                if not isinstance(prefix, str):
                    self._require_capability(
                        app_id,
                        capability=STORAGE_CAPABILITY,
                        action="storage.file.list",
                        granted_capabilities=granted_capabilities,
                    )
                    return BridgeResult(
                        status="ERROR",
                        value=None,
                        error="prefix must be a string",
                        error_code="INVALID_PARAM",
                        capability=STORAGE_CAPABILITY,
                    )
                files = self.file_list(
                    app_id,
                    prefix=prefix,
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"files": files}, capability=STORAGE_CAPABILITY)

            if canonical == "secrets.get":
                key = args.get("key")
                secret = self.get_secret(
                    app_id,
                    key,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                if secret is None:
                    return BridgeResult(
                        status="NOT_FOUND",
                        value=None,
                        error_code="NOT_FOUND",
                        capability=SECRETS_CAPABILITY,
                    )
                return BridgeResult(status="OK", value=secret, capability=SECRETS_CAPABILITY)

            if canonical == "secrets.set":
                key = args.get("key")
                if "value" not in args:
                    self._require_capability(
                        app_id,
                        capability=SECRETS_CAPABILITY,
                        action="secrets.set",
                        granted_capabilities=granted_capabilities,
                        target=key if isinstance(key, str) else None,
                    )
                    return BridgeResult(
                        status="ERROR",
                        value=None,
                        error="missing required parameter: 'value'",
                        error_code="INVALID_PARAM",
                        capability=SECRETS_CAPABILITY,
                    )
                self.set_secret(
                    app_id,
                    key,  # type: ignore[arg-type]
                    args["value"],
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"key": key}, capability=SECRETS_CAPABILITY)

            if canonical == "secrets.delete":
                key = args.get("key")
                deleted = self.delete_secret(
                    app_id,
                    key,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"deleted": deleted}, capability=SECRETS_CAPABILITY)

            if canonical == "secrets.list_keys":
                keys = self.list_secret_keys(
                    app_id,
                    prefix=args.get("prefix"),
                    granted_capabilities=granted_capabilities,
                )
                return BridgeResult(status="OK", value={"keys": keys}, capability=SECRETS_CAPABILITY)

            return BridgeResult(
                status="ERROR",
                value=None,
                error=f"unknown mobile storage/secrets method: {method!r}",
                error_code="INVALID_PARAM",
                capability=capability,
            )

        except SecretsPermissionDeniedError as exc:
            return exc.to_result()
        except StoragePermissionDeniedError as exc:
            return BridgeResult(
                status="DENIED",
                value=None,
                error=str(exc),
                error_code="DENIED",
                capability=exc.capability,
            )
        except StoragePathEscapeError as exc:
            return BridgeResult(
                status="ERROR",
                value=None,
                error=str(exc),
                error_code="PATH_ESCAPE",
                capability=capability,
            )
        except FileNotFoundError as exc:
            return BridgeResult(
                status="NOT_FOUND",
                value=None,
                error=str(exc),
                error_code="NOT_FOUND",
                capability=capability,
            )
        except SecretsUnavailableError as exc:
            return BridgeResult(
                status="ERROR",
                value=None,
                error=str(exc),
                error_code="UNAVAILABLE",
                capability=SECRETS_CAPABILITY,
            )
        except (
            InvalidAppIdError,
            SecretsInvalidParamError,
            binascii.Error,
            LookupError,
            ValueError,
            TypeError,
            IsADirectoryError,
        ) as exc:
            return BridgeResult(
                status="ERROR",
                value=None,
                error=str(exc),
                error_code="INVALID_PARAM",
                capability=capability,
            )
        except (AppStorageError, OSError):
            return BridgeResult(
                status="ERROR",
                value=None,
                error=f"{self.platform} storage backend unavailable during {canonical}",
                error_code="UNAVAILABLE",
                capability=capability,
            )

    def dispatch_json(
        self,
        request_json: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> str:
        """Decode a JSON wire request ``{app_id, method, params}`` and return JSON."""
        try:
            payload = json.loads(request_json)
        except (TypeError, json.JSONDecodeError):
            result = BridgeResult(
                status="ERROR",
                value=None,
                error="malformed JSON request",
                error_code="INVALID_PARAM",
                capability=STORAGE_CAPABILITY,
            )
            return json.dumps(result.to_dict(), separators=(",", ":"), sort_keys=True)

        if not isinstance(payload, dict):
            result = BridgeResult(
                status="ERROR",
                value=None,
                error="request payload must be a JSON object",
                error_code="INVALID_PARAM",
                capability=STORAGE_CAPABILITY,
            )
            return json.dumps(result.to_dict(), separators=(",", ":"), sort_keys=True)

        result = self.dispatch(
            payload.get("app_id"),  # type: ignore[arg-type]
            payload.get("method"),  # type: ignore[arg-type]
            payload.get("params"),
            granted_capabilities=granted_capabilities,
        )
        return json.dumps(result.to_dict(), separators=(",", ":"), sort_keys=True)


class AppScopedMobileStorage:
    """App-bound mobile storage facade mirroring ``AppScopedStorage``."""

    def __init__(
        self,
        bridge: MobileStorageSecretsBridge,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        self._bridge = bridge
        self._app_id = sanitize_app_id(app_id)
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )

    @property
    def app_id(self) -> str:
        return self._app_id

    @property
    def root(self) -> Path:
        return self._bridge.app_root(self._app_id)

    def get(self, key: str, default: Any = None) -> Any:
        return self._bridge.kv_get(
            self._app_id,
            key,
            default=default,
            granted_capabilities=self._granted_capabilities,
        )

    def exists(self, key: str) -> bool:
        return self._bridge.kv_exists(
            self._app_id,
            key,
            granted_capabilities=self._granted_capabilities,
        )

    def set(self, key: str, value: Any) -> None:
        self._bridge.kv_set(
            self._app_id,
            key,
            value,
            granted_capabilities=self._granted_capabilities,
        )

    def delete(self, key: str) -> bool:
        return self._bridge.kv_delete(
            self._app_id,
            key,
            granted_capabilities=self._granted_capabilities,
        )

    def list_keys(self, *, prefix: str | None = None) -> list[str]:
        return self._bridge.kv_list(
            self._app_id,
            prefix=prefix,
            granted_capabilities=self._granted_capabilities,
        )

    def read_file(self, rel_path: str) -> bytes:
        return self._bridge.file_read(
            self._app_id,
            rel_path,
            granted_capabilities=self._granted_capabilities,
        )

    def read_text(self, rel_path: str, *, encoding: str = "utf-8") -> str:
        return self.read_file(rel_path).decode(encoding)

    def write_file(
        self,
        rel_path: str,
        data: bytes | bytearray | memoryview | str,
        *,
        encoding: str = "utf-8",
    ) -> int:
        return self._bridge.file_write(
            self._app_id,
            rel_path,
            data,
            encoding=encoding,
            granted_capabilities=self._granted_capabilities,
        )

    def write_text(self, rel_path: str, text: str, *, encoding: str = "utf-8") -> int:
        if not isinstance(text, str):
            raise TypeError("text must be a str")
        return self.write_file(rel_path, text, encoding=encoding)

    def delete_file(self, rel_path: str) -> bool:
        return self._bridge.file_delete(
            self._app_id,
            rel_path,
            granted_capabilities=self._granted_capabilities,
        )

    def list_files(self, prefix: str = "") -> list[str]:
        return self._bridge.file_list(
            self._app_id,
            prefix=prefix,
            granted_capabilities=self._granted_capabilities,
        )

    def dispatch(self, method: str, params: Mapping[str, Any] | None = None) -> BridgeResult:
        return self._bridge.dispatch(
            self._app_id,
            method,
            params,
            granted_capabilities=self._granted_capabilities,
        )


class AppScopedMobileSecrets:
    """App-bound mobile secrets facade compatible with ``SecureTokenStore``."""

    def __init__(
        self,
        bridge: MobileStorageSecretsBridge,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        self._bridge = bridge
        self._app_id = sanitize_app_id(app_id)
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )

    @property
    def app_id(self) -> str:
        return self._app_id

    def get(self, key: str) -> str | None:
        return self._bridge.get_secret(
            self._app_id,
            key,
            granted_capabilities=self._granted_capabilities,
        )

    def set(self, key: str, value: str) -> None:
        self._bridge.set_secret(
            self._app_id,
            key,
            value,
            granted_capabilities=self._granted_capabilities,
        )

    def delete(self, key: str) -> bool:
        return self._bridge.delete_secret(
            self._app_id,
            key,
            granted_capabilities=self._granted_capabilities,
        )

    def list_keys(self, *, prefix: str | None = None) -> list[str]:
        return self._bridge.list_secret_keys(
            self._app_id,
            prefix=prefix,
            granted_capabilities=self._granted_capabilities,
        )

    def dispatch(self, method: str, params: Mapping[str, Any] | None = None) -> BridgeResult:
        return self._bridge.dispatch(
            self._app_id,
            method,
            params,
            granted_capabilities=self._granted_capabilities,
        )


__all__ = [
    "AppScopedMobileSecrets",
    "AppScopedMobileStorage",
    "BRIDGE_ERROR_CODES",
    "BridgeErrorCode",
    "BridgeResult",
    "MOBILE_BRIDGE_METHODS",
    "MobileBridgeError",
    "MobileSecretsBackend",
    "MobileStorageSecretsBridge",
    "SECRETS_CAPABILITY",
    "STORAGE_CAPABILITY",
    "SecretsInvalidParamError",
    "SecretsPermissionDeniedError",
    "SecretsUnavailableError",
    "app_storage_dir_name",
    "normalize_bridge_method",
    "required_capability_for_method",
    "sanitize_app_id",
    "validate_key_prefix",
    "validate_secret_key",
    "validate_secret_value",
]
