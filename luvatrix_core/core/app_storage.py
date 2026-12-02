"""Host-mediated per-app storage service (`storage.app`).

Provides isolated per-app storage roots under OS-appropriate application data
directories, an atomic SQLite-backed KV store, canonical-path-enforced scoped
file operations with symlink-escape rejection, capability gating, and optional
security audit logging.
"""

from __future__ import annotations

import atexit
import base64
from collections.abc import Collection, Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Literal
import weakref

STORAGE_CAPABILITY = "storage.app"

StorageStatus = Literal["OK", "DENIED", "NOT_FOUND", "ERROR"]
CapabilityGate = Callable[[str, str], bool]
AuditCallback = Callable[[dict[str, object]], None]

_MAX_APP_ID_LEN = 128
_MAX_KV_KEY_LEN = 1024
_APP_ID_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?$", re.ASCII)
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_MISSING = object()


class AppStorageError(RuntimeError):
    """Base error for host-mediated app storage operations."""


class InvalidAppIdError(ValueError, AppStorageError):
    """Raised when an ``app_id`` violates strict identifier sanitization rules."""


class StoragePathEscapeError(ValueError, AppStorageError):
    """Raised when a scoped file path attempts traversal or symlink escape."""


@dataclass(frozen=True)
class StorageResult:
    """Structured outcome returned by RPC-style storage dispatch."""

    status: StorageStatus
    value: Any = None
    error: str | None = None
    capability: str = STORAGE_CAPABILITY

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "capability": self.capability,
            "value": self.value,
        }
        if self.error is not None:
            payload["error"] = self.error
        return payload


class StoragePermissionDeniedError(PermissionError, AppStorageError):
    """Raised when ``storage.app`` capability enforcement denies an operation."""

    status: Literal["DENIED"] = "DENIED"

    def __init__(
        self,
        message: str,
        *,
        app_id: str,
        operation: str,
        capability: str = STORAGE_CAPABILITY,
    ) -> None:
        super().__init__(message)
        self.app_id = app_id
        self.operation = operation
        self.capability = capability

    def to_result(self) -> StorageResult:
        return StorageResult(
            status="DENIED",
            value=None,
            error=str(self),
            capability=self.capability,
        )


def sanitize_app_id(app_id: str) -> str:
    """Validate and return a safe ``app_id``, or raise ``InvalidAppIdError``."""
    if not isinstance(app_id, str):
        raise InvalidAppIdError("app_id must be a string")
    if not app_id or len(app_id) > _MAX_APP_ID_LEN:
        raise InvalidAppIdError(f"app_id length must be between 1 and {_MAX_APP_ID_LEN}")
    if ".." in app_id or not _APP_ID_RE.fullmatch(app_id):
        raise InvalidAppIdError(
            "app_id must contain only ASCII letters, digits, '.', '_', '-' "
            "without leading/trailing punctuation or '..'"
        )
    head = app_id.split(".", 1)[0].upper()
    if app_id.upper() in _WINDOWS_RESERVED_NAMES or head in _WINDOWS_RESERVED_NAMES:
        raise InvalidAppIdError(f"app_id uses reserved OS device name: {app_id!r}")
    return app_id


def app_storage_dir_name(app_id: str) -> str:
    """Return a deterministic, case-collision-safe directory name for ``app_id``."""
    safe = sanitize_app_id(app_id)
    digest = hashlib.sha256(safe.encode("utf-8")).hexdigest()[:12]
    return f"{safe.lower()}--{digest}"


