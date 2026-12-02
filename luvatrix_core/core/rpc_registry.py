"""Pluggable IPC RPC handler registry for Luvatrix Process-Lane v3 and host services.

Provides method registration with duplicate-name rejection, static or dynamic
capability requirement metadata, fail-closed capability enforcement, lazy
handler resolution, and both direct and IPC-envelope dispatch helpers.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
import importlib
import threading
from typing import Any

RPC_ERROR_METHOD_NOT_FOUND = "METHOD_NOT_FOUND"
RPC_ERROR_CAPABILITY_DENIED = "CAPABILITY_DENIED"
RPC_ERROR_INVALID_PARAMS = "INVALID_PARAMS"
RPC_ERROR_INTERNAL = "INTERNAL_ERROR"

RpcHandler = Callable[["RpcRequest", Any], Any]
RpcCapabilityResolver = Callable[[dict[str, Any]], str | Sequence[str] | None]


class RpcRegistryError(Exception):
    """Base error for IPC RPC registry operations."""


class DuplicateRpcMethodError(RpcRegistryError, ValueError):
    """Raised when registering an RPC method name that already exists."""


class UnknownRpcMethodError(RpcRegistryError, KeyError):
    """Raised when looking up or dispatching an unregistered RPC method."""


class RpcCapabilityDeniedError(RpcRegistryError, PermissionError):
    """Raised when an RPC call lacks a required host capability."""

    def __init__(self, method: str, capability: str, message: str | None = None) -> None:
        self.method = method
        self.capability = capability
        super().__init__(
            message or f"RPC method {method!r} denied: capability {capability!r} is not granted"
        )


class RpcInvalidParamsError(RpcRegistryError, ValueError):
    """Raised when an RPC request carries malformed or missing parameters."""


def _validate_method_name(method: str) -> str:
    if not isinstance(method, str) or not method or method != method.strip() or any(ch.isspace() for ch in method):
        raise ValueError(f"RPC method name must be a non-empty string without whitespace: {method!r}")
    return method


def _validate_handler_target(handler: RpcHandler | str) -> None:
    if callable(handler):
        return
    if isinstance(handler, str):
        module_name, sep, attr_path = handler.partition(":")
        if sep != ":" or not module_name.strip() or not attr_path.strip() or ":" in attr_path:
            raise ValueError(
                f"lazy RPC handler reference must have 'module.path:callable' format: {handler!r}"
            )
        return
    raise TypeError(f"RPC handler must be callable or a 'module:attr' string, got {type(handler).__name__}")


def _resolve_handler(handler: RpcHandler | str) -> RpcHandler:
    if callable(handler):
        return handler
    module_name, _, attr_path = handler.partition(":")
    module = importlib.import_module(module_name)
    obj: Any = module
    for part in attr_path.split("."):
        obj = getattr(obj, part)
    if not callable(obj):
        raise TypeError(f"resolved RPC handler {handler!r} is not callable")
    return obj


@dataclass(frozen=True)
class RpcRequest:
    """Normalized request passed to registered RPC handlers."""

    method: str
    params: dict[str, Any] = field(default_factory=dict)
    req_id: str | int | None = None
    app_id: str | None = None
    protocol_version: str = "3"


@dataclass(frozen=True)
class RpcResponse:
    """Structured outcome returned by ``RpcHandlerRegistry.dispatch_envelope``."""

    req_id: str | int | None
    ok: bool
    result: Any = None
    error_code: str | None = None
    error_message: str | None = None
    capability: str | None = None

    def to_wire(self, *, wire_version: int = 3, msg_type: str = "host.rpc_response") -> dict[str, Any]:
        payload: dict[str, Any] = {
            "v": wire_version,
            "type": msg_type,
            "req_id": self.req_id,
            "ok": self.ok,
            "status": (
                "OK"
                if self.ok
                else ("DENIED" if self.error_code == RPC_ERROR_CAPABILITY_DENIED else "ERROR")
            ),
        }
        if self.ok:
            payload["result"] = self.result
        else:
            error_obj: dict[str, Any] = {
                "code": self.error_code or RPC_ERROR_INTERNAL,
                "message": self.error_message or "RPC handler failed",
            }
            if self.capability is not None:
                error_obj["capability"] = self.capability
            payload["error"] = error_obj
        return payload


@dataclass(frozen=True)
class RpcMethodSpec:
    """Registration metadata for one IPC RPC method."""

    method: str
    handler: RpcHandler | str
    capability: str | None = None
    capability_resolver: RpcCapabilityResolver | None = None
    description: str = ""

    def resolve_capabilities(self, params: dict[str, Any]) -> tuple[str, ...]:
        """Compute all required capability strings for a call with ``params``."""
        required: list[str] = []
        if self.capability is not None:
            required.append(self.capability)
        if self.capability_resolver is not None:
            try:
                resolved = self.capability_resolver(params)
            except RpcInvalidParamsError:
                raise
            except (KeyError, ValueError, TypeError) as exc:
                raise RpcInvalidParamsError(
                    f"invalid params while resolving capability for {self.method!r}: {exc}"
                ) from exc
            if isinstance(resolved, str):
                if resolved.strip():
                    required.append(resolved)
            elif resolved is not None:
                for item in resolved:
                    if not isinstance(item, str) or not item.strip():
                        raise ValueError(f"capability resolver returned invalid capability: {item!r}")
                    required.append(item)
        return tuple(dict.fromkeys(required))


class RpcHandlerRegistry:
    """Thread-safe registry for pluggable IPC RPC method handlers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._methods: dict[str, RpcMethodSpec] = {}

    def register(self, spec: RpcMethodSpec) -> RpcMethodSpec:
        method = _validate_method_name(spec.method)
        _validate_handler_target(spec.handler)
        if spec.capability is not None and (not isinstance(spec.capability, str) or not spec.capability.strip()):
            raise ValueError(f"RPC capability must be a non-empty string or None: {spec.capability!r}")
        if spec.capability_resolver is not None and not callable(spec.capability_resolver):
            raise TypeError("capability_resolver must be callable or None")

        normalized = RpcMethodSpec(
            method=method,
            handler=spec.handler,
            capability=spec.capability,
            capability_resolver=spec.capability_resolver,
            description=spec.description,
        )
        with self._lock:
            if normalized.method in self._methods:
                raise DuplicateRpcMethodError(f"RPC method already registered: {normalized.method!r}")
            self._methods[normalized.method] = normalized
        return normalized

    def register_method(
        self,
        method: str,
        handler: RpcHandler | str,
        *,
        capability: str | None = None,
        capability_resolver: RpcCapabilityResolver | None = None,
        description: str = "",
    ) -> RpcMethodSpec:
        return self.register(
            RpcMethodSpec(
                method=method,
                handler=handler,
                capability=capability,
                capability_resolver=capability_resolver,
                description=description,
            )
        )

    def unregister(self, method: str) -> RpcMethodSpec:
        with self._lock:
            spec = self._methods.pop(method, None)
            if spec is None:
                raise UnknownRpcMethodError(f"unknown RPC method: {method!r}")
            return spec

    def get(self, method: str) -> RpcMethodSpec | None:
        with self._lock:
            return self._methods.get(method)

    def has(self, method: str) -> bool:
        with self._lock:
            return method in self._methods

    def methods(self) -> tuple[RpcMethodSpec, ...]:
        with self._lock:
            return tuple(self._methods.values())

    def method_names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._methods.keys())

    def clear(self) -> None:
        with self._lock:
            self._methods.clear()

    def copy(self) -> RpcHandlerRegistry:
        clone = RpcHandlerRegistry()
        with self._lock:
            for spec in self._methods.values():
                clone._methods[spec.method] = spec
        return clone

    def merge_from(self, other: RpcHandlerRegistry) -> None:
        """Atomically register all methods from ``other``, rejecting duplicates."""
        incoming = other.methods()
        with self._lock:
            for spec in incoming:
                if spec.method in self._methods:
                    raise DuplicateRpcMethodError(f"RPC method already registered: {spec.method!r}")
            for spec in incoming:
                self._methods[spec.method] = spec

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
        """Validate capability requirements and execute the registered RPC handler."""
        if params is None:
            normalized_params: dict[str, Any] = {}
        elif isinstance(params, dict):
            normalized_params = dict(params)
        else:
            raise RpcInvalidParamsError("RPC params must be a JSON object")

        spec = self.get(method)
        if spec is None:
            raise UnknownRpcMethodError(f"unknown RPC method: {method!r}")

        required_caps = spec.resolve_capabilities(normalized_params)
        if required_caps:
            # Fail closed when a method declares a capability but no authorization
            # source (grant set or checker callback) was provided.
            if granted_capabilities is None and capability_checker is None:
                raise RpcCapabilityDeniedError(spec.method, required_caps[0])
            for cap in required_caps:
                if granted_capabilities is not None and cap not in granted_capabilities:
                    raise RpcCapabilityDeniedError(spec.method, cap)
                if capability_checker is not None and not capability_checker(cap):
                    raise RpcCapabilityDeniedError(spec.method, cap)

        handler = _resolve_handler(spec.handler)
        request = RpcRequest(
            method=spec.method,
            params=normalized_params,
            req_id=req_id,
            app_id=app_id,
            protocol_version=protocol_version,
        )
        return handler(request, context)

    def dispatch_envelope(
        self,
        message: dict[str, Any],
        *,
        context: Any = None,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: Callable[[str], bool] | None = None,
    ) -> RpcResponse:
        """Dispatch an IPC RPC message envelope and return a structured ``RpcResponse``."""
        if not isinstance(message, dict):
            return RpcResponse(
                req_id=None,
                ok=False,
                error_code=RPC_ERROR_INVALID_PARAMS,
                error_message="RPC message must be an object",
            )
        req_id = message.get("req_id")
        method = message.get("method")
        if not isinstance(method, str) or not method.strip():
            return RpcResponse(
                req_id=req_id,
                ok=False,
                error_code=RPC_ERROR_INVALID_PARAMS,
                error_message="RPC message 'method' must be a non-empty string",
            )
        params = message.get("params", {})
        if not isinstance(params, dict):
            return RpcResponse(
                req_id=req_id,
                ok=False,
                error_code=RPC_ERROR_INVALID_PARAMS,
                error_message="RPC message 'params' must be an object",
            )
        protocol_version = str(message.get("v", "3"))
        try:
            result = self.dispatch(
                method,
                params,
                context=context,
                req_id=req_id,
                app_id=app_id,
                protocol_version=protocol_version,
                granted_capabilities=granted_capabilities,
                capability_checker=capability_checker,
            )
        except UnknownRpcMethodError as exc:
            return RpcResponse(
                req_id=req_id,
                ok=False,
                error_code=RPC_ERROR_METHOD_NOT_FOUND,
                error_message=str(exc),
            )
        except RpcCapabilityDeniedError as exc:
            return RpcResponse(
                req_id=req_id,
                ok=False,
                error_code=RPC_ERROR_CAPABILITY_DENIED,
                error_message=str(exc),
                capability=exc.capability,
            )
        except RpcInvalidParamsError as exc:
            return RpcResponse(
                req_id=req_id,
                ok=False,
                error_code=RPC_ERROR_INVALID_PARAMS,
                error_message=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - isolate handler errors on wire boundary
            return RpcResponse(
                req_id=req_id,
                ok=False,
                error_code=RPC_ERROR_INTERNAL,
                error_message=str(exc),
            )
        return RpcResponse(req_id=req_id, ok=True, result=result)


_DEFAULT_RPC_REGISTRY = RpcHandlerRegistry()


def get_default_rpc_registry() -> RpcHandlerRegistry:
    """Return the process-wide default IPC RPC handler registry."""
    return _DEFAULT_RPC_REGISTRY


def register_rpc_method(
    method: str,
    handler: RpcHandler | str,
    *,
    capability: str | None = None,
    capability_resolver: RpcCapabilityResolver | None = None,
    description: str = "",
) -> RpcMethodSpec:
    """Register an RPC method on the default IPC RPC registry."""
    return _DEFAULT_RPC_REGISTRY.register_method(
        method,
        handler,
        capability=capability,
        capability_resolver=capability_resolver,
        description=description,
    )


def reset_default_rpc_registry() -> None:
    """Clear the default IPC RPC registry (intended for isolated tests)."""
    _DEFAULT_RPC_REGISTRY.clear()
