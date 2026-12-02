"""Canonical installed-app MCP session registry and explicit attach toggle.

Stdlib-only module providing:
- OS-appropriate canonical session directory resolution (``default_mcp_sessions_dir``).
- Strict validation of sanitized ``app_id`` values, loopback-only HTTP endpoints,
  and non-empty bearer tokens.
- Atomic ``0o600`` session persistence inside a ``0o700`` sessions directory with
  ``fsync`` + ``os.replace`` and thread/process locking.
- Fail-closed opt-in agent attachment (``attach_enabled=False`` by default for
  installed apps) with PID liveness verification, stale/corrupt pruning, and
  token scrubbing across listings, summaries, reprs, errors, and audit events.
- Platform-neutral ``McpAttachMenuHook`` and ``build_mcp_attach_menu_model``
  matching the ``PermissionsMenuHook`` pattern without eager GUI/PyObjC imports.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
import errno
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

from .mcp_protocol import MCP_PROTOCOL_VERSION

MCP_SESSION_SCHEMA_VERSION = 1
VALID_SESSION_MODES: frozenset[str] = frozenset({"installed", "preview", "dev", "editable"})
MCP_ATTACH_TOGGLE_ACTION_ID = "mcp.attach.toggle"
MCP_ATTACH_MENU_LABEL = "Allow Cursor / Agent Attachment"

_LOCK_FILENAME = ".sessions.lock"
_MAX_APP_ID_LEN = 128
_APP_ID_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?$", re.ASCII)
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost"})
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_REDACTED_DISPLAY = "[REDACTED]"

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}

PidAliveFn = Callable[[int], bool]
AuditCallback = Callable[[dict[str, object]], None]


class McpSessionError(RuntimeError):
    """Base error for MCP session registry operations."""


class InvalidMcpSessionError(ValueError, McpSessionError):
    """Raised when session fields, identifiers, endpoints, or stored files are invalid."""


class McpSessionNotFoundError(McpSessionError, KeyError):
    """Raised when a session is missing, stale (dead PID), or unreadable."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "MCP session not found"


class McpAttachDisabledError(PermissionError, McpSessionError):
    """Raised when an active app session has agent attachment disabled."""

    def __init__(self, message: str, *, app_id: str) -> None:
        super().__init__(message)
        self.app_id = app_id


