"""Audited Tier 3 host subprocess (`host.process.*`) and POSIX PTY (`host.pty.*`) RPCs.

Provides fail-closed, auditable, process-group-isolated host execution for
explicitly trusted apps granted Tier 3 capabilities (`host.process.exec` or
`host.pty`):

- Subprocess RPCs: ``host.process.exec``, ``host.process.spawn``,
  ``host.process.poll``, ``host.process.kill``, ``host.process.list``.
- POSIX PTY RPCs: ``host.pty.open``, ``host.pty.write``, ``host.pty.read``,
  ``host.pty.resize``, ``host.pty.close``.
- Strict security invariants: ``shell=False`` always, strict argv/cwd/env
  validation, ambient host secret scrubbing via ``build_sanitized_env()``,
  per-session isolated process groups (``start_new_session=True`` via
  ``ProcessGroupSupervisor``), immediate process-group revocation teardown
  (``revoke_app(app_id, capability=None)`` killing children and grandchildren
  via ``SIGTERM`` -> ``SIGKILL`` and closing PTY master fds cleanly), and
  redacted structured audit logging.

Stdlib-only; zero eager platform or torch imports.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
import errno
import math
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import threading
import time
from typing import Any, Literal

from .capability_policy import (
    CapabilityTier,
    InvalidCapabilityError,
    classify_capability,
    parse_capability,
)
from .rpc_registry import (
    RpcCapabilityDeniedError,
    RpcHandlerRegistry,
    RpcInvalidParamsError,
    RpcRequest,
)
from .sandbox import (
    PreparedSandboxLaunch,
    ProcessGroupSupervisor,
    SandboxPolicy,
    SandboxPolicyError,
    SupervisedProcess,
    TeardownResult,
    _safe_killpg,
    build_sanitized_env,
)

CAPABILITY_HOST_PROCESS_EXEC = "host.process.exec"
CAPABILITY_HOST_PTY = "host.pty"

HOST_PROCESS_RPC_METHODS: tuple[str, ...] = (
    "host.process.exec",
    "host.process.spawn",
    "host.process.poll",
    "host.process.kill",
    "host.process.list",
)
HOST_PTY_RPC_METHODS: tuple[str, ...] = (
    "host.pty.open",
    "host.pty.write",
    "host.pty.read",
    "host.pty.resize",
    "host.pty.close",
)
HOST_EXEC_RPC_METHODS: tuple[str, ...] = HOST_PROCESS_RPC_METHODS + HOST_PTY_RPC_METHODS

DEFAULT_EXEC_TIMEOUT_S = 30.0
MAX_EXEC_TIMEOUT_S = 300.0
DEFAULT_EXEC_MAX_OUTPUT_BYTES = 1 * 1024 * 1024
DEFAULT_EXEC_MAX_STDIN_BYTES = 1 * 1024 * 1024
DEFAULT_MAX_ARGV_LEN = 256

DEFAULT_PTY_ROWS = 24
DEFAULT_PTY_COLS = 80
MAX_PTY_ROWS = 1000
MAX_PTY_COLS = 1000
DEFAULT_PTY_READ_BYTES = 65536
MAX_PTY_READ_BYTES = 1 * 1024 * 1024
DEFAULT_PTY_WRITE_BYTES = 256 * 1024
DEFAULT_PTY_READ_TIMEOUT_S = 0.05
MAX_PTY_READ_TIMEOUT_S = 30.0

DEFAULT_REVOKE_TIMEOUT_S = 0.25
DEFAULT_KILL_TIMEOUT_S = 1.0
DEFAULT_MAX_SESSIONS_PER_APP = 32

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_DISALLOWED_CHILD_ENV_PREFIXES: tuple[str, ...] = ("LD_", "DYLD_", "LUVATRIX_")
_DISALLOWED_CHILD_ENV_EXACT: frozenset[str] = frozenset(
    {"PYTHONSTARTUP", "BASH_ENV", "ENV", "IFS", "CDPATH"}
)

AuditLogger = Callable[[dict[str, Any]], None]
CapabilityChecker = Callable[[str], bool]
CapabilityGate = Callable[[str, str], bool]


class HostExecError(RuntimeError):
    """Base error for Tier 3 host process execution and PTY services."""


class HostExecCapabilityDeniedError(RpcCapabilityDeniedError, HostExecError):
    """Raised when a Tier 3 exec or PTY call lacks required capability."""


class HostExecValidationError(RpcInvalidParamsError, HostExecError):
    """Raised when a host exec or PTY request carries invalid or unsafe parameters."""


class HostExecSessionNotFoundError(HostExecError, KeyError):
    """Raised when a session ID does not exist or belongs to another app."""


class HostExecLimitError(HostExecError):
    """Raised when an app exceeds its concurrent process/PTY session limit."""


class HostPtyUnsupportedError(HostExecError):
    """Raised when PTY RPCs are invoked on a platform without POSIX PTY support."""


@dataclass(frozen=True)
class HostExecContext:
    """Optional authorization context passed through ``RpcHandlerRegistry.dispatch``."""

    app_id: str | None = None
    granted_capabilities: frozenset[str] | None = None
    capability_checker: CapabilityChecker | None = None


def _validate_positive_int(value: Any, name: str, *, max_value: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise HostExecValidationError(f"{name} must be a positive integer")
    if max_value is not None and value > max_value:
        raise HostExecValidationError(f"{name} exceeds maximum ({max_value})")
    return value


def _validate_timeout(
    value: Any,
    name: str,
    *,
    default: float,
    max_value: float,
    allow_zero: bool = False,
) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HostExecValidationError(f"{name} must be a number")
    val = float(value)
    if not math.isfinite(val):
        raise HostExecValidationError(f"{name} must be finite")
    if allow_zero:
        if val < 0.0:
            raise HostExecValidationError(f"{name} must be >= 0")
    else:
        if val <= 0.0:
            raise HostExecValidationError(f"{name} must be > 0")
    if val > max_value:
        raise HostExecValidationError(f"{name} exceeds limit ({max_value}s)")
    return val


def validate_argv(argv: Any, *, max_argv_len: int = DEFAULT_MAX_ARGV_LEN) -> tuple[str, ...]:
    """Validate an argument vector for ``shell=False`` execution."""
    if isinstance(argv, (str, bytes, bytearray)) or not isinstance(argv, (list, tuple)):
        raise HostExecValidationError("params.argv must be a non-empty list of strings")
    if not argv:
        raise HostExecValidationError("params.argv must not be empty")
    if len(argv) > max_argv_len:
        raise HostExecValidationError(f"params.argv exceeds maximum length ({max_argv_len})")

    out: list[str] = []
    for idx, item in enumerate(argv):
        if not isinstance(item, str):
            raise HostExecValidationError(f"params.argv[{idx}] must be a string")
        if "\x00" in item:
            raise HostExecValidationError(f"params.argv[{idx}] must not contain NUL bytes")
        out.append(item)

    executable = out[0]
    if not executable or not executable.strip() or _CONTROL_CHARS_RE.search(executable):
        raise HostExecValidationError("params.argv[0] must be a non-empty executable without control characters")
    return tuple(out)


def validate_cwd(
    cwd: str | Path | None,
    *,
    default_cwd: Path | None = None,
    allowed_cwd_roots: Sequence[Path] | None = None,
) -> Path:
    """Validate and canonicalize an optional working directory."""
    if cwd is None:
        if default_cwd is not None:
            candidate_raw = str(default_cwd)
        elif allowed_cwd_roots:
            candidate_raw = str(allowed_cwd_roots[0])
        else:
            candidate_raw = str(Path.cwd())
    else:
        if isinstance(cwd, Path):
            candidate_raw = str(cwd)
        elif isinstance(cwd, str):
            candidate_raw = cwd
        else:
            raise HostExecValidationError("params.cwd must be a string")
        if not candidate_raw or not candidate_raw.strip():
            raise HostExecValidationError("params.cwd must be a non-empty directory path")
        if "\x00" in candidate_raw or _CONTROL_CHARS_RE.search(candidate_raw):
            raise HostExecValidationError("params.cwd must not contain NUL or control characters")

    try:
        expanded = Path(os.path.expanduser(candidate_raw))
        resolved = Path(os.path.realpath(expanded))
    except (OSError, ValueError) as exc:
        raise HostExecValidationError(f"invalid cwd {cwd!r}: {exc}") from exc

    if not resolved.exists():
        raise HostExecValidationError(f"cwd directory does not exist: {candidate_raw!r}")
    if not resolved.is_dir():
        raise HostExecValidationError(f"cwd path is not a directory: {candidate_raw!r}")

    if allowed_cwd_roots:
        if not any(resolved.is_relative_to(root) for root in allowed_cwd_roots):
            raise HostExecValidationError(f"cwd escapes allowed roots: {candidate_raw!r}")

    return resolved


def validate_child_env_overrides(env: Any) -> dict[str, str]:
    """Validate optional child environment variable overrides."""
    if env is None:
        return {}
    if not isinstance(env, Mapping):
        raise HostExecValidationError("params.env must be a mapping of string to string")

    out: dict[str, str] = {}
    for key, val in env.items():
        if not isinstance(key, str) or not isinstance(val, str):
            raise HostExecValidationError("params.env keys and values must be strings")
        if not _ENV_NAME_RE.match(key):
            raise HostExecValidationError(f"invalid environment variable name: {key!r}")
        if "\x00" in val:
            raise HostExecValidationError(f"environment variable value for {key!r} must not contain NUL bytes")
        upper = key.upper()
        if upper in _DISALLOWED_CHILD_ENV_EXACT or any(
            upper.startswith(prefix) for prefix in _DISALLOWED_CHILD_ENV_PREFIXES
        ):
            raise HostExecValidationError(f"disallowed child environment variable: {key!r}")
        out[key] = val
    return out


def _encode_bytes_output(raw: bytes, encoding: str) -> tuple[str, str]:
    if not isinstance(encoding, str) or not encoding.strip():
        raise HostExecValidationError("params.encoding must be a non-empty string")
    if encoding.lower() == "base64":
        return base64.b64encode(raw).decode("ascii"), "base64"
    try:
        return raw.decode(encoding, errors="replace"), encoding
    except LookupError as exc:
        raise HostExecValidationError(f"unknown encoding: {encoding!r}") from exc


def _decode_bytes_input(
    data: Any,
    encoding: str,
    *,
    field_name: str,
    max_bytes: int,
) -> bytes:
    if not isinstance(encoding, str) or not encoding.strip():
        raise HostExecValidationError(f"{field_name} encoding must be a non-empty string")
    if isinstance(data, (bytes, bytearray, memoryview)):
        raw = bytes(data)
    elif isinstance(data, str):
        if encoding.lower() == "base64":
            try:
                raw = base64.b64decode(data.encode("ascii"), validate=True)
            except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                raise HostExecValidationError(f"invalid base64 {field_name}: {exc}") from exc
        else:
            try:
                raw = data.encode(encoding)
            except (LookupError, UnicodeEncodeError) as exc:
                raise HostExecValidationError(f"failed to encode {field_name}: {exc}") from exc
    else:
        raise HostExecValidationError(f"{field_name} must be a string or bytes")
    if len(raw) > max_bytes:
        raise HostExecValidationError(f"{field_name} exceeds maximum size ({max_bytes} bytes)")
    return raw


def _extract_context_auth(
    context: Any,
) -> tuple[str | None, Collection[str] | None, CapabilityChecker | None]:
    if context is None:
        return None, None, None
    if isinstance(context, HostExecContext):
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


def _check_tier3_authorization(
    *,
    method: str,
    required_capability: str,
    app_id: str | None,
    granted_capabilities: Collection[str] | None,
    capability_checker: CapabilityChecker | None,
    capability_gate: CapabilityGate | None,
) -> None:
    parsed = parse_capability(required_capability)
    if parsed.tier != CapabilityTier.TIER_3:
        raise HostExecCapabilityDeniedError(method, parsed.canonical)

    if granted_capabilities is None and capability_checker is None and capability_gate is None:
        raise HostExecCapabilityDeniedError(method, parsed.canonical)

    if granted_capabilities is not None:
        canonical_grants: set[str] = set()
        for raw_cap in granted_capabilities:
            try:
                canonical_grants.add(parse_capability(raw_cap).canonical)
            except InvalidCapabilityError:
                continue
        if parsed.canonical not in canonical_grants:
            raise HostExecCapabilityDeniedError(method, parsed.canonical)

    if capability_checker is not None and not capability_checker(parsed.canonical):
        raise HostExecCapabilityDeniedError(method, parsed.canonical)

    if capability_gate is not None and not capability_gate(app_id or "", parsed.canonical):
        raise HostExecCapabilityDeniedError(method, parsed.canonical)


class _StreamCapture:
    """Thread-safe bounded stream reader draining a subprocess pipe without deadlocking."""

    def __init__(self, stream: Any, *, max_bytes: int) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._chunks: list[bytes] = []
        self._buffered_bytes = 0
        self._total_kept = 0
        self._truncated = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        if self._stream is None:
            return
        try:
            while True:
                chunk = self._stream.read(8192)
                if not chunk:
                    break
                with self._lock:
                    remaining = self._max_bytes - self._buffered_bytes
                    if remaining > 0:
                        if len(chunk) <= remaining:
                            self._chunks.append(chunk)
                            self._buffered_bytes += len(chunk)
                            self._total_kept += len(chunk)
                        else:
                            self._chunks.append(chunk[:remaining])
                            self._buffered_bytes += remaining
                            self._total_kept += remaining
                            self._truncated = True
                    else:
                        self._truncated = True
        except (OSError, ValueError):
            return

    def join(self, timeout_s: float = 1.0) -> None:
        self._thread.join(timeout=max(0.0, timeout_s))

    def read_all(self, *, drain: bool = False) -> tuple[bytes, bool]:
        with self._lock:
            data = b"".join(self._chunks)
            truncated = self._truncated
            if drain:
                self._chunks.clear()
                self._buffered_bytes = 0
            return data, truncated


class _TrackedSession:
    """Internal per-session tracking record for subprocesses and POSIX PTYs."""

    def __init__(
        self,
        *,
        session_id: str,
        app_id: str,
        kind: Literal["exec", "spawn", "pty"],
        capability: str,
        executable: str,
        argv_count: int,
        cwd: Path,
        supervised: SupervisedProcess,
        stdout_capture: _StreamCapture | None = None,
        stderr_capture: _StreamCapture | None = None,
        master_fd_box: list[int | None] | None = None,
        fd_lock: threading.Lock | None = None,
        close_master_fd_fn: Callable[[], bool] | None = None,
        rows: int | None = None,
        cols: int | None = None,
    ) -> None:
        self.session_id = session_id
        self.app_id = app_id
        self.kind = kind
        self.capability = capability
        self.executable = executable
        self.argv_count = argv_count
        self.cwd = cwd
        self.supervised = supervised
        self.stdout_capture = stdout_capture
        self.stderr_capture = stderr_capture
        self.master_fd_box = master_fd_box
        self.fd_lock = fd_lock or threading.Lock()
        self._close_master_fd_fn = close_master_fd_fn
        self.rows = rows
        self.cols = cols
        self.created_at_ns = time.time_ns()
        self.revoked = False
        self.closed = False
        self.lock = threading.RLock()

    @property
    def pid(self) -> int:
        return self.supervised.pid

    @property
    def pgid(self) -> int | None:
        return self.supervised.pgid

    def get_master_fd(self) -> int | None:
        if self.master_fd_box is None:
            return None
        with self.fd_lock:
            return self.master_fd_box[0]

    def close_master_fd(self) -> bool:
        if self._close_master_fd_fn is None:
            return False
        return self._close_master_fd_fn()

    def is_running(self) -> bool:
        return self.supervised.is_running()

    def is_active(self) -> bool:
        if self.closed:
            return False
        if self.supervised.is_group_alive():
            return True
        if self.kind == "pty" and self.get_master_fd() is not None:
            return True
        return False

    def terminate(self, *, timeout_s: float, mark_revoked: bool = False) -> tuple[TeardownResult, bool]:
        with self.lock:
            if mark_revoked:
                self.revoked = True
            self.closed = True
        teardown = self.supervised.stop(timeout_s=timeout_s)
        fd_closed = self.close_master_fd()
        if self.stdout_capture is not None:
            self.stdout_capture.join(timeout_s=0.3)
        if self.stderr_capture is not None:
            self.stderr_capture.join(timeout_s=0.3)
        # If cleanup inside supervised.stop() already closed the PTY fd, still report closed=True for PTYs.
        if self.kind == "pty":
            fd_closed = fd_closed or (self.get_master_fd() is None)
        return teardown, fd_closed

    def summary(self) -> dict[str, Any]:
        running = self.supervised.is_running()
        payload: dict[str, Any] = {
            "session_id": self.session_id,
            "app_id": self.app_id,
            "kind": self.kind,
            "capability": self.capability,
            "executable": self.executable,
            "argv_count": self.argv_count,
            "cwd": str(self.cwd),
            "pid": self.pid,
            "pgid": self.pgid,
            "running": running,
            "exit_code": self.supervised.poll(),
            "revoked": self.revoked,
            "created_at_ns": self.created_at_ns,
        }
        if self.kind == "pty":
            payload["rows"] = self.rows
            payload["cols"] = self.cols
            payload["fd_open"] = self.get_master_fd() is not None
        return payload


def _import_posix_pty_modules() -> tuple[Any, Any, Any, Any, Any]:
    if os.name != "posix":
        raise HostPtyUnsupportedError("POSIX PTY RPCs require a POSIX host OS")
    try:
        import fcntl
        import pty
        import select
        import struct
        import termios
    except ImportError as exc:
        raise HostPtyUnsupportedError(f"POSIX PTY modules unavailable: {exc}") from exc
    return pty, fcntl, termios, select, struct


class HostExecService:
    """Audited Tier 3 host subprocess and POSIX PTY service with immediate revocation teardown."""

    def __init__(
        self,
        *,
        supervisor: ProcessGroupSupervisor | None = None,
        audit_logger: AuditLogger | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
        capability_gate: CapabilityGate | None = None,
        default_cwd: Path | str | None = None,
        allowed_cwd_roots: Sequence[Path | str] | None = None,
        default_timeout_s: float = DEFAULT_EXEC_TIMEOUT_S,
        max_timeout_s: float = MAX_EXEC_TIMEOUT_S,
        max_output_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES,
        max_stdin_bytes: int = DEFAULT_EXEC_MAX_STDIN_BYTES,
        max_pty_write_bytes: int = DEFAULT_PTY_WRITE_BYTES,
        max_pty_read_bytes: int = MAX_PTY_READ_BYTES,
        revoke_timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
        kill_timeout_s: float = DEFAULT_KILL_TIMEOUT_S,
        max_sessions_per_app: int = DEFAULT_MAX_SESSIONS_PER_APP,
        host_env: Mapping[str, str] | None = None,
        allow_env: Collection[str] = (),
        temp_dir: Path | str | None = None,
    ) -> None:
        if classify_capability(CAPABILITY_HOST_PROCESS_EXEC) != CapabilityTier.TIER_3:
            raise HostExecError("host.process.exec must be classified as Tier 3")
        if classify_capability(CAPABILITY_HOST_PTY) != CapabilityTier.TIER_3:
            raise HostExecError("host.pty must be classified as Tier 3")

        self._default_timeout_s = _validate_timeout(
            default_timeout_s, "default_timeout_s", default=DEFAULT_EXEC_TIMEOUT_S, max_value=max_timeout_s
        )
        self._max_timeout_s = _validate_timeout(
            max_timeout_s, "max_timeout_s", default=MAX_EXEC_TIMEOUT_S, max_value=3600.0
        )
        self._max_output_bytes = _validate_positive_int(max_output_bytes, "max_output_bytes")
        self._max_stdin_bytes = _validate_positive_int(max_stdin_bytes, "max_stdin_bytes")
        self._max_pty_write_bytes = _validate_positive_int(max_pty_write_bytes, "max_pty_write_bytes")
        self._max_pty_read_bytes = _validate_positive_int(max_pty_read_bytes, "max_pty_read_bytes")
        self._revoke_timeout_s = _validate_timeout(
            revoke_timeout_s, "revoke_timeout_s", default=DEFAULT_REVOKE_TIMEOUT_S, max_value=30.0, allow_zero=True
        )
        self._kill_timeout_s = _validate_timeout(
            kill_timeout_s, "kill_timeout_s", default=DEFAULT_KILL_TIMEOUT_S, max_value=30.0, allow_zero=True
        )
        self._max_sessions_per_app = _validate_positive_int(max_sessions_per_app, "max_sessions_per_app")

        self._supervisor = ProcessGroupSupervisor() if supervisor is None else supervisor
        self._audit_logger = audit_logger
        self._granted_capabilities = (
            frozenset(granted_capabilities) if granted_capabilities is not None else None
        )
        self._capability_checker = capability_checker
        self._capability_gate = capability_gate
        self._default_cwd = Path(os.path.realpath(Path(default_cwd))) if default_cwd is not None else None
        self._allowed_cwd_roots: tuple[Path, ...] = (
            tuple(Path(os.path.realpath(Path(r))) for r in allowed_cwd_roots)
            if allowed_cwd_roots is not None
            else ()
        )
        self._host_env = dict(host_env) if host_env is not None else None
        self._allow_env = tuple(allow_env)
        self._temp_dir = Path(temp_dir).resolve() if temp_dir is not None else None

        self._lock = threading.RLock()
        self._sessions: dict[str, _TrackedSession] = {}

    @property
    def supervisor(self) -> ProcessGroupSupervisor:
        return self._supervisor

    @property
    def has_configured_auth(self) -> bool:
        return (
            self._granted_capabilities is not None
            or self._capability_checker is not None
            or self._capability_gate is not None
        )

    def _normalize_app_id(self, app_id: str | None) -> str:
        cleaned = app_id.strip() if isinstance(app_id, str) else ""
        return cleaned or "default"

    def _emit_audit(
        self,
        *,
        action: str,
        app_id: str | None,
        capability: str,
        status: Literal["OK", "DENIED", "ERROR"],
        reason: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        eff_app = self._normalize_app_id(app_id)
        entry: dict[str, Any] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": eff_app,
            "app_id": eff_app,
            "capability": capability,
            "status": status,
            "sensor_type": "",
        }
        if reason is not None:
            entry["reason"] = reason
        if extra:
            entry.update(extra)
        self._audit_logger(entry)

    def _authorize(
        self,
        *,
        method: str,
        required_capability: str,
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
            _check_tier3_authorization(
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
                _check_tier3_authorization(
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
                _check_tier3_authorization(
                    method=method,
                    required_capability=required_capability,
                    app_id=app_id,
                    granted_capabilities=None,
                    capability_checker=self._capability_checker,
                    capability_gate=None,
                )
        except HostExecCapabilityDeniedError as exc:
            self._emit_audit(
                action=method,
                app_id=app_id,
                capability=required_capability,
                status="DENIED",
                reason=str(exc),
            )
            raise

    def _build_policy_and_env(
        self,
        *,
        app_id: str,
        cwd: Path,
        capability: str,
        env_overrides: Mapping[str, str],
        default_term: str | None = None,
    ) -> tuple[SandboxPolicy, dict[str, str]]:
        try:
            policy = SandboxPolicy(
                app_id=app_id,
                app_dir=cwd,
                profile="standard",
                fail_closed=False,
                temp_dir=self._temp_dir,
                allow_subprocess_exec=True,
                allow_env=self._allow_env,
                granted_capabilities=(capability,),
                terminate_timeout_s=self._revoke_timeout_s,
            )
            extra_env = dict(env_overrides)
            if default_term is not None:
                extra_env.setdefault("TERM", default_term)
            sanitized = build_sanitized_env(
                policy,
                host_env=self._host_env,
                extra_env=extra_env,
            )
        except SandboxPolicyError as exc:
            raise HostExecValidationError(str(exc)) from exc
        return policy, sanitized

    def _enforce_session_limit(self, app_id: str) -> None:
        with self._lock:
            active_count = sum(
                1 for sess in self._sessions.values() if sess.app_id == app_id and sess.is_active()
            )
            if active_count >= self._max_sessions_per_app:
                raise HostExecLimitError(
                    f"app {app_id!r} reached maximum active sessions ({self._max_sessions_per_app})"
                )

    def _get_owned_session(
        self,
        session_id: Any,
        *,
        app_id: str,
        expected_kinds: tuple[str, ...],
    ) -> _TrackedSession:
        if not isinstance(session_id, str) or not session_id.strip():
            raise HostExecValidationError("params.session_id must be a non-empty string")
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None or session.app_id != app_id or session.kind not in expected_kinds:
            raise HostExecSessionNotFoundError(f"session not found: {session_id!r}")
        return session

    def get_pty_master_fd(self, session_id: str) -> int | None:
        """Diagnostic helper returning the open PTY master fd for ``session_id``, or ``None``."""
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None or session.kind != "pty":
            return None
        return session.get_master_fd()

    # ------------------------------------------------------------------
    # Tier 3 Subprocess RPCs (`host.process.*`)
    # ------------------------------------------------------------------

    def exec(
        self,
        argv: Sequence[str],
        *,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | bytes | bytearray | memoryview | None = None,
        stdin_encoding: str = "utf-8",
        encoding: str = "utf-8",
        timeout_s: float | None = None,
        max_output_bytes: int | None = None,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Execute a one-shot subprocess in an isolated process group (`host.process.exec`)."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.process.exec",
            required_capability=CAPABILITY_HOST_PROCESS_EXEC,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )

        validated_argv = validate_argv(argv)
        resolved_cwd = validate_cwd(
            cwd,
            default_cwd=self._default_cwd,
            allowed_cwd_roots=self._allowed_cwd_roots,
        )
        env_overrides = validate_child_env_overrides(env)
        eff_timeout = _validate_timeout(
            timeout_s,
            "params.timeout_s",
            default=self._default_timeout_s,
            max_value=self._max_timeout_s,
        )
        eff_max_out = (
            min(
                _validate_positive_int(max_output_bytes, "params.max_output_bytes"),
                self._max_output_bytes,
            )
            if max_output_bytes is not None
            else self._max_output_bytes
        )
        stdin_bytes: bytes | None = None
        if stdin is not None:
            stdin_bytes = _decode_bytes_input(
                stdin,
                stdin_encoding,
                field_name="params.stdin",
                max_bytes=self._max_stdin_bytes,
            )
        # Validate encoding early before spawning.
        _encode_bytes_output(b"", encoding)
        self._enforce_session_limit(eff_app_id)

        policy, child_env = self._build_policy_and_env(
            app_id=eff_app_id,
            cwd=resolved_cwd,
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            env_overrides=env_overrides,
        )
        session_id = f"exec_{secrets.token_hex(8)}"
        prepared = PreparedSandboxLaunch(
            backend_name="host-exec-pgid",
            command=validated_argv,
            env=child_env,
            cwd=resolved_cwd,
            sandboxed=False,
            popen_kwargs={"close_fds": True},
        )
        started_ns = time.monotonic_ns()
        try:
            supervised = self._supervisor.spawn(
                prepared,
                policy=policy,
                stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=False,
                bufsize=0,
            )
        except Exception as exc:
            self._emit_audit(
                action="host.process.exec",
                app_id=eff_app_id,
                capability=CAPABILITY_HOST_PROCESS_EXEC,
                status="ERROR",
                reason=str(exc),
                extra={
                    "session_id": session_id,
                    "executable": validated_argv[0],
                    "argv_count": len(validated_argv),
                    "cwd": str(resolved_cwd),
                },
            )
            raise

        stdout_cap = _StreamCapture(supervised.proc.stdout, max_bytes=eff_max_out)
        stderr_cap = _StreamCapture(supervised.proc.stderr, max_bytes=eff_max_out)
        session = _TrackedSession(
            session_id=session_id,
            app_id=eff_app_id,
            kind="exec",
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            executable=validated_argv[0],
            argv_count=len(validated_argv),
            cwd=resolved_cwd,
            supervised=supervised,
            stdout_capture=stdout_cap,
            stderr_capture=stderr_cap,
        )
        with self._lock:
            self._sessions[session_id] = session

        stdin_thread: threading.Thread | None = None
        if stdin_bytes is not None and supervised.proc.stdin is not None:
            def _write_stdin(pipe: Any, payload: bytes) -> None:
                try:
                    pipe.write(payload)
                    pipe.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass
                finally:
                    try:
                        pipe.close()
                    except (OSError, ValueError):
                        pass

            stdin_thread = threading.Thread(
                target=_write_stdin,
                args=(supervised.proc.stdin, stdin_bytes),
                daemon=True,
            )
            stdin_thread.start()

        timed_out = False
        try:
            try:
                supervised.wait(timeout=eff_timeout)
            except subprocess.TimeoutExpired:
                if not session.revoked:
                    timed_out = True
                supervised.stop(timeout_s=self._revoke_timeout_s)

            if session.revoked or timed_out or supervised.is_group_alive():
                supervised.stop(timeout_s=self._revoke_timeout_s)

            if stdin_thread is not None:
                stdin_thread.join(timeout=0.5)
            stdout_cap.join(timeout_s=1.0)
            stderr_cap.join(timeout_s=1.0)
        finally:
            with self._lock:
                self._sessions.pop(session_id, None)
            supervised.stop(timeout_s=self._revoke_timeout_s)

        raw_out, out_trunc = stdout_cap.read_all(drain=True)
        raw_err, err_trunc = stderr_cap.read_all(drain=True)
        stdout_str, out_enc = _encode_bytes_output(raw_out, encoding)
        stderr_str, _ = _encode_bytes_output(raw_err, encoding)
        exit_code = supervised.poll()
        duration_ms = round((time.monotonic_ns() - started_ns) / 1_000_000.0, 3)
        truncated = out_trunc or err_trunc

        self._emit_audit(
            action="host.process.exec",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            status="OK",
            extra={
                "session_id": session_id,
                "executable": validated_argv[0],
                "argv_count": len(validated_argv),
                "cwd": str(resolved_cwd),
                "pid": session.pid,
                "pgid": session.pgid,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "truncated": truncated,
                "revoked": session.revoked,
                "duration_ms": duration_ms,
            },
        )
        return {
            "session_id": session_id,
            "pid": session.pid,
            "pgid": session.pgid,
            "exit_code": exit_code,
            "stdout": stdout_str,
            "stderr": stderr_str,
            "encoding": out_enc,
            "timed_out": timed_out,
            "truncated": truncated,
            "stdout_truncated": out_trunc,
            "stderr_truncated": err_trunc,
            "revoked": session.revoked,
            "duration_ms": duration_ms,
        }

    def spawn(
        self,
        argv: Sequence[str],
        *,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        max_output_bytes: int | None = None,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Spawn a tracked background subprocess in its own process group (`host.process.spawn`)."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.process.spawn",
            required_capability=CAPABILITY_HOST_PROCESS_EXEC,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )

        validated_argv = validate_argv(argv)
        resolved_cwd = validate_cwd(
            cwd,
            default_cwd=self._default_cwd,
            allowed_cwd_roots=self._allowed_cwd_roots,
        )
        env_overrides = validate_child_env_overrides(env)
        eff_max_out = (
            min(
                _validate_positive_int(max_output_bytes, "params.max_output_bytes"),
                self._max_output_bytes,
            )
            if max_output_bytes is not None
            else self._max_output_bytes
        )
        self._enforce_session_limit(eff_app_id)

        policy, child_env = self._build_policy_and_env(
            app_id=eff_app_id,
            cwd=resolved_cwd,
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            env_overrides=env_overrides,
        )
        session_id = f"proc_{secrets.token_hex(8)}"
        prepared = PreparedSandboxLaunch(
            backend_name="host-exec-pgid",
            command=validated_argv,
            env=child_env,
            cwd=resolved_cwd,
            sandboxed=False,
            popen_kwargs={"close_fds": True},
        )
        try:
            supervised = self._supervisor.spawn(
                prepared,
                policy=policy,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=False,
                bufsize=0,
            )
        except Exception as exc:
            self._emit_audit(
                action="host.process.spawn",
                app_id=eff_app_id,
                capability=CAPABILITY_HOST_PROCESS_EXEC,
                status="ERROR",
                reason=str(exc),
                extra={
                    "session_id": session_id,
                    "executable": validated_argv[0],
                    "argv_count": len(validated_argv),
                    "cwd": str(resolved_cwd),
                },
            )
            raise

        stdout_cap = _StreamCapture(supervised.proc.stdout, max_bytes=eff_max_out)
        stderr_cap = _StreamCapture(supervised.proc.stderr, max_bytes=eff_max_out)
        session = _TrackedSession(
            session_id=session_id,
            app_id=eff_app_id,
            kind="spawn",
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            executable=validated_argv[0],
            argv_count=len(validated_argv),
            cwd=resolved_cwd,
            supervised=supervised,
            stdout_capture=stdout_cap,
            stderr_capture=stderr_cap,
        )
        with self._lock:
            self._sessions[session_id] = session

        self._emit_audit(
            action="host.process.spawn",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            status="OK",
            extra={
                "session_id": session_id,
                "executable": validated_argv[0],
                "argv_count": len(validated_argv),
                "cwd": str(resolved_cwd),
                "pid": session.pid,
                "pgid": session.pgid,
            },
        )
        return {
            "session_id": session_id,
            "pid": session.pid,
            "pgid": session.pgid,
            "executable": validated_argv[0],
            "argv_count": len(validated_argv),
            "cwd": str(resolved_cwd),
            "running": supervised.is_running(),
        }

    def poll(
        self,
        session_id: str,
        *,
        drain_output: bool = True,
        encoding: str = "utf-8",
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Inspect status and optionally drain buffered output for a spawned process."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.process.poll",
            required_capability=CAPABILITY_HOST_PROCESS_EXEC,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        if not isinstance(drain_output, bool):
            raise HostExecValidationError("params.drain_output must be a boolean")
        _encode_bytes_output(b"", encoding)

        session = self._get_owned_session(
            session_id,
            app_id=eff_app_id,
            expected_kinds=("spawn", "exec"),
        )
        exit_code = session.supervised.poll()
        running = exit_code is None
        raw_out, out_trunc = (
            session.stdout_capture.read_all(drain=drain_output)
            if session.stdout_capture is not None
            else (b"", False)
        )
        raw_err, err_trunc = (
            session.stderr_capture.read_all(drain=drain_output)
            if session.stderr_capture is not None
            else (b"", False)
        )
        stdout_str, out_enc = _encode_bytes_output(raw_out, encoding)
        stderr_str, _ = _encode_bytes_output(raw_err, encoding)

        self._emit_audit(
            action="host.process.poll",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            status="OK",
            extra={
                "session_id": session.session_id,
                "pid": session.pid,
                "pgid": session.pgid,
                "running": running,
                "exit_code": exit_code,
                "revoked": session.revoked,
            },
        )
        return {
            "session_id": session.session_id,
            "pid": session.pid,
            "pgid": session.pgid,
            "running": running,
            "exit_code": exit_code,
            "revoked": session.revoked,
            "stdout": stdout_str,
            "stderr": stderr_str,
            "encoding": out_enc,
            "stdout_truncated": out_trunc,
            "stderr_truncated": err_trunc,
        }

    def kill(
        self,
        session_id: str,
        *,
        timeout_s: float | None = None,
        force: bool = False,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Terminate a tracked process group (`host.process.kill`)."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.process.kill",
            required_capability=CAPABILITY_HOST_PROCESS_EXEC,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        if not isinstance(force, bool):
            raise HostExecValidationError("params.force must be a boolean")
        eff_timeout = (
            0.0
            if force
            else _validate_timeout(
                timeout_s,
                "params.timeout_s",
                default=self._kill_timeout_s,
                max_value=30.0,
                allow_zero=True,
            )
        )
        session = self._get_owned_session(
            session_id,
            app_id=eff_app_id,
            expected_kinds=("spawn", "exec"),
        )
        with self._lock:
            self._sessions.pop(session.session_id, None)

        teardown, _ = session.terminate(timeout_s=eff_timeout, mark_revoked=False)
        self._emit_audit(
            action="host.process.kill",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            status="OK",
            extra={
                "session_id": session.session_id,
                "pid": teardown.pid,
                "pgid": teardown.pgid,
                "exit_code": teardown.returncode,
                "sent_sigterm": teardown.sent_sigterm,
                "sent_sigkill": teardown.sent_sigkill,
                "already_exited": teardown.already_exited,
                "group_cleared": teardown.group_cleared,
            },
        )
        return {
            "session_id": session.session_id,
            "pid": teardown.pid,
            "pgid": teardown.pgid,
            "exit_code": teardown.returncode,
            "sent_sigterm": teardown.sent_sigterm,
            "sent_sigkill": teardown.sent_sigkill,
            "already_exited": teardown.already_exited,
            "group_cleared": teardown.group_cleared,
        }

    def list_processes(
        self,
        *,
        include_exited: bool = False,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """List tracked subprocess sessions belonging to ``app_id`` (`host.process.list`)."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.process.list",
            required_capability=CAPABILITY_HOST_PROCESS_EXEC,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        if not isinstance(include_exited, bool):
            raise HostExecValidationError("params.include_exited must be a boolean")

        with self._lock:
            owned = [
                sess
                for sess in self._sessions.values()
                if sess.app_id == eff_app_id and sess.kind in ("spawn", "exec")
            ]

        summaries: list[dict[str, Any]] = []
        for sess in sorted(owned, key=lambda s: s.created_at_ns):
            if include_exited or sess.is_running():
                summaries.append(sess.summary())

        self._emit_audit(
            action="host.process.list",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PROCESS_EXEC,
            status="OK",
            extra={"session_count": len(summaries)},
        )
        return {"sessions": summaries}

    # ------------------------------------------------------------------
    # Tier 3 POSIX PTY RPCs (`host.pty.*`)
    # ------------------------------------------------------------------

    def pty_open(
        self,
        argv: Sequence[str],
        *,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        rows: int = DEFAULT_PTY_ROWS,
        cols: int = DEFAULT_PTY_COLS,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Open a POSIX PTY session in an isolated process group (`host.pty.open`)."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.pty.open",
            required_capability=CAPABILITY_HOST_PTY,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )

        validated_argv = validate_argv(argv)
        resolved_cwd = validate_cwd(
            cwd,
            default_cwd=self._default_cwd,
            allowed_cwd_roots=self._allowed_cwd_roots,
        )
        env_overrides = validate_child_env_overrides(env)
        valid_rows = _validate_positive_int(rows, "params.rows", max_value=MAX_PTY_ROWS)
        valid_cols = _validate_positive_int(cols, "params.cols", max_value=MAX_PTY_COLS)
        self._enforce_session_limit(eff_app_id)

        pty_mod, fcntl_mod, termios_mod, _, struct_mod = _import_posix_pty_modules()
        policy, child_env = self._build_policy_and_env(
            app_id=eff_app_id,
            cwd=resolved_cwd,
            capability=CAPABILITY_HOST_PTY,
            env_overrides=env_overrides,
            default_term="xterm-256color",
        )
        session_id = f"pty_{secrets.token_hex(8)}"

        master_fd, slave_fd = pty_mod.openpty()
        fd_lock = threading.Lock()
        master_fd_box: list[int | None] = [master_fd]
        slave_open = True

        def _close_master_fd() -> bool:
            with fd_lock:
                fd_to_close = master_fd_box[0]
                if fd_to_close is None:
                    return False
                master_fd_box[0] = None
            try:
                os.close(fd_to_close)
            except OSError:
                return True
            return True

        try:
            os.set_inheritable(master_fd, False)
            os.set_blocking(master_fd, False)
            winsize = struct_mod.pack("HHHH", valid_rows, valid_cols, 0, 0)
            fcntl_mod.ioctl(master_fd, termios_mod.TIOCSWINSZ, winsize)

            prepared = PreparedSandboxLaunch(
                backend_name="host-pty-pgid",
                command=validated_argv,
                env=child_env,
                cwd=resolved_cwd,
                sandboxed=False,
                popen_kwargs={"close_fds": True},
                cleanup=_close_master_fd,
            )
            supervised = self._supervisor.spawn(
                prepared,
                policy=policy,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                text=False,
                bufsize=0,
            )
        except Exception as exc:
            _close_master_fd()
            self._emit_audit(
                action="host.pty.open",
                app_id=eff_app_id,
                capability=CAPABILITY_HOST_PTY,
                status="ERROR",
                reason=str(exc),
                extra={
                    "session_id": session_id,
                    "executable": validated_argv[0],
                    "argv_count": len(validated_argv),
                    "cwd": str(resolved_cwd),
                },
            )
            raise
        finally:
            if slave_open:
                slave_open = False
                try:
                    os.close(slave_fd)
                except OSError:
                    slave_fd = -1

        session = _TrackedSession(
            session_id=session_id,
            app_id=eff_app_id,
            kind="pty",
            capability=CAPABILITY_HOST_PTY,
            executable=validated_argv[0],
            argv_count=len(validated_argv),
            cwd=resolved_cwd,
            supervised=supervised,
            master_fd_box=master_fd_box,
            fd_lock=fd_lock,
            close_master_fd_fn=_close_master_fd,
            rows=valid_rows,
            cols=valid_cols,
        )
        with self._lock:
            self._sessions[session_id] = session

        self._emit_audit(
            action="host.pty.open",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PTY,
            status="OK",
            extra={
                "session_id": session_id,
                "executable": validated_argv[0],
                "argv_count": len(validated_argv),
                "cwd": str(resolved_cwd),
                "pid": session.pid,
                "pgid": session.pgid,
                "rows": valid_rows,
                "cols": valid_cols,
            },
        )
        return {
            "session_id": session_id,
            "pid": session.pid,
            "pgid": session.pgid,
            "executable": validated_argv[0],
            "argv_count": len(validated_argv),
            "cwd": str(resolved_cwd),
            "rows": valid_rows,
            "cols": valid_cols,
            "running": supervised.is_running(),
        }

    def pty_write(
        self,
        session_id: str,
        data: str | bytes | bytearray | memoryview,
        *,
        encoding: str = "utf-8",
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Write input bytes to a tracked PTY master fd without logging payload content."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.pty.write",
            required_capability=CAPABILITY_HOST_PTY,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        _, _, _, select_mod, _ = _import_posix_pty_modules()
        raw = _decode_bytes_input(
            data,
            encoding,
            field_name="params.data",
            max_bytes=self._max_pty_write_bytes,
        )
        session = self._get_owned_session(session_id, app_id=eff_app_id, expected_kinds=("pty",))

        total_written = 0
        view = memoryview(raw)
        deadline = time.monotonic() + 2.0
        while total_written < len(view):
            fd = session.get_master_fd()
            if fd is None:
                raise HostExecError(f"PTY session is closed: {session.session_id!r}")
            remaining_s = max(0.0, deadline - time.monotonic())
            if remaining_s <= 0.0:
                raise HostExecError(f"timed out writing to PTY session: {session.session_id!r}")
            try:
                _, writable, _ = select_mod.select([], [fd], [], min(0.05, remaining_s))
            except (OSError, ValueError) as exc:
                raise HostExecError(f"PTY write failed for {session.session_id!r}: {exc}") from exc
            if not writable:
                continue
            with session.fd_lock:
                cur_fd = session.master_fd_box[0] if session.master_fd_box is not None else None
                if cur_fd is None or cur_fd != fd:
                    raise HostExecError(f"PTY session is closed: {session.session_id!r}")
                try:
                    n = os.write(cur_fd, view[total_written:])
                except BlockingIOError:
                    continue
                except OSError as exc:
                    raise HostExecError(f"PTY write failed for {session.session_id!r}: {exc}") from exc
                if n <= 0:
                    raise HostExecError(f"PTY write returned 0 bytes for {session.session_id!r}")
                total_written += n

        self._emit_audit(
            action="host.pty.write",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PTY,
            status="OK",
            extra={
                "session_id": session.session_id,
                "bytes_written": total_written,
            },
        )
        return {
            "session_id": session.session_id,
            "bytes_written": total_written,
        }

    def pty_read(
        self,
        session_id: str,
        *,
        max_bytes: int | None = None,
        timeout_s: float | None = None,
        encoding: str = "utf-8",
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Read available output from a tracked PTY master fd with bounded timeout."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.pty.read",
            required_capability=CAPABILITY_HOST_PTY,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        _, _, _, select_mod, _ = _import_posix_pty_modules()
        eff_max = (
            min(
                _validate_positive_int(max_bytes, "params.max_bytes"),
                self._max_pty_read_bytes,
            )
            if max_bytes is not None
            else DEFAULT_PTY_READ_BYTES
        )
        eff_timeout = _validate_timeout(
            timeout_s,
            "params.timeout_s",
            default=DEFAULT_PTY_READ_TIMEOUT_S,
            max_value=MAX_PTY_READ_TIMEOUT_S,
            allow_zero=True,
        )
        _encode_bytes_output(b"", encoding)
        session = self._get_owned_session(session_id, app_id=eff_app_id, expected_kinds=("pty",))

        chunks: list[bytes] = []
        total_read = 0
        eof = False
        deadline = time.monotonic() + eff_timeout

        while total_read < eff_max:
            fd = session.get_master_fd()
            if fd is None:
                eof = True
                break
            wait_s = max(0.0, deadline - time.monotonic()) if not chunks else 0.0
            try:
                readable, _, _ = select_mod.select([fd], [], [], min(0.05, wait_s))
            except (OSError, ValueError):
                eof = True
                break

            if not readable:
                if chunks or time.monotonic() >= deadline:
                    break
                continue

            with session.fd_lock:
                cur_fd = session.master_fd_box[0] if session.master_fd_box is not None else None
                if cur_fd is None or cur_fd != fd:
                    eof = True
                    break
                try:
                    chunk = os.read(cur_fd, eff_max - total_read)
                except BlockingIOError:
                    if chunks or time.monotonic() >= deadline:
                        break
                    continue
                except OSError as exc:
                    if exc.errno in (errno.EIO, errno.EBADF):
                        eof = True
                        break
                    raise HostExecError(f"PTY read failed for {session.session_id!r}: {exc}") from exc

            if not chunk:
                eof = True
                break
            chunks.append(chunk)
            total_read += len(chunk)

        raw = b"".join(chunks)
        data_str, out_enc = _encode_bytes_output(raw, encoding)
        exit_code = session.supervised.poll()
        running = exit_code is None

        self._emit_audit(
            action="host.pty.read",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PTY,
            status="OK",
            extra={
                "session_id": session.session_id,
                "bytes_read": len(raw),
                "eof": eof,
            },
        )
        return {
            "session_id": session.session_id,
            "data": data_str,
            "encoding": out_enc,
            "bytes_read": len(raw),
            "eof": eof,
            "running": running,
            "exit_code": exit_code,
        }

    def pty_resize(
        self,
        session_id: str,
        rows: int,
        cols: int,
        *,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Resize a tracked PTY window and notify its child process group (`host.pty.resize`)."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.pty.resize",
            required_capability=CAPABILITY_HOST_PTY,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        _, fcntl_mod, termios_mod, _, struct_mod = _import_posix_pty_modules()
        valid_rows = _validate_positive_int(rows, "params.rows", max_value=MAX_PTY_ROWS)
        valid_cols = _validate_positive_int(cols, "params.cols", max_value=MAX_PTY_COLS)
        session = self._get_owned_session(session_id, app_id=eff_app_id, expected_kinds=("pty",))

        with session.fd_lock:
            fd = session.master_fd_box[0] if session.master_fd_box is not None else None
            if fd is None:
                raise HostExecError(f"PTY session is closed: {session.session_id!r}")
            winsize = struct_mod.pack("HHHH", valid_rows, valid_cols, 0, 0)
            try:
                fcntl_mod.ioctl(fd, termios_mod.TIOCSWINSZ, winsize)
            except OSError as exc:
                raise HostExecError(f"PTY resize failed for {session.session_id!r}: {exc}") from exc
            session.rows = valid_rows
            session.cols = valid_cols

        if session.pgid is not None and hasattr(signal, "SIGWINCH"):
            _safe_killpg(session.pgid, signal.SIGWINCH)

        self._emit_audit(
            action="host.pty.resize",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PTY,
            status="OK",
            extra={
                "session_id": session.session_id,
                "rows": valid_rows,
                "cols": valid_cols,
            },
        )
        return {
            "session_id": session.session_id,
            "rows": valid_rows,
            "cols": valid_cols,
        }

    def pty_close(
        self,
        session_id: str,
        *,
        timeout_s: float | None = None,
        app_id: str | None = None,
        granted_capabilities: Collection[str] | None = None,
        capability_checker: CapabilityChecker | None = None,
    ) -> dict[str, Any]:
        """Terminate a tracked PTY process group and close its master fd (`host.pty.close`)."""
        eff_app_id = self._normalize_app_id(app_id)
        self._authorize(
            method="host.pty.close",
            required_capability=CAPABILITY_HOST_PTY,
            app_id=eff_app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        eff_timeout = _validate_timeout(
            timeout_s,
            "params.timeout_s",
            default=self._kill_timeout_s,
            max_value=30.0,
            allow_zero=True,
        )
        session = self._get_owned_session(session_id, app_id=eff_app_id, expected_kinds=("pty",))
        with self._lock:
            self._sessions.pop(session.session_id, None)

        teardown, fd_closed = session.terminate(timeout_s=eff_timeout, mark_revoked=False)
        self._emit_audit(
            action="host.pty.close",
            app_id=eff_app_id,
            capability=CAPABILITY_HOST_PTY,
            status="OK",
            extra={
                "session_id": session.session_id,
                "pid": teardown.pid,
                "pgid": teardown.pgid,
                "exit_code": teardown.returncode,
                "sent_sigterm": teardown.sent_sigterm,
                "sent_sigkill": teardown.sent_sigkill,
                "already_exited": teardown.already_exited,
                "group_cleared": teardown.group_cleared,
                "fd_closed": fd_closed,
            },
        )
        return {
            "session_id": session.session_id,
            "pid": teardown.pid,
            "pgid": teardown.pgid,
            "exit_code": teardown.returncode,
            "sent_sigterm": teardown.sent_sigterm,
            "sent_sigkill": teardown.sent_sigkill,
            "already_exited": teardown.already_exited,
            "group_cleared": teardown.group_cleared,
            "fd_closed": fd_closed,
        }

    # ------------------------------------------------------------------
    # Immediate Revocation & Lifecycle Teardown
    # ------------------------------------------------------------------

    def revoke_app(
        self,
        app_id: str,
        capability: str | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Immediately terminate every tracked process group and PTY for ``app_id``.

        - ``capability=None`` revokes BOTH ``host.process.exec`` and ``host.pty``
          sessions (e.g. when an app stops or all permissions are reset).
        - ``capability="host.process.exec"`` revokes only subprocess exec/spawn sessions.
        - ``capability="host.pty"`` revokes only PTY sessions and closes their master fds.
        - Any unrelated capability is a safe no-op returning ``killed_count=0``.
        """
        eff_app_id = self._normalize_app_id(app_id)
        eff_timeout = _validate_timeout(
            timeout_s,
            "timeout_s",
            default=self._revoke_timeout_s,
            max_value=30.0,
            allow_zero=True,
        )

        target_cap: str | None = None
        if capability is not None:
            parsed = parse_capability(capability)
            target_cap = parsed.canonical
            if target_cap not in (CAPABILITY_HOST_PROCESS_EXEC, CAPABILITY_HOST_PTY):
                return {
                    "app_id": eff_app_id,
                    "capability": target_cap,
                    "killed_count": 0,
                    "session_ids": [],
                    "sessions": [],
                }

        with self._lock:
            to_revoke: list[_TrackedSession] = []
            for sess_id, sess in list(self._sessions.items()):
                if sess.app_id != eff_app_id:
                    continue
                if target_cap is not None and sess.capability != target_cap:
                    continue
                sess.revoked = True
                self._sessions.pop(sess_id, None)
                to_revoke.append(sess)

        killed_records: list[dict[str, Any]] = []
        for sess in to_revoke:
            teardown, fd_closed = sess.terminate(timeout_s=eff_timeout, mark_revoked=True)
            rec: dict[str, Any] = {
                "session_id": sess.session_id,
                "kind": sess.kind,
                "capability": sess.capability,
                "pid": teardown.pid,
                "pgid": teardown.pgid,
                "exit_code": teardown.returncode,
                "sent_sigterm": teardown.sent_sigterm,
                "sent_sigkill": teardown.sent_sigkill,
                "already_exited": teardown.already_exited,
                "group_cleared": teardown.group_cleared,
                "fd_closed": fd_closed,
            }
            killed_records.append(rec)
            self._emit_audit(
                action="host.exec.revoke_kill",
                app_id=eff_app_id,
                capability=sess.capability,
                status="OK",
                extra=rec,
            )

        session_ids = [rec["session_id"] for rec in killed_records]
        self._emit_audit(
            action="host.exec.revoke",
            app_id=eff_app_id,
            capability=target_cap or "*",
            status="OK",
            extra={
                "killed_count": len(killed_records),
                "session_ids": session_ids,
            },
        )
        return {
            "app_id": eff_app_id,
            "capability": target_cap,
            "killed_count": len(killed_records),
            "session_ids": session_ids,
            "sessions": killed_records,
        }

    def close(self, *, timeout_s: float | None = None) -> list[dict[str, Any]]:
        """Terminate all tracked sessions across all apps."""
        with self._lock:
            app_ids = sorted({sess.app_id for sess in self._sessions.values()})
        results: list[dict[str, Any]] = []
        for aid in app_ids:
            results.append(self.revoke_app(aid, capability=None, timeout_s=timeout_s))
        self._supervisor.stop_all(timeout_s=self._revoke_timeout_s if timeout_s is None else timeout_s)
        return results

    def __enter__(self) -> HostExecService:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Literal[False]:
        _ = (exc_type, exc, tb)
        self.close()
        return False


def register_host_exec_rpcs(
    registry: RpcHandlerRegistry,
    service: HostExecService | None = None,
    *,
    audit_logger: AuditLogger | None = None,
    default_cwd: Path | str | None = None,
    allowed_cwd_roots: Sequence[Path | str] | None = None,
    default_timeout_s: float = DEFAULT_EXEC_TIMEOUT_S,
    max_timeout_s: float = MAX_EXEC_TIMEOUT_S,
    max_output_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES,
    revoke_timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    max_sessions_per_app: int = DEFAULT_MAX_SESSIONS_PER_APP,
    host_env: Mapping[str, str] | None = None,
    allow_env: Collection[str] = (),
) -> HostExecService:
    """Register all Tier 3 ``host.process.*`` and ``host.pty.*`` RPCs on ``RpcHandlerRegistry``.

    Fail-closed Tier 3 capability checks run in ``RpcHandlerRegistry`` before
    invoking any handler, and are additionally re-verified against any stricter
    context or service policy.
    """
    svc = service or HostExecService(
        audit_logger=audit_logger,
        default_cwd=default_cwd,
        allowed_cwd_roots=allowed_cwd_roots,
        default_timeout_s=default_timeout_s,
        max_timeout_s=max_timeout_s,
        max_output_bytes=max_output_bytes,
        revoke_timeout_s=revoke_timeout_s,
        max_sessions_per_app=max_sessions_per_app,
        host_env=host_env,
        allow_env=allow_env,
    )

    def _effective_auth(
        request: RpcRequest,
        context: Any,
        required_cap: str,
    ) -> tuple[str | None, Collection[str] | None, CapabilityChecker | None]:
        ctx_app_id, ctx_grants, ctx_checker = _extract_context_auth(context)
        eff_app_id = request.app_id or ctx_app_id
        # RpcHandlerRegistry verified `required_cap` before invoking the handler.
        # If neither `context` nor `svc` configures a broader policy, scope strictly
        # to `{required_cap}`.
        if ctx_grants is None and ctx_checker is None and not svc.has_configured_auth:
            return eff_app_id, frozenset({required_cap}), None
        return eff_app_id, ctx_grants, ctx_checker

    def _handle_exec(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PROCESS_EXEC
        )
        return svc.exec(
            params.get("argv"),  # type: ignore[arg-type]
            cwd=params.get("cwd"),
            env=params.get("env"),
            stdin=params.get("stdin"),
            stdin_encoding=params.get("stdin_encoding", "utf-8"),
            encoding=params.get("encoding", "utf-8"),
            timeout_s=params.get("timeout_s"),
            max_output_bytes=params.get("max_output_bytes"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_spawn(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PROCESS_EXEC
        )
        return svc.spawn(
            params.get("argv"),  # type: ignore[arg-type]
            cwd=params.get("cwd"),
            env=params.get("env"),
            max_output_bytes=params.get("max_output_bytes"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_poll(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PROCESS_EXEC
        )
        return svc.poll(
            params.get("session_id"),  # type: ignore[arg-type]
            drain_output=params.get("drain_output", True),
            encoding=params.get("encoding", "utf-8"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_kill(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PROCESS_EXEC
        )
        return svc.kill(
            params.get("session_id"),  # type: ignore[arg-type]
            timeout_s=params.get("timeout_s"),
            force=params.get("force", False),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_list(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PROCESS_EXEC
        )
        return svc.list_processes(
            include_exited=params.get("include_exited", False),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_pty_open(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PTY
        )
        return svc.pty_open(
            params.get("argv"),  # type: ignore[arg-type]
            cwd=params.get("cwd"),
            env=params.get("env"),
            rows=params.get("rows", DEFAULT_PTY_ROWS),
            cols=params.get("cols", DEFAULT_PTY_COLS),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_pty_write(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PTY
        )
        if "data" not in params:
            raise HostExecValidationError("params.data is required for host.pty.write")
        return svc.pty_write(
            params.get("session_id"),  # type: ignore[arg-type]
            params["data"],
            encoding=params.get("encoding", "utf-8"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_pty_read(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PTY
        )
        return svc.pty_read(
            params.get("session_id"),  # type: ignore[arg-type]
            max_bytes=params.get("max_bytes"),
            timeout_s=params.get("timeout_s"),
            encoding=params.get("encoding", "utf-8"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_pty_resize(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PTY
        )
        return svc.pty_resize(
            params.get("session_id"),  # type: ignore[arg-type]
            params.get("rows"),  # type: ignore[arg-type]
            params.get("cols"),  # type: ignore[arg-type]
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    def _handle_pty_close(request: RpcRequest, context: Any) -> dict[str, Any]:
        params = request.params
        eff_app_id, eff_grants, eff_checker = _effective_auth(
            request, context, CAPABILITY_HOST_PTY
        )
        return svc.pty_close(
            params.get("session_id"),  # type: ignore[arg-type]
            timeout_s=params.get("timeout_s"),
            app_id=eff_app_id,
            granted_capabilities=eff_grants,
            capability_checker=eff_checker,
        )

    registry.register_method(
        "host.process.exec",
        _handle_exec,
        capability=CAPABILITY_HOST_PROCESS_EXEC,
        description="Execute an audited Tier 3 host subprocess in an isolated process group",
    )
    registry.register_method(
        "host.process.spawn",
        _handle_spawn,
        capability=CAPABILITY_HOST_PROCESS_EXEC,
        description="Spawn an audited Tier 3 tracked subprocess in an isolated process group",
    )
    registry.register_method(
        "host.process.poll",
        _handle_poll,
        capability=CAPABILITY_HOST_PROCESS_EXEC,
        description="Poll status and output of a tracked Tier 3 subprocess session",
    )
    registry.register_method(
        "host.process.kill",
        _handle_kill,
        capability=CAPABILITY_HOST_PROCESS_EXEC,
        description="Terminate a tracked Tier 3 subprocess process group",
    )
    registry.register_method(
        "host.process.list",
        _handle_list,
        capability=CAPABILITY_HOST_PROCESS_EXEC,
        description="List tracked Tier 3 subprocess sessions for the calling app",
    )
    registry.register_method(
        "host.pty.open",
        _handle_pty_open,
        capability=CAPABILITY_HOST_PTY,
        description="Open an audited Tier 3 POSIX PTY session in an isolated process group",
    )
    registry.register_method(
        "host.pty.write",
        _handle_pty_write,
        capability=CAPABILITY_HOST_PTY,
        description="Write input bytes to a tracked Tier 3 POSIX PTY session",
    )
    registry.register_method(
        "host.pty.read",
        _handle_pty_read,
        capability=CAPABILITY_HOST_PTY,
        description="Read output bytes from a tracked Tier 3 POSIX PTY session",
    )
    registry.register_method(
        "host.pty.resize",
        _handle_pty_resize,
        capability=CAPABILITY_HOST_PTY,
        description="Resize a tracked Tier 3 POSIX PTY window",
    )
    registry.register_method(
        "host.pty.close",
        _handle_pty_close,
        capability=CAPABILITY_HOST_PTY,
        description="Close a tracked Tier 3 POSIX PTY session and terminate its process group",
    )

    return svc


__all__ = [
    "AuditLogger",
    "CAPABILITY_HOST_PROCESS_EXEC",
    "CAPABILITY_HOST_PTY",
    "CapabilityChecker",
    "CapabilityGate",
    "DEFAULT_EXEC_MAX_OUTPUT_BYTES",
    "DEFAULT_EXEC_MAX_STDIN_BYTES",
    "DEFAULT_EXEC_TIMEOUT_S",
    "DEFAULT_KILL_TIMEOUT_S",
    "DEFAULT_MAX_ARGV_LEN",
    "DEFAULT_MAX_SESSIONS_PER_APP",
    "DEFAULT_PTY_COLS",
    "DEFAULT_PTY_READ_BYTES",
    "DEFAULT_PTY_READ_TIMEOUT_S",
    "DEFAULT_PTY_ROWS",
    "DEFAULT_PTY_WRITE_BYTES",
    "DEFAULT_REVOKE_TIMEOUT_S",
    "HOST_EXEC_RPC_METHODS",
    "HOST_PROCESS_RPC_METHODS",
    "HOST_PTY_RPC_METHODS",
    "HostExecCapabilityDeniedError",
    "HostExecContext",
    "HostExecError",
    "HostExecLimitError",
    "HostExecService",
    "HostExecSessionNotFoundError",
    "HostExecValidationError",
    "HostPtyUnsupportedError",
    "MAX_EXEC_TIMEOUT_S",
    "MAX_PTY_COLS",
    "MAX_PTY_READ_BYTES",
    "MAX_PTY_READ_TIMEOUT_S",
    "MAX_PTY_ROWS",
    "register_host_exec_rpcs",
    "validate_argv",
    "validate_child_env_overrides",
    "validate_cwd",
]
