"""Process-Lane IPC v3 RPC handlers for storage.app, secrets.app, desktop.*, and Tier 2 host RPCs.

Wires host-mediated per-app storage (`AppStorageService`), OS Keychain secrets
(`AppSecretsService`, strictly lazy-imported), macOS desktop hooks
(`MacOSDesktopHooks`, strictly lazy-imported with clean non-macOS `UNAVAILABLE`
degradation), and Tier 2 scoped FS / HTTP proxy RPCs (`register_host_rpcs`) onto
`RpcHandlerRegistry` and `RpcDispatcher`.

Zero PyObjC, AppKit, Foundation, Security, UserNotifications, or torch imports
are performed at module import time.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import math
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any

from .app_storage import AppStorageService, STORAGE_CAPABILITY
from .host_rpcs import (
    DEFAULT_FS_MAX_LIST_ENTRIES,
    DEFAULT_FS_MAX_READ_BYTES,
    DEFAULT_FS_MAX_WRITE_BYTES,
    DEFAULT_HTTP_MAX_REDIRECTS,
    DEFAULT_HTTP_MAX_RESPONSE_BYTES,
    DEFAULT_HTTP_TIMEOUT_S,
    HostHttpProxy,
    HttpTransport,
    ScopedFilesystemService,
    register_host_rpcs,
)
from .rpc_registry import (
    RpcCapabilityDeniedError,
    RpcHandlerRegistry,
    RpcInvalidParamsError,
    RpcRequest,
)

if TYPE_CHECKING:
    from .process_ipc import RpcDispatcher


CAPABILITY_STORAGE_APP = STORAGE_CAPABILITY
CAPABILITY_SECRETS_APP = "secrets.app"
CAPABILITY_DESKTOP_NOTIFICATIONS = "desktop.notifications"
CAPABILITY_DESKTOP_TRAY = "desktop.tray"
CAPABILITY_DESKTOP_SHORTCUTS = "desktop.shortcuts"
CAPABILITY_DESKTOP_OVERLAY = "desktop.overlay"

STORAGE_KV_RPC_METHODS: tuple[str, ...] = (
    "storage.kv.get",
    "storage.kv.set",
    "storage.kv.delete",
    "storage.kv.list",
)
STORAGE_FILE_RPC_METHODS: tuple[str, ...] = (
    "storage.file.read",
    "storage.file.write",
    "storage.file.delete",
    "storage.file.list",
)
STORAGE_RPC_METHODS: tuple[str, ...] = STORAGE_KV_RPC_METHODS + STORAGE_FILE_RPC_METHODS

SECRETS_RPC_METHODS: tuple[str, ...] = (
    "secrets.get",
    "secrets.set",
    "secrets.delete",
    "secrets.list_keys",
)

DESKTOP_NOTIFICATION_RPC_METHODS: tuple[str, ...] = (
    "desktop.notify",
    "desktop.notifications.send",
    "desktop.notifications.cancel",
)
DESKTOP_TRAY_RPC_METHODS: tuple[str, ...] = (
    "desktop.tray.configure",
    "desktop.tray.set",
    "desktop.tray.set_menu",
    "desktop.tray.set_background_mode",
    "desktop.tray.remove",
)
DESKTOP_SHORTCUT_RPC_METHODS: tuple[str, ...] = (
    "desktop.shortcuts.register",
    "desktop.shortcuts.unregister",
    "desktop.shortcuts.unregister_all",
    "desktop.shortcuts.list",
)
DESKTOP_OVERLAY_RPC_METHODS: tuple[str, ...] = (
    "desktop.overlay.configure",
    "desktop.overlay.set",
    "desktop.overlay.reset",
    "desktop.overlay.get",
)
DESKTOP_RPC_METHODS: tuple[str, ...] = (
    DESKTOP_NOTIFICATION_RPC_METHODS
    + DESKTOP_TRAY_RPC_METHODS
    + DESKTOP_SHORTCUT_RPC_METHODS
    + DESKTOP_OVERLAY_RPC_METHODS
)

AuditLogger = Callable[[dict[str, Any]], None]
DesktopEventProvider = Callable[[], list[dict[str, Any]]]

_MAX_MENU_DEPTH = 8


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _emit_audit(
    audit_logger: AuditLogger | None,
    *,
    action: str,
    app_id: str | None,
    capability: str,
    status: str,
    target: str | None = None,
    reason: str | None = None,
) -> None:
    if audit_logger is None:
        return
    entry: dict[str, Any] = {
        "ts_ns": time.time_ns(),
        "action": action,
        "actor": app_id or "desktop_rpc",
        "app_id": app_id or "",
        "capability": capability,
        "status": status,
        "sensor_type": "",
    }
    if target is not None:
        entry["target"] = target
    if reason is not None:
        entry["reason"] = reason
    audit_logger(entry)


def _resolve_app_id(
    request: RpcRequest,
    context: Any,
    default_app_id: str | None,
) -> str:
    """Resolve trusted host-side ``app_id`` (never from untrusted ``request.params``)."""
    candidates: list[Any] = [request.app_id]
    if isinstance(context, Mapping):
        candidates.append(context.get("app_id"))
        inner = context.get("ctx")
        if inner is not None:
            manifest = getattr(inner, "app_manifest", None)
            if manifest is not None:
                candidates.append(getattr(manifest, "app_id", None))
    elif context is not None:
        candidates.append(getattr(context, "app_id", None))
        inner = getattr(context, "ctx", None)
        if inner is not None:
            manifest = getattr(inner, "app_manifest", None)
            if manifest is not None:
                candidates.append(getattr(manifest, "app_id", None))
    candidates.append(default_app_id)

    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()

    raise RpcInvalidParamsError(
        f"RPC method {request.method!r} requires a host-assigned app_id in RPC context"
    )


def _extract_granted_capabilities(
    context: Any,
    verified_capability: str,
) -> frozenset[str]:
    """Return granted capabilities from host context, or the registry-verified capability."""
    raw: Any = None
    if isinstance(context, Mapping):
        raw = context.get("granted_capabilities")
        if raw is None and context.get("ctx") is not None:
            raw = getattr(context["ctx"], "granted_capabilities", None)
    elif context is not None:
        raw = getattr(context, "granted_capabilities", None)
        if raw is None:
            inner = getattr(context, "ctx", None)
            if inner is not None:
                raw = getattr(inner, "granted_capabilities", None)

    if isinstance(raw, Collection) and not isinstance(raw, (str, bytes)):
        return frozenset(str(cap) for cap in raw)
    return frozenset({verified_capability})


def _sanitize_secret_message(message: str, secret_value: Any) -> str:
    """Ensure a secret payload never appears in an error message or audit reason."""
    if isinstance(secret_value, str) and secret_value:
        if secret_value in message:
            message = message.replace(secret_value, "[REDACTED]")
    return message


def _mark_denied_audited(exc: RpcCapabilityDeniedError) -> RpcCapabilityDeniedError:
    setattr(exc, "_luvatrix_audited", True)
    return exc


def _require_str_param(
    params: Mapping[str, Any],
    name: str,
    *,
    non_empty: bool = False,
) -> str:
    value = params.get(name)
    if not isinstance(value, str):
        raise RpcInvalidParamsError(f"params.{name} must be a string")
    if non_empty and not value.strip():
        raise RpcInvalidParamsError(f"params.{name} must be a non-empty string")
    return value


def _optional_str_param(
    params: Mapping[str, Any],
    name: str,
    *,
    default: str | None = None,
) -> str | None:
    if name not in params or params[name] is None:
        return default
    value = params[name]
    if not isinstance(value, str):
        raise RpcInvalidParamsError(f"params.{name} must be a string or null")
    return value


def _optional_bool_param(
    params: Mapping[str, Any],
    name: str,
    *,
    default: bool | None = None,
) -> bool | None:
    if name not in params or params[name] is None:
        return default
    value = params[name]
    if not isinstance(value, bool):
        raise RpcInvalidParamsError(f"params.{name} must be a boolean")
    return value


def _require_bool_param(params: Mapping[str, Any], name: str) -> bool:
    value = params.get(name)
    if not isinstance(value, bool):
        raise RpcInvalidParamsError(f"params.{name} must be a boolean")
    return value


def _optional_int_param(
    params: Mapping[str, Any],
    name: str,
    *,
    default: int | None = None,
) -> int | None:
    if name not in params or params[name] is None:
        return default
    value = params[name]
    if isinstance(value, bool) or not isinstance(value, int):
        raise RpcInvalidParamsError(f"params.{name} must be an integer or null")
    return value


def _optional_float_param(
    params: Mapping[str, Any],
    name: str,
    *,
    default: float | None = None,
) -> float | None:
    if name not in params or params[name] is None:
        return default
    value = params[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RpcInvalidParamsError(f"params.{name} must be a finite number or null")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise RpcInvalidParamsError(f"params.{name} must be finite")
    return numeric


def _parse_tray_menu_items(raw_items: Any, *, depth: int = 0) -> tuple[Any, ...]:
    if raw_items is None:
        return ()
    if depth > _MAX_MENU_DEPTH:
        raise RpcInvalidParamsError(f"tray menu nesting exceeds maximum depth ({_MAX_MENU_DEPTH})")
    if not isinstance(raw_items, list):
        raise RpcInvalidParamsError("tray menu_items must be a list of objects")
    if not raw_items:
        return ()

    from luvatrix_core.platform.macos.desktop_hooks import TrayMenuItem

    parsed: list[Any] = []
    for idx, entry in enumerate(raw_items):
        if not isinstance(entry, Mapping):
            raise RpcInvalidParamsError(f"tray menu_items[{idx}] must be an object")
        item_id = entry.get("item_id")
        if not isinstance(item_id, str) or not item_id.strip():
            raise RpcInvalidParamsError(f"tray menu_items[{idx}].item_id must be a non-empty string")
        title = entry.get("title", "")
        if not isinstance(title, str):
            raise RpcInvalidParamsError(f"tray menu_items[{idx}].title must be a string")
        enabled = entry.get("enabled", True)
        checked = entry.get("checked", False)
        is_separator = entry.get("is_separator", False)
        key_equivalent = entry.get("key_equivalent", "")
        if not isinstance(enabled, bool):
            raise RpcInvalidParamsError(f"tray menu_items[{idx}].enabled must be a boolean")
        if not isinstance(checked, bool):
            raise RpcInvalidParamsError(f"tray menu_items[{idx}].checked must be a boolean")
        if not isinstance(is_separator, bool):
            raise RpcInvalidParamsError(f"tray menu_items[{idx}].is_separator must be a boolean")
        if not isinstance(key_equivalent, str):
            raise RpcInvalidParamsError(f"tray menu_items[{idx}].key_equivalent must be a string")
        submenu = _parse_tray_menu_items(entry.get("submenu"), depth=depth + 1)
        parsed.append(
            TrayMenuItem(
                item_id=item_id,
                title=title,
                enabled=enabled,
                checked=checked,
                is_separator=is_separator,
                key_equivalent=key_equivalent,
                submenu=submenu,
            )
        )
    return tuple(parsed)


# ---------------------------------------------------------------------------
# Auditing registry subclass (records fail-closed pre-check denials safely)
# ---------------------------------------------------------------------------


class _AuditingRpcHandlerRegistry(RpcHandlerRegistry):
    """``RpcHandlerRegistry`` that emits sanitized audit records on capability denial."""

    def __init__(self, audit_logger: AuditLogger) -> None:
        super().__init__()
        self._audit_logger = audit_logger

    def dispatch(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        context: Any = None,
        req_id: str | int | None = None,
        app_id: str | None = None,
        protocol_version: str = "3",
        granted_capabilities: Collection[str] | None = None,
        capability_checker: Callable[[str], bool] | None = None,
    ) -> Any:
        try:
            return super().dispatch(
                method,
                params,
                context=context,
                req_id=req_id,
                app_id=app_id,
                protocol_version=protocol_version,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )
        except RpcCapabilityDeniedError as exc:
            if not getattr(exc, "_luvatrix_audited", False):
                eff_app_id = app_id
                if eff_app_id is None and context is not None:
                    eff_app_id = getattr(context, "app_id", None)
                _emit_audit(
                    self._audit_logger,
                    action=method,
                    app_id=str(eff_app_id) if isinstance(eff_app_id, str) else None,
                    capability=exc.capability,
                    status="DENIED",
                    reason=f"capability {exc.capability!r} denied for {method!r}",
                )
            raise


# ---------------------------------------------------------------------------
# 1. Storage RPC wiring (storage.app)
# ---------------------------------------------------------------------------


def register_storage_rpcs(
    registry: RpcHandlerRegistry,
    storage_service: AppStorageService | None = None,
    *,
    base_dir: str | Path | None = None,
    audit_logger: AuditLogger | None = None,
    default_app_id: str | None = None,
) -> AppStorageService:
    """Register ``storage.kv.*`` and ``storage.file.*`` RPCs on ``registry``."""
    created_locally = storage_service is None
    service = (
        storage_service
        if storage_service is not None
        else AppStorageService(base_dir=base_dir, audit_logger=audit_logger)
    )
    extra_audit = None if created_locally else audit_logger

    def _run_storage(
        request: RpcRequest,
        context: Any,
        *,
        op: str,
        target_key: str | None = None,
    ) -> Any:
        app_id = _resolve_app_id(request, context, default_app_id)
        grants = _extract_granted_capabilities(context, CAPABILITY_STORAGE_APP)
        res = service.dispatch(app_id, op, request.params, granted_capabilities=grants)
        target = request.params.get(target_key) if target_key else None
        safe_target = target if isinstance(target, str) else None

        if res.status == "DENIED":
            _emit_audit(
                extra_audit,
                action=request.method,
                app_id=app_id,
                capability=CAPABILITY_STORAGE_APP,
                status="DENIED",
                target=safe_target,
                reason=res.error,
            )
            raise _mark_denied_audited(
                RpcCapabilityDeniedError(request.method, CAPABILITY_STORAGE_APP, res.error)
            )
        if res.status == "ERROR":
            _emit_audit(
                extra_audit,
                action=request.method,
                app_id=app_id,
                capability=CAPABILITY_STORAGE_APP,
                status="ERROR",
                target=safe_target,
                reason=res.error,
            )
            raise RpcInvalidParamsError(res.error or f"storage operation {request.method!r} failed")

        _emit_audit(
            extra_audit,
            action=request.method,
            app_id=app_id,
            capability=CAPABILITY_STORAGE_APP,
            status=res.status,
            target=safe_target,
        )
        return res

    def _handle_kv_get(request: RpcRequest, context: Any) -> dict[str, Any]:
        key = _require_str_param(request.params, "key", non_empty=True)
        res = _run_storage(request, context, op="storage.get", target_key="key")
        if res.status == "NOT_FOUND":
            return {"found": False, "key": key, "value": None, "status": "NOT_FOUND"}
        return {"found": True, "key": key, "value": res.value, "status": "OK"}

    def _handle_kv_set(request: RpcRequest, context: Any) -> dict[str, Any]:
        key = _require_str_param(request.params, "key", non_empty=True)
        if "value" not in request.params:
            raise RpcInvalidParamsError("missing required parameter: 'value'")
        _run_storage(request, context, op="storage.set", target_key="key")
        return {"key": key, "status": "OK"}

    def _handle_kv_delete(request: RpcRequest, context: Any) -> dict[str, Any]:
        key = _require_str_param(request.params, "key", non_empty=True)
        res = _run_storage(request, context, op="storage.delete", target_key="key")
        deleted = bool(res.value.get("deleted")) if isinstance(res.value, Mapping) else False
        return {"key": key, "deleted": deleted, "status": "OK"}

    def _handle_kv_list(request: RpcRequest, context: Any) -> dict[str, Any]:
        _optional_str_param(request.params, "prefix", default=None)
        res = _run_storage(request, context, op="storage.list", target_key="prefix")
        keys = list(res.value.get("keys", ())) if isinstance(res.value, Mapping) else []
        return {"keys": keys, "status": "OK"}

    def _handle_file_read(request: RpcRequest, context: Any) -> dict[str, Any]:
        rel_path = _require_str_param(request.params, "path", non_empty=True)
        res = _run_storage(request, context, op="storage.file_read", target_key="path")
        if res.status == "NOT_FOUND":
            return {"found": False, "path": rel_path, "encoding": None, "data": None, "status": "NOT_FOUND"}
        payload = dict(res.value) if isinstance(res.value, Mapping) else {}
        return {
            "found": True,
            "path": payload.get("path", rel_path),
            "encoding": payload.get("encoding"),
            "data": payload.get("data"),
            "status": "OK",
        }

    def _handle_file_write(request: RpcRequest, context: Any) -> dict[str, Any]:
        rel_path = _require_str_param(request.params, "path", non_empty=True)
        if "data" not in request.params:
            raise RpcInvalidParamsError("missing required parameter: 'data'")
        res = _run_storage(request, context, op="storage.file_write", target_key="path")
        payload = dict(res.value) if isinstance(res.value, Mapping) else {}
        return {
            "path": payload.get("path", rel_path),
            "bytes_written": int(payload.get("bytes_written", 0)),
            "status": "OK",
        }

    def _handle_file_delete(request: RpcRequest, context: Any) -> dict[str, Any]:
        rel_path = _require_str_param(request.params, "path", non_empty=True)
        res = _run_storage(request, context, op="storage.file_delete", target_key="path")
        deleted = bool(res.value.get("deleted")) if isinstance(res.value, Mapping) else False
        return {"path": rel_path, "deleted": deleted, "status": "OK"}

    def _handle_file_list(request: RpcRequest, context: Any) -> dict[str, Any]:
        _optional_str_param(request.params, "prefix", default="")
        res = _run_storage(request, context, op="storage.file_list", target_key="prefix")
        files = list(res.value.get("files", ())) if isinstance(res.value, Mapping) else []
        return {"files": files, "status": "OK"}

    registry.register_method(
        "storage.kv.get",
        _handle_kv_get,
        capability=CAPABILITY_STORAGE_APP,
        description="Read a JSON value from per-app SQLite KV storage",
    )
    registry.register_method(
        "storage.kv.set",
        _handle_kv_set,
        capability=CAPABILITY_STORAGE_APP,
        description="Atomically write a JSON value to per-app SQLite KV storage",
    )
    registry.register_method(
        "storage.kv.delete",
        _handle_kv_delete,
        capability=CAPABILITY_STORAGE_APP,
        description="Delete a key from per-app SQLite KV storage",
    )
    registry.register_method(
        "storage.kv.list",
        _handle_kv_list,
        capability=CAPABILITY_STORAGE_APP,
        description="List keys in per-app SQLite KV storage",
    )
    registry.register_method(
        "storage.file.read",
        _handle_file_read,
        capability=CAPABILITY_STORAGE_APP,
        description="Read a file inside per-app scoped storage",
    )
    registry.register_method(
        "storage.file.write",
        _handle_file_write,
        capability=CAPABILITY_STORAGE_APP,
        description="Atomically write a file inside per-app scoped storage",
    )
    registry.register_method(
        "storage.file.delete",
        _handle_file_delete,
        capability=CAPABILITY_STORAGE_APP,
        description="Delete a file inside per-app scoped storage",
    )
    registry.register_method(
        "storage.file.list",
        _handle_file_list,
        capability=CAPABILITY_STORAGE_APP,
        description="List files inside per-app scoped storage",
    )
    return service


# ---------------------------------------------------------------------------
# 2. Secrets RPC wiring (secrets.app) — strictly lazy keychain import
# ---------------------------------------------------------------------------


def _create_default_secrets_service(
    *,
    backend: Any | None = None,
    audit_logger: AuditLogger | None = None,
) -> Any:
    from luvatrix_core.platform.macos.keychain import AppSecretsService

    return AppSecretsService(backend=backend, audit_logger=audit_logger)


def register_secrets_rpcs(
    registry: RpcHandlerRegistry,
    secrets_service: Any | None = None,
    *,
    backend: Any | None = None,
    audit_logger: AuditLogger | None = None,
    default_app_id: str | None = None,
) -> Any:
    """Register ``secrets.{get,set,delete,list_keys}`` RPCs on ``registry``."""
    created_locally = secrets_service is None
    service = (
        secrets_service
        if secrets_service is not None
        else _create_default_secrets_service(backend=backend, audit_logger=audit_logger)
    )
    extra_audit = None if created_locally else audit_logger

    def _run_secrets(
        request: RpcRequest,
        context: Any,
        *,
        method: str,
        target_key: str | None = None,
    ) -> Any:
        app_id = _resolve_app_id(request, context, default_app_id)
        grants = _extract_granted_capabilities(context, CAPABILITY_SECRETS_APP)
        secret_value = request.params.get("value")
        target = request.params.get(target_key) if target_key else None
        safe_target = target if isinstance(target, str) else None

        try:
            res = service.dispatch(app_id, method, request.params, granted_capabilities=grants)
        except Exception as exc:  # noqa: BLE001 - scrub secret values before propagating
            safe_msg = _sanitize_secret_message(str(exc), secret_value)
            _emit_audit(
                extra_audit,
                action=request.method,
                app_id=app_id,
                capability=CAPABILITY_SECRETS_APP,
                status="ERROR",
                target=safe_target,
                reason=safe_msg,
            )
            raise RuntimeError(safe_msg) from None

        if res.status == "DENIED":
            safe_reason = _sanitize_secret_message(res.error or "", secret_value)
            _emit_audit(
                extra_audit,
                action=request.method,
                app_id=app_id,
                capability=CAPABILITY_SECRETS_APP,
                status="DENIED",
                target=safe_target,
                reason=safe_reason or None,
            )
            raise _mark_denied_audited(
                RpcCapabilityDeniedError(request.method, CAPABILITY_SECRETS_APP, safe_reason or None)
            )
        if res.status == "ERROR":
            safe_err = _sanitize_secret_message(
                res.error or f"secrets operation {request.method!r} failed",
                secret_value,
            )
            _emit_audit(
                extra_audit,
                action=request.method,
                app_id=app_id,
                capability=CAPABILITY_SECRETS_APP,
                status="ERROR",
                target=safe_target,
                reason=safe_err,
            )
            raise RuntimeError(safe_err)

        _emit_audit(
            extra_audit,
            action=request.method,
            app_id=app_id,
            capability=CAPABILITY_SECRETS_APP,
            status=res.status,
            target=safe_target,
        )
        return res

    def _handle_secrets_get(request: RpcRequest, context: Any) -> dict[str, Any]:
        key = _require_str_param(request.params, "key", non_empty=True)
        res = _run_secrets(request, context, method="secrets.get", target_key="key")
        if res.status == "NOT_FOUND":
            return {"found": False, "key": key, "value": None, "status": "NOT_FOUND"}
        return {"found": True, "key": key, "value": res.value, "status": "OK"}

    def _handle_secrets_set(request: RpcRequest, context: Any) -> dict[str, Any]:
        key = _require_str_param(request.params, "key", non_empty=True)
        if "value" not in request.params:
            raise RpcInvalidParamsError("missing required parameter: 'value'")
        if not isinstance(request.params["value"], str):
            raise RpcInvalidParamsError("params.value must be a string")
        _run_secrets(request, context, method="secrets.set", target_key="key")
        return {"key": key, "status": "OK"}

    def _handle_secrets_delete(request: RpcRequest, context: Any) -> dict[str, Any]:
        key = _require_str_param(request.params, "key", non_empty=True)
        res = _run_secrets(request, context, method="secrets.delete", target_key="key")
        deleted = bool(res.value.get("deleted")) if isinstance(res.value, Mapping) else False
        return {"key": key, "deleted": deleted, "status": "OK"}

    def _handle_secrets_list_keys(request: RpcRequest, context: Any) -> dict[str, Any]:
        _optional_str_param(request.params, "prefix", default=None)
        res = _run_secrets(request, context, method="secrets.list_keys", target_key="prefix")
        keys = list(res.value.get("keys", ())) if isinstance(res.value, Mapping) else []
        return {"keys": keys, "status": "OK"}

    registry.register_method(
        "secrets.get",
        _handle_secrets_get,
        capability=CAPABILITY_SECRETS_APP,
        description="Read a secret from per-app OS Keychain namespace",
    )
    registry.register_method(
        "secrets.set",
        _handle_secrets_set,
        capability=CAPABILITY_SECRETS_APP,
        description="Store a secret in per-app OS Keychain namespace",
    )
    registry.register_method(
        "secrets.delete",
        _handle_secrets_delete,
        capability=CAPABILITY_SECRETS_APP,
        description="Delete a secret from per-app OS Keychain namespace",
    )
    registry.register_method(
        "secrets.list_keys",
        _handle_secrets_list_keys,
        capability=CAPABILITY_SECRETS_APP,
        description="List secret key names (never values) for the app",
    )
    return service


# ---------------------------------------------------------------------------
# 3. Desktop OS hooks RPC wiring (desktop.*) — strictly lazy macOS import
# ---------------------------------------------------------------------------


class _LazyDesktopHooksHolder:
    """Thread-safe lazy initializer for ``MacOSDesktopHooks`` with request-scoped auth."""

    def __init__(
        self,
        *,
        hooks: Any | None = None,
        capability_checker: Iterable[str] | Callable[[str], bool] | None = None,
        audit_logger: AuditLogger | None = None,
        platform_name: str | None = None,
        notification_backend: Any | None = None,
        tray_backend: Any | None = None,
        shortcut_backend: Any | None = None,
        overlay_backend: Any | None = None,
        window: object | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._hooks: Any | None = hooks
        self._external_hooks = hooks is not None
        self._explicit_checker = capability_checker
        self._audit_logger = audit_logger
        self._platform_name = platform_name
        self._notification_backend = notification_backend
        self._tray_backend = tray_backend
        self._shortcut_backend = shortcut_backend
        self._overlay_backend = overlay_backend
        self._window = window
        self._local = threading.local()

    @contextmanager
    def authorized_capability(self, capability: str):
        prev = getattr(self._local, "capability", None)
        self._local.capability = capability
        try:
            yield
        finally:
            self._local.capability = prev

    def _request_capability_check(self, capability: str) -> bool:
        if self._explicit_checker is not None:
            if callable(self._explicit_checker):
                if not self._explicit_checker(capability):
                    return False
            elif capability not in self._explicit_checker:
                return False
        return getattr(self._local, "capability", None) == capability

    def get_if_initialized(self) -> Any | None:
        with self._lock:
            return self._hooks

    def get(self) -> Any:
        with self._lock:
            if self._hooks is not None:
                return self._hooks
            from luvatrix_core.platform.macos.desktop_hooks import MacOSDesktopHooks

            self._hooks = MacOSDesktopHooks(
                capability_checker=self._request_capability_check,
                notification_backend=self._notification_backend,
                tray_backend=self._tray_backend,
                shortcut_backend=self._shortcut_backend,
                overlay_backend=self._overlay_backend,
                window=self._window,
                audit_logger=self._audit_logger,
                platform_name=self._platform_name,
            )
            return self._hooks

    def drain_desktop_events(self) -> list[dict[str, Any]]:
        hooks = self.get_if_initialized()
        if hooks is None:
            return []
        raw_events = hooks.drain_events()
        out: list[dict[str, Any]] = []
        for ev in raw_events:
            if hasattr(ev, "to_dict"):
                out.append(dict(ev.to_dict()))
            elif isinstance(ev, Mapping):
                out.append(dict(ev))
        return out

    def close(self) -> None:
        hooks = self.get_if_initialized()
        if hooks is not None:
            close_fn = getattr(hooks, "close", None)
            if callable(close_fn):
                close_fn()


@dataclass(frozen=True)
class DesktopRpcHandle:
    """Handle returned by ``register_desktop_rpcs`` for event draining and teardown."""

    _holder: _LazyDesktopHooksHolder

    @property
    def hooks(self) -> Any:
        return self._holder.get()

    @property
    def hooks_if_initialized(self) -> Any | None:
        return self._holder.get_if_initialized()

    def drain_desktop_events(self) -> list[dict[str, Any]]:
        return self._holder.drain_desktop_events()

    def drain_events(self) -> list[dict[str, Any]]:
        return self._holder.drain_desktop_events()

    def close(self) -> None:
        self._holder.close()


def _unwrap_hook_result(request: RpcRequest, capability: str, result: Any) -> dict[str, Any]:
    payload = result.to_dict() if hasattr(result, "to_dict") else dict(result)
    if payload.get("status") == "DENIED":
        reason = payload.get("reason")
        raise _mark_denied_audited(
            RpcCapabilityDeniedError(
                request.method,
                capability,
                str(reason) if reason is not None else None,
            )
        )
    return payload


def register_desktop_rpcs(
    registry: RpcHandlerRegistry,
    desktop_hooks: Any | None = None,
    *,
    capability_checker: Iterable[str] | Callable[[str], bool] | None = None,
    audit_logger: AuditLogger | None = None,
    platform_name: str | None = None,
    notification_backend: Any | None = None,
    tray_backend: Any | None = None,
    shortcut_backend: Any | None = None,
    overlay_backend: Any | None = None,
    window: object | None = None,
) -> DesktopRpcHandle:
    """Register ``desktop.notify``/``notifications.*``, ``tray.*``, ``shortcuts.*``, and ``overlay.*`` RPCs."""
    holder = _LazyDesktopHooksHolder(
        hooks=desktop_hooks,
        capability_checker=capability_checker,
        audit_logger=audit_logger,
        platform_name=platform_name,
        notification_backend=notification_backend,
        tray_backend=tray_backend,
        shortcut_backend=shortcut_backend,
        overlay_backend=overlay_backend,
        window=window,
    )

    # -- Notifications (desktop.notifications) -------------------------------

    def _handle_notification_send(request: RpcRequest, _context: Any) -> dict[str, Any]:
        params = request.params
        title = _require_str_param(params, "title", non_empty=True)
        body = _optional_str_param(params, "body", default="") or ""
        subtitle = _optional_str_param(params, "subtitle", default="") or ""
        notification_id = _optional_str_param(params, "notification_id", default=None)
        sound = _optional_bool_param(params, "sound", default=True)
        badge = _optional_int_param(params, "badge", default=None)
        action_url = _optional_str_param(params, "action_url", default=None)
        raw_metadata = params.get("metadata")
        if raw_metadata is not None and not isinstance(raw_metadata, Mapping):
            raise RpcInvalidParamsError("params.metadata must be an object or null")
        metadata = dict(raw_metadata) if raw_metadata is not None else None

        with holder.authorized_capability(CAPABILITY_DESKTOP_NOTIFICATIONS):
            hooks = holder.get()
            try:
                res = hooks.notifications.send(
                    title,
                    body,
                    subtitle=subtitle,
                    notification_id=notification_id,
                    sound=True if sound is None else sound,
                    badge=badge,
                    action_url=action_url,
                    metadata=metadata,
                )
            except (ValueError, TypeError) as exc:
                raise RpcInvalidParamsError(str(exc)) from exc
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_NOTIFICATIONS, res)

    def _handle_notification_cancel(request: RpcRequest, _context: Any) -> dict[str, Any]:
        notification_id = _require_str_param(request.params, "notification_id", non_empty=True)
        with holder.authorized_capability(CAPABILITY_DESKTOP_NOTIFICATIONS):
            hooks = holder.get()
            res = hooks.notifications.cancel(notification_id)
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_NOTIFICATIONS, res)

    # -- Tray (desktop.tray) -------------------------------------------------

    def _handle_tray_set(request: RpcRequest, _context: Any) -> dict[str, Any]:
        params = request.params
        title = _optional_str_param(params, "title", default="") or ""
        tooltip = _optional_str_param(params, "tooltip", default="") or ""
        icon_path = _optional_str_param(params, "icon_path", default=None)
        template_icon = _optional_bool_param(params, "template_icon", default=True)
        background_mode = _optional_bool_param(params, "background_mode", default=False)
        raw_items = params.get("menu_items", params.get("items"))
        menu_items = _parse_tray_menu_items(raw_items)

        with holder.authorized_capability(CAPABILITY_DESKTOP_TRAY):
            hooks = holder.get()
            try:
                res = hooks.tray.set_tray(
                    title=title,
                    tooltip=tooltip,
                    icon_path=icon_path,
                    template_icon=True if template_icon is None else template_icon,
                    menu_items=menu_items,
                    background_mode=False if background_mode is None else background_mode,
                )
            except (ValueError, TypeError) as exc:
                raise RpcInvalidParamsError(str(exc)) from exc
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_TRAY, res)

    def _handle_tray_set_menu(request: RpcRequest, _context: Any) -> dict[str, Any]:
        params = request.params
        if "menu_items" in params:
            raw_items = params["menu_items"]
        elif "items" in params:
            raw_items = params["items"]
        else:
            raise RpcInvalidParamsError("params.menu_items is required")
        menu_items = _parse_tray_menu_items(raw_items)
        with holder.authorized_capability(CAPABILITY_DESKTOP_TRAY):
            hooks = holder.get()
            try:
                res = hooks.tray.set_menu(menu_items)
            except (ValueError, TypeError) as exc:
                raise RpcInvalidParamsError(str(exc)) from exc
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_TRAY, res)

    def _handle_tray_set_background_mode(request: RpcRequest, _context: Any) -> dict[str, Any]:
        enabled = _require_bool_param(request.params, "enabled")
        with holder.authorized_capability(CAPABILITY_DESKTOP_TRAY):
            hooks = holder.get()
            res = hooks.tray.set_background_mode(enabled)
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_TRAY, res)

    def _handle_tray_remove(request: RpcRequest, _context: Any) -> dict[str, Any]:
        with holder.authorized_capability(CAPABILITY_DESKTOP_TRAY):
            hooks = holder.get()
            res = hooks.tray.remove()
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_TRAY, res)

    # -- Shortcuts (desktop.shortcuts) ---------------------------------------

    def _handle_shortcut_register(request: RpcRequest, _context: Any) -> dict[str, Any]:
        params = request.params
        shortcut_id = _require_str_param(params, "shortcut_id", non_empty=True)
        accelerator = _require_str_param(params, "accelerator", non_empty=True)
        description = _optional_str_param(params, "description", default="") or ""
        with holder.authorized_capability(CAPABILITY_DESKTOP_SHORTCUTS):
            hooks = holder.get()
            try:
                res = hooks.shortcuts.register_shortcut(
                    shortcut_id,
                    accelerator,
                    description=description,
                )
            except (ValueError, TypeError) as exc:
                raise RpcInvalidParamsError(str(exc)) from exc
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_SHORTCUTS, res)

    def _handle_shortcut_unregister(request: RpcRequest, _context: Any) -> dict[str, Any]:
        shortcut_id = _require_str_param(request.params, "shortcut_id", non_empty=True)
        with holder.authorized_capability(CAPABILITY_DESKTOP_SHORTCUTS):
            hooks = holder.get()
            res = hooks.shortcuts.unregister_shortcut(shortcut_id)
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_SHORTCUTS, res)

    def _handle_shortcut_unregister_all(request: RpcRequest, _context: Any) -> dict[str, Any]:
        with holder.authorized_capability(CAPABILITY_DESKTOP_SHORTCUTS):
            hooks = holder.get()
            res = hooks.shortcuts.unregister_all()
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_SHORTCUTS, res)

    def _handle_shortcut_list(request: RpcRequest, _context: Any) -> dict[str, Any]:
        with holder.authorized_capability(CAPABILITY_DESKTOP_SHORTCUTS):
            hooks = holder.get()
            if not hooks.shortcuts.is_granted:
                raise RpcCapabilityDeniedError(
                    request.method,
                    CAPABILITY_DESKTOP_SHORTCUTS,
                    f"missing capability: {CAPABILITY_DESKTOP_SHORTCUTS}",
                )
            backend_name = getattr(hooks.shortcuts.backend, "backend_name", "none")
            if not hooks.shortcuts.is_available:
                return {
                    "status": "UNAVAILABLE",
                    "backend": backend_name,
                    "shortcuts": [],
                    "reason": "shortcuts backend unavailable",
                }
            regs = hooks.shortcuts.list_shortcuts()
            return {
                "status": "OK",
                "backend": backend_name,
                "shortcuts": [reg.to_dict() for reg in regs],
            }

    # -- Overlay (desktop.overlay) -------------------------------------------

    def _handle_overlay_configure(request: RpcRequest, _context: Any) -> dict[str, Any]:
        params = request.params
        always_on_top = _optional_bool_param(params, "always_on_top", default=None)
        frameless = _optional_bool_param(params, "frameless", default=None)
        click_through = _optional_bool_param(params, "click_through", default=None)
        opacity = _optional_float_param(params, "opacity", default=None)
        with holder.authorized_capability(CAPABILITY_DESKTOP_OVERLAY):
            hooks = holder.get()
            try:
                res = hooks.overlay.configure_overlay(
                    always_on_top=always_on_top,
                    frameless=frameless,
                    click_through=click_through,
                    opacity=opacity,
                )
            except (ValueError, TypeError) as exc:
                raise RpcInvalidParamsError(str(exc)) from exc
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_OVERLAY, res)

    def _handle_overlay_reset(request: RpcRequest, _context: Any) -> dict[str, Any]:
        with holder.authorized_capability(CAPABILITY_DESKTOP_OVERLAY):
            hooks = holder.get()
            res = hooks.overlay.reset()
        return _unwrap_hook_result(request, CAPABILITY_DESKTOP_OVERLAY, res)

    def _handle_overlay_get(request: RpcRequest, _context: Any) -> dict[str, Any]:
        with holder.authorized_capability(CAPABILITY_DESKTOP_OVERLAY):
            hooks = holder.get()
            if not hooks.overlay.is_granted:
                raise RpcCapabilityDeniedError(
                    request.method,
                    CAPABILITY_DESKTOP_OVERLAY,
                    f"missing capability: {CAPABILITY_DESKTOP_OVERLAY}",
                )
            backend_name = getattr(hooks.overlay.backend, "backend_name", "none")
            state_dict = hooks.overlay.state.to_dict()
            if not hooks.overlay.is_available:
                return {
                    "status": "UNAVAILABLE",
                    "backend": backend_name,
                    "state": state_dict,
                    "reason": "overlay backend unavailable",
                }
            return {
                "status": "OK",
                "backend": backend_name,
                "state": state_dict,
            }

    # -- Registration --------------------------------------------------------

    registry.register_method(
        "desktop.notify",
        _handle_notification_send,
        capability=CAPABILITY_DESKTOP_NOTIFICATIONS,
        description="Send a native desktop notification (alias for desktop.notifications.send)",
    )
    registry.register_method(
        "desktop.notifications.send",
        _handle_notification_send,
        capability=CAPABILITY_DESKTOP_NOTIFICATIONS,
        description="Send a native desktop notification",
    )
    registry.register_method(
        "desktop.notifications.cancel",
        _handle_notification_cancel,
        capability=CAPABILITY_DESKTOP_NOTIFICATIONS,
        description="Cancel a pending or delivered desktop notification",
    )
    registry.register_method(
        "desktop.tray.configure",
        _handle_tray_set,
        capability=CAPABILITY_DESKTOP_TRAY,
        description="Configure the desktop system tray item and menu",
    )
    registry.register_method(
        "desktop.tray.set",
        _handle_tray_set,
        capability=CAPABILITY_DESKTOP_TRAY,
        description="Configure the desktop system tray item (alias for desktop.tray.configure)",
    )
    registry.register_method(
        "desktop.tray.set_menu",
        _handle_tray_set_menu,
        capability=CAPABILITY_DESKTOP_TRAY,
        description="Replace the desktop system tray menu items",
    )
    registry.register_method(
        "desktop.tray.set_background_mode",
        _handle_tray_set_background_mode,
        capability=CAPABILITY_DESKTOP_TRAY,
        description="Toggle background tray-persistent lifecycle mode",
    )
    registry.register_method(
        "desktop.tray.remove",
        _handle_tray_remove,
        capability=CAPABILITY_DESKTOP_TRAY,
        description="Remove the desktop system tray item",
    )
    registry.register_method(
        "desktop.shortcuts.register",
        _handle_shortcut_register,
        capability=CAPABILITY_DESKTOP_SHORTCUTS,
        description="Register a global desktop keyboard shortcut",
    )
    registry.register_method(
        "desktop.shortcuts.unregister",
        _handle_shortcut_unregister,
        capability=CAPABILITY_DESKTOP_SHORTCUTS,
        description="Unregister a global desktop keyboard shortcut by ID",
    )
    registry.register_method(
        "desktop.shortcuts.unregister_all",
        _handle_shortcut_unregister_all,
        capability=CAPABILITY_DESKTOP_SHORTCUTS,
        description="Unregister all global desktop keyboard shortcuts",
    )
    registry.register_method(
        "desktop.shortcuts.list",
        _handle_shortcut_list,
        capability=CAPABILITY_DESKTOP_SHORTCUTS,
        description="List registered global desktop keyboard shortcuts",
    )
    registry.register_method(
        "desktop.overlay.configure",
        _handle_overlay_configure,
        capability=CAPABILITY_DESKTOP_OVERLAY,
        description="Configure always-on-top, frameless, click-through, and opacity overlay settings",
    )
    registry.register_method(
        "desktop.overlay.set",
        _handle_overlay_configure,
        capability=CAPABILITY_DESKTOP_OVERLAY,
        description="Configure overlay settings (alias for desktop.overlay.configure)",
    )
    registry.register_method(
        "desktop.overlay.reset",
        _handle_overlay_reset,
        capability=CAPABILITY_DESKTOP_OVERLAY,
        description="Reset window overlay properties to defaults",
    )
    registry.register_method(
        "desktop.overlay.get",
        _handle_overlay_get,
        capability=CAPABILITY_DESKTOP_OVERLAY,
        description="Return current window overlay state",
    )

    return DesktopRpcHandle(_holder=holder)


# ---------------------------------------------------------------------------
# 4. Convenience unified assembler for ProcessLifecycleClient / RpcDispatcher
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DesktopRpcBundle:
    """Unified IPC v3 RPC registry, dispatcher, services, and event provider."""

    registry: RpcHandlerRegistry
    dispatcher: Any  # RpcDispatcher
    storage_service: AppStorageService
    secrets_service: Any
    desktop_handle: DesktopRpcHandle
    fs_service: ScopedFilesystemService | None
    http_proxy: HostHttpProxy | None
    drain_desktop_events: DesktopEventProvider

    @property
    def desktop_hooks(self) -> Any:
        return self.desktop_handle.hooks_if_initialized

    def close(self) -> None:
        """Close managed storage connections and tear down active desktop hooks."""
        try:
            self.desktop_handle.close()
        finally:
            self.storage_service.close()


def build_default_desktop_rpc_registry(
    *,
    registry: RpcHandlerRegistry | None = None,
    dispatcher: RpcDispatcher | None = None,
    storage_service: AppStorageService | None = None,
    storage_base_dir: str | Path | None = None,
    secrets_service: Any | None = None,
    secrets_backend: Any | None = None,
    desktop_hooks: Any | None = None,
    desktop_platform_name: str | None = None,
    desktop_capability_checker: Iterable[str] | Callable[[str], bool] | None = None,
    notification_backend: Any | None = None,
    tray_backend: Any | None = None,
    shortcut_backend: Any | None = None,
    overlay_backend: Any | None = None,
    window: object | None = None,
    fs_service: ScopedFilesystemService | None = None,
    http_proxy: HostHttpProxy | None = None,
    http_transport: HttpTransport | None = None,
    fs_max_read_bytes: int = DEFAULT_FS_MAX_READ_BYTES,
    fs_max_write_bytes: int = DEFAULT_FS_MAX_WRITE_BYTES,
    fs_max_list_entries: int = DEFAULT_FS_MAX_LIST_ENTRIES,
    http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    http_max_response_bytes: int = DEFAULT_HTTP_MAX_RESPONSE_BYTES,
    http_max_redirects: int = DEFAULT_HTTP_MAX_REDIRECTS,
    audit_logger: AuditLogger | None = None,
    default_app_id: str | None = None,
    include_host_rpcs: bool = True,
    register_core_handlers: bool | None = None,
    attach: bool = True,
) -> DesktopRpcBundle:
    """Assemble storage, secrets, desktop hooks, and Tier 2 host RPCs onto one registry & dispatcher."""
    from .process_ipc import RpcDispatcher as _RpcDispatcher
    from .process_ipc import attach_rpc_registry, register_core_rpc_handlers

    if registry is not None:
        target_registry = registry
    elif audit_logger is not None:
        target_registry = _AuditingRpcHandlerRegistry(audit_logger)
    else:
        target_registry = RpcHandlerRegistry()

    wired_storage = register_storage_rpcs(
        target_registry,
        storage_service,
        base_dir=storage_base_dir,
        audit_logger=audit_logger,
        default_app_id=default_app_id,
    )
    wired_secrets = register_secrets_rpcs(
        target_registry,
        secrets_service,
        backend=secrets_backend,
        audit_logger=audit_logger,
        default_app_id=default_app_id,
    )
    desktop_handle = register_desktop_rpcs(
        target_registry,
        desktop_hooks,
        capability_checker=desktop_capability_checker,
        audit_logger=audit_logger,
        platform_name=desktop_platform_name,
        notification_backend=notification_backend,
        tray_backend=tray_backend,
        shortcut_backend=shortcut_backend,
        overlay_backend=overlay_backend,
        window=window,
    )

    wired_fs: ScopedFilesystemService | None = None
    wired_http: HostHttpProxy | None = None
    if include_host_rpcs:
        wired_fs, wired_http = register_host_rpcs(
            target_registry,
            fs_service=fs_service,
            http_proxy=http_proxy,
            audit_logger=audit_logger,
            transport=http_transport,
            fs_max_read_bytes=fs_max_read_bytes,
            fs_max_write_bytes=fs_max_write_bytes,
            fs_max_list_entries=fs_max_list_entries,
            http_timeout_s=http_timeout_s,
            http_max_response_bytes=http_max_response_bytes,
            http_max_redirects=http_max_redirects,
        )

    created_dispatcher = dispatcher is None
    target_dispatcher = dispatcher if dispatcher is not None else _RpcDispatcher()
    should_register_core = (
        created_dispatcher if register_core_handlers is None else bool(register_core_handlers)
    )
    if should_register_core:
        register_core_rpc_handlers(target_dispatcher)
    if attach:
        attach_rpc_registry(target_dispatcher, target_registry)

    return DesktopRpcBundle(
        registry=target_registry,
        dispatcher=target_dispatcher,
        storage_service=wired_storage,
        secrets_service=wired_secrets,
        desktop_handle=desktop_handle,
        fs_service=wired_fs,
        http_proxy=wired_http,
        drain_desktop_events=desktop_handle.drain_desktop_events,
    )


__all__ = [
    "AuditLogger",
    "CAPABILITY_DESKTOP_NOTIFICATIONS",
    "CAPABILITY_DESKTOP_OVERLAY",
    "CAPABILITY_DESKTOP_SHORTCUTS",
    "CAPABILITY_DESKTOP_TRAY",
    "CAPABILITY_SECRETS_APP",
    "CAPABILITY_STORAGE_APP",
    "DESKTOP_NOTIFICATION_RPC_METHODS",
    "DESKTOP_OVERLAY_RPC_METHODS",
    "DESKTOP_RPC_METHODS",
    "DESKTOP_SHORTCUT_RPC_METHODS",
    "DESKTOP_TRAY_RPC_METHODS",
    "DesktopEventProvider",
    "DesktopRpcBundle",
    "DesktopRpcHandle",
    "SECRETS_RPC_METHODS",
    "STORAGE_FILE_RPC_METHODS",
    "STORAGE_KV_RPC_METHODS",
    "STORAGE_RPC_METHODS",
    "build_default_desktop_rpc_registry",
    "register_desktop_rpcs",
    "register_secrets_rpcs",
    "register_storage_rpcs",
]