def _get_path_lock(sessions_dir: Path) -> threading.RLock:
    key = str(sessions_dir.resolve(strict=False))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def default_mcp_sessions_dir(
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Resolve the OS-appropriate canonical directory for installed-app MCP sessions.

    - macOS: ``~/Library/Application Support/Luvatrix/sessions``
    - Linux: ``$XDG_STATE_HOME/luvatrix/sessions`` or ``~/.local/state/luvatrix/sessions``
    - Windows: ``%LOCALAPPDATA%/Luvatrix/sessions``
    """
    environ = env if env is not None else os.environ
    env_override = environ.get("LUVATRIX_MCP_SESSIONS_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser()

    plat = (platform_name if platform_name is not None else sys.platform).lower()
    home_dir = Path(home) if home is not None else Path.home()

    if plat in ("darwin", "macos"):
        return home_dir / "Library" / "Application Support" / "Luvatrix" / "sessions"

    if plat.startswith("win"):
        local_appdata = environ.get("LOCALAPPDATA", "").strip()
        if local_appdata:
            return Path(local_appdata) / "Luvatrix" / "sessions"
        return home_dir / "AppData" / "Local" / "Luvatrix" / "sessions"

    xdg_state_home = environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state_home and Path(xdg_state_home).is_absolute():
        return Path(xdg_state_home) / "luvatrix" / "sessions"
    return home_dir / ".local" / "state" / "luvatrix" / "sessions"


def _has_control_or_whitespace(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def sanitize_session_app_id(app_id: str) -> str:
    """Validate and return a safe ``app_id``, rejecting traversal and path separators."""
    if not isinstance(app_id, str):
        raise InvalidMcpSessionError("app_id must be a string")
    if not app_id or len(app_id) > _MAX_APP_ID_LEN:
        raise InvalidMcpSessionError(f"app_id length must be between 1 and {_MAX_APP_ID_LEN}")
    if ".." in app_id or not _APP_ID_RE.fullmatch(app_id):
        raise InvalidMcpSessionError(
            "app_id must contain only ASCII letters, digits, '.', '_', '-' "
            "without leading/trailing punctuation or '..'"
        )
    head = app_id.split(".", 1)[0].upper()
    if app_id.upper() in _WINDOWS_RESERVED_NAMES or head in _WINDOWS_RESERVED_NAMES:
        raise InvalidMcpSessionError(f"app_id uses reserved OS device name: {app_id!r}")
    return app_id


def validate_loopback_endpoint(endpoint: str) -> str:
    """Validate that ``endpoint`` is strictly ``http://127.0.0.1:<port>[/...]`` or ``http://localhost:<port>[/...]``."""
    if not isinstance(endpoint, str) or not endpoint:
        raise InvalidMcpSessionError("endpoint must be a non-empty string")
    if _has_control_or_whitespace(endpoint):
        raise InvalidMcpSessionError("endpoint must not contain whitespace or control characters")
    if "?" in endpoint or "#" in endpoint:
        raise InvalidMcpSessionError("endpoint must not contain query parameters or fragments")

    parsed = urlsplit(endpoint)
    if parsed.scheme != "http":
        raise InvalidMcpSessionError("endpoint scheme must be 'http'")
    if parsed.username is not None or parsed.password is not None:
        raise InvalidMcpSessionError("endpoint must not include userinfo")

    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise InvalidMcpSessionError("endpoint host must be '127.0.0.1' or 'localhost'")

    try:
        port = parsed.port
    except ValueError as exc:
        raise InvalidMcpSessionError("endpoint port is invalid") from exc
    if port is None or port < 1 or port > 65535:
        raise InvalidMcpSessionError("endpoint must include a valid port between 1 and 65535")

    if parsed.netloc.lower() != f"{host}:{port}":
        raise InvalidMcpSessionError("endpoint authority must strictly match '<loopback_host>:<port>'")

    path = parsed.path
    if path:
        if not path.startswith("/") or "\\" in path:
            raise InvalidMcpSessionError("endpoint path is invalid")
        if ".." in path.split("/"):
            raise InvalidMcpSessionError("endpoint path must not contain traversal segments")

    return endpoint


def _validate_session_token(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise InvalidMcpSessionError("session bearer credential must be a non-empty string")
    if _has_control_or_whitespace(value):
        raise InvalidMcpSessionError(
            "session bearer credential must not contain whitespace or control characters"
        )
    if value == _REDACTED_DISPLAY:
        raise InvalidMcpSessionError("session bearer credential must not be a redacted placeholder")
    return value


def _validate_pid(pid: Any) -> int:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise InvalidMcpSessionError("pid must be a positive integer")
    return pid


def _validate_started_at(started_at: Any) -> float:
    if isinstance(started_at, bool) or not isinstance(started_at, (int, float)):
        raise InvalidMcpSessionError("started_at must be a finite non-negative number")
    val = float(started_at)
    if not math.isfinite(val) or val < 0.0:
        raise InvalidMcpSessionError("started_at must be a finite non-negative number")
    return val


def _validate_attach_enabled(attach_enabled: Any) -> bool:
    if not isinstance(attach_enabled, bool):
        raise InvalidMcpSessionError("attach_enabled must be a boolean")
    return attach_enabled


def _validate_mode(mode: Any) -> str:
    if not isinstance(mode, str) or mode not in VALID_SESSION_MODES:
        allowed = ", ".join(sorted(VALID_SESSION_MODES))
        raise InvalidMcpSessionError(f"mode must be one of: {allowed}")
    return mode


def _validate_capabilities(capabilities: Any) -> tuple[str, ...]:
    if isinstance(capabilities, (str, bytes)) or not isinstance(capabilities, Iterable):
        raise InvalidMcpSessionError("capabilities must be an iterable of non-empty strings")
    cleaned: set[str] = set()
    for item in capabilities:
        if not isinstance(item, str) or not item.strip() or _has_control_chars(item):
            raise InvalidMcpSessionError("each capability must be a non-empty string without control characters")
        cleaned.add(item.strip())
    return tuple(sorted(cleaned))


def _validate_protocol_version(protocol_version: Any) -> str:
    if not isinstance(protocol_version, str) or not protocol_version.strip() or _has_control_chars(protocol_version):
        raise InvalidMcpSessionError("protocol_version must be a non-empty string")
    return protocol_version.strip()


def default_pid_alive(pid: int) -> bool:
    """Return True if process ``pid`` is currently alive on this host."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "posix":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError as exc:
            if exc.errno == errno.ESRCH:
                return False
            if exc.errno == errno.EPERM:
                return True
            return False
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class McpSessionRecord:
    """One registered MCP session for a running Luvatrix app.

    ``repr()`` and default ``to_dict()`` always scrub ``token`` so bearer
    credentials are never leaked into logs, tracebacks, or session listings.
    """

    app_id: str
    pid: int
    endpoint: str
    token: str | None
    started_at: float
    attach_enabled: bool
    mode: str
    capabilities: tuple[str, ...]
    protocol_version: str = MCP_PROTOCOL_VERSION

    def __repr__(self) -> str:
        token_repr = repr(_REDACTED_DISPLAY) if self.token else "None"
        return (
            f"McpSessionRecord(app_id={self.app_id!r}, pid={self.pid!r}, "
            f"endpoint={self.endpoint!r}, token={token_repr}, "
            f"started_at={self.started_at!r}, attach_enabled={self.attach_enabled!r}, "
            f"mode={self.mode!r}, capabilities={self.capabilities!r}, "
            f"protocol_version={self.protocol_version!r})"
        )

    def redacted(self) -> "McpSessionRecord":
        """Return a copy of this session with the bearer token removed."""
        if self.token is None:
            return self
        return replace(self, token=None)

    def to_dict(self, *, include_token: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": MCP_SESSION_SCHEMA_VERSION,
            "app_id": self.app_id,
            "pid": self.pid,
            "endpoint": self.endpoint,
            "started_at": self.started_at,
            "attach_enabled": self.attach_enabled,
            "mode": self.mode,
            "capabilities": list(self.capabilities),
            "protocol_version": self.protocol_version,
        }
        if include_token and self.token is not None:
            payload["token"] = self.token
        return payload

    @classmethod
    def from_dict(cls, data: Any) -> "McpSessionRecord":
        if not isinstance(data, dict):
            raise InvalidMcpSessionError("session payload must be a JSON object")
        schema_version = data.get("schema_version", MCP_SESSION_SCHEMA_VERSION)
        if isinstance(schema_version, bool) or schema_version != MCP_SESSION_SCHEMA_VERSION:
            raise InvalidMcpSessionError("unsupported MCP session schema_version")
        return cls(
            app_id=sanitize_session_app_id(data.get("app_id")),
            pid=_validate_pid(data.get("pid")),
            endpoint=validate_loopback_endpoint(data.get("endpoint")),
            token=_validate_session_token(data.get("token")),
            started_at=_validate_started_at(data.get("started_at")),
            attach_enabled=_validate_attach_enabled(data.get("attach_enabled")),
            mode=_validate_mode(data.get("mode")),
            capabilities=_validate_capabilities(data.get("capabilities", ())),
            protocol_version=_validate_protocol_version(data.get("protocol_version")),
        )


def _chmod_private(path: Path, mode: int) -> None:
    if os.name == "posix":
        os.chmod(path, mode)


def _fsync_directory_best_effort(directory: Path) -> None:
    if os.name != "posix":
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        with suppress(OSError):
            os.fsync(dir_fd)
    finally:
        with suppress(OSError):
            os.close(dir_fd)


def _atomic_write_json_0600(path: Path, payload: Mapping[str, Any]) -> None:
    if path.is_symlink():
        raise InvalidMcpSessionError(f"refusing to write through symlink: {path.name!r}")
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        _chmod_private(path, 0o600)
        _fsync_directory_best_effort(path.parent)
    finally:
        if os.path.exists(tmp_name):
            with suppress(OSError):
                os.unlink(tmp_name)


class McpSessionRegistry:
    """Canonical registry of active MCP sessions for installed/running Luvatrix apps."""

    def __init__(
        self,
        sessions_dir: str | Path | None = None,
        *,
        pid_alive_fn: PidAliveFn | None = None,
        audit_logger: AuditCallback | None = None,
    ) -> None:
        self._sessions_dir = (
            Path(sessions_dir) if sessions_dir is not None else default_mcp_sessions_dir()
        )
        self._pid_alive_fn: PidAliveFn = pid_alive_fn if pid_alive_fn is not None else default_pid_alive
        self._audit_logger = audit_logger

    @property
    def sessions_dir(self) -> Path:
        return self._sessions_dir

    def is_pid_alive(self, pid: int) -> bool:
        return bool(self._pid_alive_fn(pid))

    def session_path(self, app_id: str) -> Path:
        """Return the canonical ``<sessions_dir>/<app_id>.json`` path for ``app_id``."""
        safe_id = sanitize_session_app_id(app_id)
        candidate = self._sessions_dir / f"{safe_id}.json"
        if candidate.parent != self._sessions_dir or candidate.name != f"{safe_id}.json":
            raise InvalidMcpSessionError(f"resolved session path escapes sessions dir for {safe_id!r}")
        return candidate

    def _ensure_sessions_dir(self) -> None:
        if self._sessions_dir.is_symlink():
            raise InvalidMcpSessionError("sessions directory must not be a symlink")
        self._sessions_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _chmod_private(self._sessions_dir, 0o700)

    @contextmanager
    def _locked(self, *, create_dir: bool) -> Iterator[None]:
        thread_lock = _get_path_lock(self._sessions_dir)
        with thread_lock:
            if create_dir:
                self._ensure_sessions_dir()
            if fcntl is None or not self._sessions_dir.exists():
                yield
                return
            lock_path = self._sessions_dir / _LOCK_FILENAME
            if lock_path.is_symlink():
                raise InvalidMcpSessionError("session registry lock file must not be a symlink")
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                if os.name == "posix":
                    os.fchmod(fd, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    with suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                with suppress(OSError):
                    os.close(fd)

    def _emit_audit(self, action: str, app_id: str, **extra: object) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, object] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": "mcp_sessions",
            "app_id": app_id,
        }
        entry.update(extra)
        self._audit_logger(entry)

    def _read_session_file(self, path: Path, *, expected_app_id: str | None = None) -> McpSessionRecord:
        if path.is_symlink():
            raise InvalidMcpSessionError(f"refusing to read symlinked session file: {path.name!r}")
        try:
            raw_text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise InvalidMcpSessionError(f"failed to read session file {path.name!r}") from exc
        try:
            data = json.loads(raw_text)
        except ValueError as exc:
            raise InvalidMcpSessionError(f"corrupt JSON in session file {path.name!r}") from exc
        record = McpSessionRecord.from_dict(data)
        if expected_app_id is not None and record.app_id != expected_app_id:
            raise InvalidMcpSessionError(
                f"session file {path.name!r} app_id mismatch for {expected_app_id!r}"
            )
        if f"{record.app_id}.json" != path.name:
            raise InvalidMcpSessionError(f"session file {path.name!r} does not match its app_id")
        return record

    def _safe_unlink(self, path: Path) -> bool:
        if path.is_symlink():
            return False
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return False

    def register_session(
        self,
        app_id: str,
        *,
        endpoint: str,
        token: str,
        pid: int | None = None,
        started_at: float | None = None,
        attach_enabled: bool = False,
        mode: str = "installed",
        capabilities: Iterable[str] = (),
        protocol_version: str = MCP_PROTOCOL_VERSION,
    ) -> McpSessionRecord:
        """Register or replace an app's MCP session using an atomic ``0o600`` write."""
        record = McpSessionRecord(
            app_id=sanitize_session_app_id(app_id),
            pid=_validate_pid(os.getpid() if pid is None else pid),
            endpoint=validate_loopback_endpoint(endpoint),
            token=_validate_session_token(token),
            started_at=_validate_started_at(time.time() if started_at is None else started_at),
            attach_enabled=_validate_attach_enabled(attach_enabled),
            mode=_validate_mode(mode),
            capabilities=_validate_capabilities(capabilities),
            protocol_version=_validate_protocol_version(protocol_version),
        )
        path = self.session_path(record.app_id)
        with self._locked(create_dir=True):
            _atomic_write_json_0600(path, record.to_dict(include_token=True))
        self._emit_audit(
            "mcp_session_registered",
            record.app_id,
            pid=record.pid,
            mode=record.mode,
            attach_enabled=record.attach_enabled,
        )
        return record

    def set_attach_enabled(self, app_id: str, enabled: bool) -> McpSessionRecord:
        """Atomically update ``attach_enabled`` for an existing session; returns redacted summary."""
        safe_id = sanitize_session_app_id(app_id)
        target_enabled = _validate_attach_enabled(enabled)
        path = self.session_path(safe_id)
        with self._locked(create_dir=False):
            if not path.exists() and not path.is_symlink():
                raise McpSessionNotFoundError(f"no active MCP session for app_id={safe_id!r}")
            current = self._read_session_file(path, expected_app_id=safe_id)
            updated = replace(current, attach_enabled=target_enabled)
            _atomic_write_json_0600(path, updated.to_dict(include_token=True))
        self._emit_audit(
            "mcp_session_attach_enabled" if target_enabled else "mcp_session_attach_disabled",
            safe_id,
            pid=updated.pid,
            previous_enabled=current.attach_enabled,
            new_enabled=target_enabled,
        )
        return updated.redacted()

    def get_session(self, app_id: str, *, include_token: bool = False) -> McpSessionRecord | None:
        """Return the session record for ``app_id`` (redacted by default), or ``None`` if absent."""
        safe_id = sanitize_session_app_id(app_id)
        path = self.session_path(safe_id)
        with self._locked(create_dir=False):
            if not path.exists() and not path.is_symlink():
                return None
            record = self._read_session_file(path, expected_app_id=safe_id)
            return record if include_token else record.redacted()

    def resolve_attachable_session(
        self,
        app_id: str,
        *,
        prune_stale: bool = True,
    ) -> McpSessionRecord:
        """Verify session exists, PID is alive, and ``attach_enabled`` is True; return full record."""
        safe_id = sanitize_session_app_id(app_id)
        path = self.session_path(safe_id)
        with self._locked(create_dir=False):
            if not path.exists() and not path.is_symlink():
                raise McpSessionNotFoundError(f"no active MCP session for app_id={safe_id!r}")
            if path.is_symlink():
                raise McpSessionNotFoundError(
                    f"MCP session for app_id={safe_id!r} is unreadable (symlink rejected)"
                )
            try:
                record = self._read_session_file(path, expected_app_id=safe_id)
            except InvalidMcpSessionError:
                if prune_stale:
                    self._safe_unlink(path)
                raise McpSessionNotFoundError(
                    f"MCP session for app_id={safe_id!r} is corrupt or unreadable"
                ) from None

            if not self.is_pid_alive(record.pid):
                if prune_stale:
                    self._safe_unlink(path)
                raise McpSessionNotFoundError(
                    f"MCP session for app_id={safe_id!r} is stale (pid={record.pid} is not running)"
                )

            if not record.attach_enabled:
                raise McpAttachDisabledError(
                    f"agent attachment is disabled for app_id={safe_id!r}; "
                    f"enable '{MCP_ATTACH_MENU_LABEL}' in the app menu",
                    app_id=safe_id,
                )

        self._emit_audit(
            "mcp_session_attach_resolved",
            safe_id,
            pid=record.pid,
            mode=record.mode,
        )
        return record

    def list_sessions(self, *, prune_stale: bool = True) -> list[McpSessionRecord]:
        """Return live sessions with tokens scrubbed, pruning dead-PID / corrupt files when enabled."""
        with self._locked(create_dir=False):
            if not self._sessions_dir.exists() or self._sessions_dir.is_symlink():
                return []
            live: list[McpSessionRecord] = []
            for entry in sorted(self._sessions_dir.iterdir(), key=lambda p: p.name):
                name = entry.name
                if name.startswith(".") or not name.endswith(".json"):
                    continue
                if entry.is_symlink() or not entry.is_file():
                    continue
                try:
                    record = self._read_session_file(entry)
                except InvalidMcpSessionError:
                    if prune_stale and self._safe_unlink(entry):
                        self._emit_audit("mcp_session_pruned_corrupt", name.removesuffix(".json"))
                    continue
                if not self.is_pid_alive(record.pid):
                    if prune_stale and self._safe_unlink(entry):
                        self._emit_audit(
                            "mcp_session_pruned_stale",
                            record.app_id,
                            pid=record.pid,
                        )
                    continue
                live.append(record.redacted())
            live.sort(key=lambda rec: rec.app_id)
            return live

    def unregister_session(self, app_id: str, *, pid: int | None = None) -> bool:
        """Remove the session for ``app_id``. When ``pid`` is given, remove only if PID matches."""
        safe_id = sanitize_session_app_id(app_id)
        expected_pid = _validate_pid(pid) if pid is not None else None
        path = self.session_path(safe_id)
        with self._locked(create_dir=False):
            if not path.exists() and not path.is_symlink():
                return False
            if path.is_symlink():
                return False
            if expected_pid is not None:
                try:
                    current = self._read_session_file(path, expected_app_id=safe_id)
                except InvalidMcpSessionError:
                    return False
                if current.pid != expected_pid:
                    return False
            removed = self._safe_unlink(path)
        if removed:
            self._emit_audit("mcp_session_unregistered", safe_id, pid=expected_pid)
        return removed


@dataclass(frozen=True)
class McpAttachMenuAction:
    """Platform-neutral descriptor for the opt-in agent attachment menu item."""

    action_id: str
    kind: str
    label: str
    checked: bool
    enabled: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "kind": self.kind,
            "label": self.label,
            "checked": self.checked,
            "enabled": self.enabled,
        }


@dataclass(frozen=True)
class McpAttachMenuToggleResult:
    """Result emitted after toggling agent attachment via ``McpAttachMenuHook``."""

    app_id: str
    action_id: str
    previous_enabled: bool
    new_enabled: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.app_id,
            "action_id": self.action_id,
            "previous_enabled": self.previous_enabled,
            "new_enabled": self.new_enabled,
        }