def default_storage_base_dir(
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Resolve the OS-appropriate base directory for per-app host storage."""
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    environ = env if env is not None else os.environ
    home_dir = Path(home) if home is not None else Path.home()

    if plat in ("darwin", "macos"):
        return home_dir / "Library" / "Application Support" / "Luvatrix" / "apps"

    if plat.startswith("win"):
        local_appdata = environ.get("LOCALAPPDATA", "").strip()
        if local_appdata:
            return Path(local_appdata) / "Luvatrix" / "apps"
        appdata = environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "Luvatrix" / "apps"
        return home_dir / "AppData" / "Local" / "Luvatrix" / "apps"

    xdg_data_home = environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data_home and Path(xdg_data_home).is_absolute():
        return Path(xdg_data_home) / "luvatrix" / "apps"
    return home_dir / ".local" / "share" / "luvatrix" / "apps"


def _validate_kv_key(key: str) -> str:
    if not isinstance(key, str) or not key:
        raise ValueError("storage key must be a non-empty string")
    if len(key) > _MAX_KV_KEY_LEN:
        raise ValueError(f"storage key exceeds maximum length ({_MAX_KV_KEY_LEN})")
    if "\x00" in key:
        raise ValueError("storage key must not contain NUL bytes")
    return key


def _chmod_private(path: Path, mode: int) -> None:
    if os.name == "posix":
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def _close_service_weakref(ref: weakref.ReferenceType["AppStorageService"]) -> None:
    svc = ref()
    if svc is not None:
        svc.close()


class AppStorageService:
    """Host-mediated per-app storage service enforcing ``storage.app`` isolation.

    Each app receives an isolated directory under ``base_dir`` containing:
    - ``kv.sqlite3``: WAL-mode SQLite KV store with atomic transactions.
    - ``files/``: Canonicalized per-app file root rejecting traversal and symlink escapes.
    """

    def __init__(
        self,
        *,
        base_dir: str | Path | None = None,
        capability_gate: CapabilityGate | None = None,
        audit_logger: AuditCallback | None = None,
    ) -> None:
        self._base_dir = Path(base_dir) if base_dir is not None else default_storage_base_dir()
        self._capability_gate = capability_gate
        self._audit_logger = audit_logger
        self._lock = threading.RLock()
        self._connections: dict[str, sqlite3.Connection] = {}
        self._app_locks: dict[str, threading.RLock] = {}
        self._closed = False
        atexit.register(_close_service_weakref, weakref.ref(self))

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def __enter__(self) -> "AppStorageService":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Close all open SQLite connections managed by this service."""
        with self._lock:
            self._closed = True
            conns = list(self._connections.values())
            self._connections.clear()
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def close_app(self, app_id: str) -> None:
        """Close any cached SQLite connection for a single ``app_id``."""
        safe_id = sanitize_app_id(app_id)
        with self._lock:
            conn = self._connections.pop(safe_id, None)
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def app_root(self, app_id: str) -> Path:
        """Return the isolated canonical storage root for ``app_id`` without creating it."""
        dir_name = app_storage_dir_name(app_id)
        canonical_base = self._base_dir.resolve(strict=False)
        root = (canonical_base / dir_name).resolve(strict=False)
        if not root.is_relative_to(canonical_base) or root == canonical_base:
            raise StoragePathEscapeError(f"resolved app root escapes storage base: {app_id!r}")
        return root

    def for_app(
        self,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> "AppScopedStorage":
        """Return an app-bound storage facade for ``AppContext`` or local callers."""
        safe_id = sanitize_app_id(app_id)
        frozen_caps = frozenset(granted_capabilities) if granted_capabilities is not None else None
        return AppScopedStorage(self, safe_id, granted_capabilities=frozen_caps)

    # ------------------------------------------------------------------
    # Capability enforcement & auditing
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
            reason = f"missing capability {STORAGE_CAPABILITY!r} (no capability gate or grant set configured)"
            self._emit_audit(
                app_id=safe_id,
                operation=operation,
                status="DENIED",
                target=target,
                reason=reason,
            )
            raise StoragePermissionDeniedError(reason, app_id=safe_id, operation=operation)

        if granted_capabilities is not None and STORAGE_CAPABILITY not in granted_capabilities:
            reason = f"missing capability {STORAGE_CAPABILITY!r} in granted capabilities"
            self._emit_audit(
                app_id=safe_id,
                operation=operation,
                status="DENIED",
                target=target,
                reason=reason,
            )
            raise StoragePermissionDeniedError(reason, app_id=safe_id, operation=operation)

        if self._capability_gate is not None:
            allowed = bool(self._capability_gate(safe_id, STORAGE_CAPABILITY))
            if not allowed:
                reason = f"capability gate denied {STORAGE_CAPABILITY!r} for app {safe_id!r}"
                self._emit_audit(
                    app_id=safe_id,
                    operation=operation,
                    status="DENIED",
                    target=target,
                    reason=reason,
                )
                raise StoragePermissionDeniedError(reason, app_id=safe_id, operation=operation)

        return safe_id

    def _emit_audit(
        self,
        *,
        app_id: str,
        operation: str,
        status: StorageStatus,
        target: str | None = None,
        reason: str | None = None,
        extra: Mapping[str, object] | None = None,
    ) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, object] = {
            "ts_ns": time.time_ns(),
            "action": f"storage.{operation}",
            "actor": app_id,
            "app_id": app_id,
            "capability": STORAGE_CAPABILITY,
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
    # Internal locking & SQLite KV helpers
    # ------------------------------------------------------------------

    def _get_app_lock(self, safe_id: str) -> threading.RLock:
        with self._lock:
            lock = self._app_locks.get(safe_id)
            if lock is None:
                lock = threading.RLock()
                self._app_locks[safe_id] = lock
            return lock

    def _ensure_app_root(self, safe_id: str) -> Path:
        root = self.app_root(safe_id)
        root.mkdir(parents=True, exist_ok=True)
        _chmod_private(root, 0o700)
        return root

    def _kv_db_path(self, safe_id: str) -> Path:
        return self.app_root(safe_id) / "kv.sqlite3"

    def _get_kv_connection(self, safe_id: str, *, create: bool) -> sqlite3.Connection | None:
        with self._lock:
            if self._closed:
                raise AppStorageError("AppStorageService is closed")
            existing = self._connections.get(safe_id)
            if existing is not None:
                return existing

            db_path = self._kv_db_path(safe_id)
            if not create and not db_path.exists():
                return None

            self._ensure_app_root(safe_id)
            conn = sqlite3.connect(
                db_path,
                timeout=5.0,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_store (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_ns INTEGER NOT NULL
                )
                """
            )
            _chmod_private(db_path, 0o600)
            self._connections[safe_id] = conn
            return conn

    # ------------------------------------------------------------------
    # Atomic SQLite KV API
    # ------------------------------------------------------------------

    def get(
        self,
        app_id: str,
        key: str,
        default: Any = None,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> Any:
        """Read a JSON value by ``key`` from ``app_id``'s isolated KV store."""
        safe_id = self._require_capability(
            app_id, "get", granted_capabilities=granted_capabilities, target=key if isinstance(key, str) else None
        )
        valid_key = _validate_kv_key(key)
        found, value = self._kv_get_raw(safe_id, valid_key)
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
        """Return ``True`` if ``key`` exists in ``app_id``'s isolated KV store."""
        safe_id = self._require_capability(
            app_id, "exists", granted_capabilities=granted_capabilities, target=key if isinstance(key, str) else None
        )
        valid_key = _validate_kv_key(key)
        found, _ = self._kv_get_raw(safe_id, valid_key)
        self._emit_audit(
            app_id=safe_id,
            operation="exists",
            status="OK",
            target=valid_key,
            extra={"found": found},
        )
        return found

    def _kv_get_raw(self, safe_id: str, valid_key: str) -> tuple[bool, Any]:
        with self._get_app_lock(safe_id):
            conn = self._get_kv_connection(safe_id, create=False)
            if conn is None:
                return False, None
            row = conn.execute(
                "SELECT value_json FROM kv_store WHERE key = ?",
                (valid_key,),
            ).fetchone()
            if row is None:
                return False, None
            return True, json.loads(row[0])

    def set(
        self,
        app_id: str,
        key: str,
        value: Any,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        """Atomically persist a JSON-serializable ``value`` under ``key``."""
        safe_id = self._require_capability(
            app_id, "set", granted_capabilities=granted_capabilities, target=key if isinstance(key, str) else None
        )
        valid_key = _validate_kv_key(key)
        serialized = json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)
        now_ns = time.time_ns()

        with self._get_app_lock(safe_id):
            conn = self._get_kv_connection(safe_id, create=True)
            if conn is None:
                raise AppStorageError("failed to initialize KV store")
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO kv_store (key, value_json, updated_ns)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_ns = excluded.updated_ns
                    """,
                    (valid_key, serialized, now_ns),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        self._emit_audit(
            app_id=safe_id,
            operation="set",
            status="OK",
            target=valid_key,
            extra={"size_bytes": len(serialized.encode("utf-8"))},
        )

    def delete(
        self,
        app_id: str,
        key: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        """Atomically delete ``key``; return ``True`` if a row was removed."""
        safe_id = self._require_capability(
            app_id, "delete", granted_capabilities=granted_capabilities, target=key if isinstance(key, str) else None
        )
        valid_key = _validate_kv_key(key)

        deleted = False
        with self._get_app_lock(safe_id):
            conn = self._get_kv_connection(safe_id, create=False)
            if conn is not None:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cur = conn.execute("DELETE FROM kv_store WHERE key = ?", (valid_key,))
                    deleted = cur.rowcount > 0
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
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
        """List sorted KV keys for ``app_id``, optionally filtered by exact ``prefix``."""
        safe_id = self._require_capability(
            app_id,
            "list_keys",
            granted_capabilities=granted_capabilities,
            target=prefix,
        )
        if prefix is not None:
            if not isinstance(prefix, str):
                raise ValueError("prefix must be a string or None")
            if "\x00" in prefix:
                raise ValueError("prefix must not contain NUL bytes")

        with self._get_app_lock(safe_id):
            conn = self._get_kv_connection(safe_id, create=False)
            if conn is None:
                keys: list[str] = []
            elif prefix:
                rows = conn.execute(
                    "SELECT key FROM kv_store WHERE substr(key, 1, ?) = ? ORDER BY key ASC",
                    (len(prefix), prefix),
                ).fetchall()
                keys = [str(row[0]) for row in rows]
            else:
                rows = conn.execute("SELECT key FROM kv_store ORDER BY key ASC").fetchall()
                keys = [str(row[0]) for row in rows]

        self._emit_audit(
            app_id=safe_id,
            operation="list_keys",
            status="OK",
            target=prefix,
            extra={"count": len(keys)},
        )
        return keys

    # ------------------------------------------------------------------
    # Scoped file operations (canonical path + symlink escape rejection)
    # ------------------------------------------------------------------

    def _files_root(self, safe_id: str, *, create: bool) -> Path:
        root = self.app_root(safe_id)
        files_dir = root / "files"
        if files_dir.is_symlink():
            raise StoragePathEscapeError("app files root must not be a symlink")
        if create:
            self._ensure_app_root(safe_id)
            files_dir.mkdir(parents=True, exist_ok=True)
            _chmod_private(files_dir, 0o700)
        canonical_root = root.resolve(strict=False)
        canonical_files = files_dir.resolve(strict=False)
        if not canonical_files.is_relative_to(canonical_root) or canonical_files == canonical_root:
            raise StoragePathEscapeError("app files root escapes isolated app root")
        return canonical_files

    def _resolve_scoped_path(
        self,
        safe_id: str,
        rel_path: str,
        *,
        allow_root: bool = False,
        create_root: bool = False,
    ) -> tuple[Path, Path]:
        if not isinstance(rel_path, str):
            raise StoragePathEscapeError("file path must be a string")
        if "\x00" in rel_path:
            raise StoragePathEscapeError("file path must not contain NUL bytes")
        if "\\" in rel_path:
            raise StoragePathEscapeError("file path must use POSIX '/' separators without backslashes")
        if rel_path.startswith("/") or PureWindowsPath(rel_path).drive:
            raise StoragePathEscapeError("absolute or drive-qualified paths are forbidden")

        files_root = self._files_root(safe_id, create=create_root)

        if rel_path in ("", ".", "./"):
            if allow_root:
                return files_root, files_root
            raise StoragePathEscapeError("file path must reference a file inside app storage")

        normalized = rel_path.rstrip("/") if allow_root else rel_path
        if not normalized:
            raise StoragePathEscapeError("file path must reference a file inside app storage")
        if not allow_root and rel_path.endswith("/"):
            raise StoragePathEscapeError("file path must not end with '/'")

        parts = normalized.split("/")
        for part in parts:
            if part in ("", ".", ".."):
                raise StoragePathEscapeError(f"path traversal segment rejected: {rel_path!r}")

        current = files_root
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise StoragePathEscapeError(f"symlink escape rejected: {rel_path!r}")
            try:
                resolved_step = current.resolve(strict=False)
            except (RuntimeError, OSError) as exc:
                raise StoragePathEscapeError(f"cannot resolve storage path: {rel_path!r}") from exc

            if not resolved_step.is_relative_to(files_root) or resolved_step == files_root:
                raise StoragePathEscapeError(f"path escapes app storage root: {rel_path!r}")

        try:
            final_resolved = current.resolve(strict=False)
        except (RuntimeError, OSError) as exc:
            raise StoragePathEscapeError(f"cannot resolve storage path: {rel_path!r}") from exc

        if not final_resolved.is_relative_to(files_root) or final_resolved == files_root:
            raise StoragePathEscapeError(f"canonical path escapes app storage root: {rel_path!r}")

        return files_root, current

    def write_file(
        self,
        app_id: str,
        rel_path: str,
        data: bytes | bytearray | memoryview | str,
        *,
        encoding: str = "utf-8",
        granted_capabilities: Collection[str] | None = None,
    ) -> int:
        """Atomically write ``data`` to a scoped file inside ``app_id``'s ``files/`` root."""
        safe_id = self._require_capability(
            app_id,
            "file_write",
            granted_capabilities=granted_capabilities,
            target=rel_path if isinstance(rel_path, str) else None,
        )
        if isinstance(data, str):
            raw = data.encode(encoding)
        elif isinstance(data, (bytes, bytearray, memoryview)):
            raw = bytes(data)
        else:
            raise TypeError("file data must be bytes-like or str")

        with self._get_app_lock(safe_id):
            files_root, target = self._resolve_scoped_path(safe_id, rel_path, create_root=True)
            if target.is_symlink():
                raise StoragePathEscapeError(f"refusing to write through symlink: {rel_path!r}")
            if target.exists() and target.is_dir():
                raise IsADirectoryError(f"target path is a directory: {rel_path!r}")

            parent = target.parent
            parent.mkdir(parents=True, exist_ok=True)
            resolved_parent = parent.resolve(strict=True)
            if not resolved_parent.is_relative_to(files_root):
                raise StoragePathEscapeError(f"parent directory escapes app storage root: {rel_path!r}")

            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=resolved_parent,
                    prefix=".luvatrix-tmp-",
                    delete=False,
                ) as tmp_file:
                    tmp_path = tmp_file.name
                    tmp_file.write(raw)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                _chmod_private(Path(tmp_path), 0o600)
                os.replace(tmp_path, target)
                tmp_path = None
            finally:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        self._emit_audit(
            app_id=safe_id,
            operation="file_write",
            status="OK",
            target=rel_path,
            extra={"bytes_written": len(raw)},
        )
        return len(raw)

    def write_text(
        self,
        app_id: str,
        rel_path: str,
        text: str,
        *,
        encoding: str = "utf-8",
        granted_capabilities: Collection[str] | None = None,
    ) -> int:
        """Atomically write UTF-8 text to a scoped file inside ``app_id``'s ``files/`` root."""
        if not isinstance(text, str):
            raise TypeError("text must be a str")
        return self.write_file(
            app_id,
            rel_path,
            text,
            encoding=encoding,
            granted_capabilities=granted_capabilities,
        )

    def read_file(
        self,
        app_id: str,
        rel_path: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bytes:
        """Read raw bytes from a scoped file inside ``app_id``'s ``files/`` root."""
        safe_id = self._require_capability(
            app_id,
            "file_read",
            granted_capabilities=granted_capabilities,
            target=rel_path if isinstance(rel_path, str) else None,
        )
        with self._get_app_lock(safe_id):
            files_root, target = self._resolve_scoped_path(safe_id, rel_path, create_root=False)
            if not target.exists():
                self._emit_audit(
                    app_id=safe_id,
                    operation="file_read",
                    status="NOT_FOUND",
                    target=rel_path,
                )
                raise FileNotFoundError(rel_path)
            resolved = target.resolve(strict=True)
            if not resolved.is_relative_to(files_root) or resolved == files_root:
                raise StoragePathEscapeError(f"canonical path escapes app storage root: {rel_path!r}")
            if resolved.is_dir():
                raise IsADirectoryError(rel_path)
            content = resolved.read_bytes()

        self._emit_audit(
            app_id=safe_id,
            operation="file_read",
            status="OK",
            target=rel_path,
            extra={"bytes_read": len(content)},
        )
        return content

    def read_text(
        self,
        app_id: str,
        rel_path: str,
        *,
        encoding: str = "utf-8",
        granted_capabilities: Collection[str] | None = None,
    ) -> str:
        """Read decoded text from a scoped file inside ``app_id``'s ``files/`` root."""
        return self.read_file(
            app_id,
            rel_path,
            granted_capabilities=granted_capabilities,
        ).decode(encoding)

    def delete_file(
        self,
        app_id: str,
        rel_path: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> bool:
        """Delete a scoped file; return ``True`` if deleted or ``False`` if absent."""
        safe_id = self._require_capability(
            app_id,
            "file_delete",
            granted_capabilities=granted_capabilities,
            target=rel_path if isinstance(rel_path, str) else None,
        )
        with self._get_app_lock(safe_id):
            _, target = self._resolve_scoped_path(safe_id, rel_path, create_root=False)
            if target.is_symlink():
                raise StoragePathEscapeError(f"refusing to delete symlink: {rel_path!r}")
            if not target.exists():
                deleted = False
            elif target.is_dir():
                raise IsADirectoryError(rel_path)
            else:
                target.unlink()
                deleted = True

        self._emit_audit(
            app_id=safe_id,
            operation="file_delete",
            status="OK",
            target=rel_path,
            extra={"deleted": deleted},
        )
        return deleted

    def list_files(
        self,
        app_id: str,
        prefix: str = "",
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> list[str]:
        """List sorted POSIX relative file paths under ``app_id``'s ``files/`` root."""
        safe_id = self._require_capability(
            app_id,
            "file_list",
            granted_capabilities=granted_capabilities,
            target=prefix if isinstance(prefix, str) else None,
        )
        with self._get_app_lock(safe_id):
            files_root, start_dir = self._resolve_scoped_path(
                safe_id,
                prefix,
                allow_root=True,
                create_root=False,
            )
            results: list[str] = []
            if start_dir.exists() and start_dir.is_dir():
                self._walk_regular_files(files_root, start_dir, results)
            results.sort()

        self._emit_audit(
            app_id=safe_id,
            operation="file_list",
            status="OK",
            target=prefix,
            extra={"count": len(results)},
        )
        return results

    def _walk_regular_files(self, files_root: Path, directory: Path, out: list[str]) -> None:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.is_symlink():
                    continue
                entry_path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    self._walk_regular_files(files_root, entry_path, out)
                elif entry.is_file(follow_symlinks=False):
                    out.append(entry_path.relative_to(files_root).as_posix())

    def clear_app_data(
        self,
        app_id: str,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> None:
        """Delete all persisted KV and file data for ``app_id``."""
        safe_id = self._require_capability(
            app_id,
            "clear_app_data",
            granted_capabilities=granted_capabilities,
        )
        with self._get_app_lock(safe_id):
            self.close_app(safe_id)
            root = self.app_root(safe_id)
            if root.exists():
                shutil.rmtree(root)
        self._emit_audit(
            app_id=safe_id,
            operation="clear_app_data",
            status="OK",
        )

    # ------------------------------------------------------------------
    # Structured RPC dispatch (for Process-Lane IPC v3 wiring in P2-PR7)
    # ------------------------------------------------------------------

    def dispatch(
        self,
        app_id: str,
        op: str,
        params: Mapping[str, Any] | None = None,
        *,
        granted_capabilities: Collection[str] | None = None,
    ) -> StorageResult:
        """Execute a storage RPC operation and return a structured ``StorageResult``.

        Capability denial returns ``StorageResult(status="DENIED", ...)`` rather
        than raising, matching Process-Lane IPC error envelopes.
        """
        args = dict(params) if params is not None else {}
        normalized_op = op[len("storage.") :] if op.startswith("storage.") else op

        try:
            if normalized_op == "get":
                key = args.get("key")
                val = self.get(
                    app_id,
                    key,  # type: ignore[arg-type]
                    default=_MISSING,
                    granted_capabilities=granted_capabilities,
                )
                if val is _MISSING:
                    return StorageResult(status="NOT_FOUND", value=None)
                return StorageResult(status="OK", value=val)

            if normalized_op == "set":
                key = args.get("key")
                if "value" not in args:
                    self._require_capability(
                        app_id,
                        "set",
                        granted_capabilities=granted_capabilities,
                        target=key if isinstance(key, str) else None,
                    )
                    return StorageResult(status="ERROR", error="missing required parameter: 'value'")
                self.set(
                    app_id,
                    key,  # type: ignore[arg-type]
                    args["value"],
                    granted_capabilities=granted_capabilities,
                )
                return StorageResult(status="OK", value={"key": key})

            if normalized_op == "delete":
                key = args.get("key")
                deleted = self.delete(
                    app_id,
                    key,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                return StorageResult(status="OK", value={"deleted": deleted})

            if normalized_op in ("list", "list_keys"):
                prefix = args.get("prefix")
                keys = self.list_keys(
                    app_id,
                    prefix=prefix,
                    granted_capabilities=granted_capabilities,
                )
                return StorageResult(status="OK", value={"keys": keys})

            if normalized_op in ("file_read", "read_file"):
                rel_path = args.get("path")
                encoding = str(args.get("encoding", "base64")).lower()
                raw = self.read_file(
                    app_id,
                    rel_path,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                if encoding == "base64":
                    encoded = base64.b64encode(raw).decode("ascii")
                else:
                    encoded = raw.decode(encoding)
                return StorageResult(
                    status="OK",
                    value={"path": rel_path, "encoding": encoding, "data": encoded},
                )

            if normalized_op in ("file_write", "write_file"):
                rel_path = args.get("path")
                if "data" not in args:
                    self._require_capability(
                        app_id,
                        "file_write",
                        granted_capabilities=granted_capabilities,
                        target=rel_path if isinstance(rel_path, str) else None,
                    )
                    return StorageResult(status="ERROR", error="missing required parameter: 'data'")
                data = args["data"]
                encoding = str(args.get("encoding", "utf-8")).lower()
                if isinstance(data, str) and encoding == "base64":
                    self._require_capability(
                        app_id,
                        "file_write",
                        granted_capabilities=granted_capabilities,
                        target=rel_path if isinstance(rel_path, str) else None,
                    )
                    raw_payload: bytes | str = base64.b64decode(data.encode("ascii"), validate=True)
                else:
                    raw_payload = data
                written = self.write_file(
                    app_id,
                    rel_path,  # type: ignore[arg-type]
                    raw_payload,
                    encoding=encoding if encoding != "base64" else "utf-8",
                    granted_capabilities=granted_capabilities,
                )
                return StorageResult(
                    status="OK",
                    value={"path": rel_path, "bytes_written": written},
                )

            if normalized_op in ("file_delete", "delete_file"):
                rel_path = args.get("path")
                deleted = self.delete_file(
                    app_id,
                    rel_path,  # type: ignore[arg-type]
                    granted_capabilities=granted_capabilities,
                )
                return StorageResult(status="OK", value={"deleted": deleted})

            if normalized_op in ("file_list", "list_files"):
                prefix = str(args.get("prefix", ""))
                files = self.list_files(
                    app_id,
                    prefix=prefix,
                    granted_capabilities=granted_capabilities,
                )
                return StorageResult(status="OK", value={"files": files})

            return StorageResult(status="ERROR", error=f"unknown storage operation: {op!r}")

        except StoragePermissionDeniedError as exc:
            return exc.to_result()
        except FileNotFoundError as exc:
            return StorageResult(status="NOT_FOUND", value=None, error=str(exc))
        except (AppStorageError, ValueError, TypeError, OSError) as exc:
            return StorageResult(status="ERROR", value=None, error=str(exc))


class AppScopedStorage:
    """App-bound view over ``AppStorageService`` suitable for ``AppContext``."""

    def __init__(
        self,
        service: AppStorageService,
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
    def root(self) -> Path:
        return self._service.app_root(self._app_id)

    def get(self, key: str, default: Any = None) -> Any:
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

    def set(self, key: str, value: Any) -> None:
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

    def read_file(self, rel_path: str) -> bytes:
        return self._service.read_file(
            self._app_id,
            rel_path,
            granted_capabilities=self._granted_capabilities,
        )

    def read_text(self, rel_path: str, *, encoding: str = "utf-8") -> str:
        return self._service.read_text(
            self._app_id,
            rel_path,
            encoding=encoding,
            granted_capabilities=self._granted_capabilities,
        )

    def write_file(
        self,
        rel_path: str,
        data: bytes | bytearray | memoryview | str,
        *,
        encoding: str = "utf-8",
    ) -> int:
        return self._service.write_file(
            self._app_id,
            rel_path,
            data,
            encoding=encoding,
            granted_capabilities=self._granted_capabilities,
        )

    def write_text(self, rel_path: str, text: str, *, encoding: str = "utf-8") -> int:
        return self._service.write_text(
            self._app_id,
            rel_path,
            text,
            encoding=encoding,
            granted_capabilities=self._granted_capabilities,
        )

    def delete_file(self, rel_path: str) -> bool:
        return self._service.delete_file(
            self._app_id,
            rel_path,
            granted_capabilities=self._granted_capabilities,
        )

    def list_files(self, prefix: str = "") -> list[str]:
        return self._service.list_files(
            self._app_id,
            prefix=prefix,
            granted_capabilities=self._granted_capabilities,
        )

    def dispatch(self, op: str, params: Mapping[str, Any] | None = None) -> StorageResult:
        return self._service.dispatch(
            self._app_id,
            op,
            params,
            granted_capabilities=self._granted_capabilities,
        )


__all__ = [
    "AuditCallback",
    "AppScopedStorage",
    "AppStorageError",
    "AppStorageService",
    "CapabilityGate",
    "InvalidAppIdError",
    "STORAGE_CAPABILITY",
    "StoragePathEscapeError",
    "StoragePermissionDeniedError",
    "StorageResult",
    "StorageStatus",
    "app_storage_dir_name",
    "default_storage_base_dir",
    "sanitize_app_id",
]