@dataclass(frozen=True)
class McpAttachMenuModel:
    """Immutable view model for rendering an app's MCP agent-attachment toggle menu."""

    title: str
    app_id: str
    session_active: bool
    attach_enabled: bool
    actions: tuple[McpAttachMenuAction, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "app_id": self.app_id,
            "session_active": self.session_active,
            "attach_enabled": self.attach_enabled,
            "actions": [action.to_dict() for action in self.actions],
        }


def build_mcp_attach_menu_model(
    app_id: str,
    registry: McpSessionRegistry,
    *,
    title: str = "MCP",
    label: str = MCP_ATTACH_MENU_LABEL,
) -> McpAttachMenuModel:
    """Build a platform-agnostic ``McpAttachMenuModel`` for desktop chrome menus."""
    safe_id = sanitize_session_app_id(app_id)
    session: McpSessionRecord | None
    try:
        session = registry.get_session(safe_id, include_token=False)
    except InvalidMcpSessionError:
        session = None

    session_active = session is not None and registry.is_pid_alive(session.pid)
    attach_enabled = bool(session.attach_enabled) if (session is not None and session_active) else False
    action = McpAttachMenuAction(
        action_id=MCP_ATTACH_TOGGLE_ACTION_ID,
        kind="toggle",
        label=label,
        checked=attach_enabled,
        enabled=session_active,
    )
    return McpAttachMenuModel(
        title=title,
        app_id=safe_id,
        session_active=session_active,
        attach_enabled=attach_enabled,
        actions=(action,),
    )


class McpAttachMenuHook:
    """Decoupled controller bridging native OS menus to ``McpSessionRegistry``."""

    def __init__(
        self,
        *,
        app_id: str,
        registry: McpSessionRegistry,
        on_change: Callable[[McpAttachMenuToggleResult], None] | None = None,
        audit_logger: AuditCallback | None = None,
        title: str = "MCP",
        label: str = MCP_ATTACH_MENU_LABEL,
    ) -> None:
        self._app_id = sanitize_session_app_id(app_id)
        self._registry = registry
        self._on_change = on_change
        self._audit_logger = audit_logger
        self._title = title
        self._label = label

    @property
    def app_id(self) -> str:
        return self._app_id

    def build_model(self) -> McpAttachMenuModel:
        return build_mcp_attach_menu_model(
            self._app_id,
            self._registry,
            title=self._title,
            label=self._label,
        )

    def toggle(self, *, enabled: bool | None = None) -> McpAttachMenuToggleResult:
        current = self._registry.get_session(self._app_id, include_token=False)
        if current is None or not self._registry.is_pid_alive(current.pid):
            raise McpSessionNotFoundError(f"no active MCP session for app_id={self._app_id!r}")
        previous = current.attach_enabled
        target = (not previous) if enabled is None else bool(enabled)
        self._registry.set_attach_enabled(self._app_id, target)

        result = McpAttachMenuToggleResult(
            app_id=self._app_id,
            action_id=MCP_ATTACH_TOGGLE_ACTION_ID,
            previous_enabled=previous,
            new_enabled=target,
        )
        if self._audit_logger is not None:
            self._audit_logger(
                {
                    "ts_ns": time.time_ns(),
                    "action": "mcp_attach_menu_enabled" if target else "mcp_attach_menu_disabled",
                    "actor": "mcp_attach_menu",
                    "app_id": self._app_id,
                    "previous_enabled": previous,
                    "new_enabled": target,
                    "source": "menu",
                }
            )
        if self._on_change is not None:
            self._on_change(result)
        return result

    def set_enabled(self, enabled: bool) -> McpAttachMenuToggleResult:
        return self.toggle(enabled=bool(enabled))

    def dispatch(self, action_id: str) -> McpAttachMenuToggleResult:
        if action_id == MCP_ATTACH_TOGGLE_ACTION_ID:
            return self.toggle()
        raise KeyError(f"unknown MCP attach menu action_id: {action_id!r}")


__all__ = [
    "MCP_SESSION_SCHEMA_VERSION",
    "VALID_SESSION_MODES",
    "MCP_ATTACH_TOGGLE_ACTION_ID",
    "MCP_ATTACH_MENU_LABEL",
    "McpSessionError",
    "InvalidMcpSessionError",
    "McpSessionNotFoundError",
    "McpAttachDisabledError",
    "McpSessionRecord",
    "McpSessionRegistry",
    "McpAttachMenuAction",
    "McpAttachMenuToggleResult",
    "McpAttachMenuModel",
    "McpAttachMenuHook",
    "default_mcp_sessions_dir",
    "default_pid_alive",
    "sanitize_session_app_id",
    "validate_loopback_endpoint",
    "build_mcp_attach_menu_model",
]
