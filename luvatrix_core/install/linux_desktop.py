"""Linux XDG ``.desktop`` installer, DBus desktop hooks, and ``libsecret`` secrets backend.

Strictly stdlib-only with zero eager DBus, GTK, Keychain, macOS, or ``torch`` imports.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
# subprocess is invoked strictly with shell=False and explicit argv lists.
import subprocess  # nosec B404
import sys
import tempfile
import threading
import time
from typing import Any, Literal

from luvatrix_core.core.app_storage import (
    InvalidAppIdError,
    app_storage_dir_name,
    sanitize_app_id,
)

# ---------------------------------------------------------------------------
# Constants & Errors
# ---------------------------------------------------------------------------

DESKTOP_ENTRY_PREFIX = "luvatrix-"
KEYCHAIN_SERVICE_PREFIX = "com.luvatrix.app."

CAPABILITY_DESKTOP_NOTIFICATIONS = "desktop.notifications"
CAPABILITY_DESKTOP_TRAY = "desktop.tray"

DBUS_NOTIFICATIONS_BUS = "org.freedesktop.Notifications"
DBUS_NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"
DBUS_NOTIFICATIONS_INTERFACE = "org.freedesktop.Notifications"

DBUS_SNI_WATCHER_BUS = "org.kde.StatusNotifierWatcher"
DBUS_SNI_WATCHER_PATH = "/StatusNotifierWatcher"
DBUS_SNI_WATCHER_INTERFACE = "org.kde.StatusNotifierWatcher"

DesktopHookStatus = Literal["OK", "DENIED", "UNAVAILABLE", "ERROR"]
CapabilityCheck = Callable[[str], bool]
AuditLogger = Callable[[dict[str, object]], None]

_MAX_DESKTOP_ID_LEN = 128
_MAX_SECRET_KEY_LEN = 1024
_DESKTOP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_DESKTOP_EXEC_RESERVED_CHARS = frozenset(" \t\"'\\><~|&;$*?()#`=")
_GDBUS_UINT32_RE = re.compile(r"\(uint32\s+(\d+),?\)")
_DBUS_SEND_UINT32_RE = re.compile(r"uint32\s+(\d+)")
_SAFE_ICON_EXTENSIONS = frozenset({".png", ".svg", ".xpm", ".ico"})


class LinuxDesktopError(ValueError):
    """Raised when Linux ``.desktop`` entry generation, validation, or install fails."""


class LibsecretError(RuntimeError):
    """Base error for Linux Secret Service / ``secret-tool`` failures (never leaks secret values)."""


class LibsecretUnavailableError(LibsecretError):
    """Raised when Linux Secret Service / ``secret-tool`` or DBus session bus is unavailable."""


# ---------------------------------------------------------------------------
# Part 1: XDG .desktop Installer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LinuxDesktopInstallResult:
    """Structured metadata returned by ``install_linux_desktop_entry``."""

    app_id: str
    desktop_id: str
    desktop_file_path: Path
    icon_path: Path | None
    exec_line: str
    startup_wm_class: str
    categories: tuple[str, ...]


def _resolve_xdg_data_home(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    environ = os.environ if env is None else env
    raw = str(environ.get("XDG_DATA_HOME", "")).strip()
    if raw and os.path.isabs(raw):
        return Path(raw)
    home_dir = Path(home) if home is not None else Path.home()
    return home_dir / ".local" / "share"


def default_linux_applications_dir(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return ``$XDG_DATA_HOME/applications`` (or ``~/.local/share/applications``)."""
    return _resolve_xdg_data_home(env=env, home=home) / "applications"


def default_linux_icons_dir(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    theme: str | None = None,
    size: str | None = None,
) -> Path:
    """Return ``$XDG_DATA_HOME/icons`` (or ``~/.local/share/icons``), optionally under theme/size."""
    base = _resolve_xdg_data_home(env=env, home=home) / "icons"
    if theme and size:
        return base / theme / size / "apps"
    return base


def _reject_control_chars(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise LinuxDesktopError(f"{field_name} must be a string")
    if "\x00" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise LinuxDesktopError(f"{field_name} must not contain control characters or newlines")
    return value


def sanitize_desktop_id(app_id: str) -> str:
    """Validate and normalize ``app_id`` into a safe lowercase XDG desktop identifier."""
    if not isinstance(app_id, str):
        raise LinuxDesktopError("app_id must be a string")
    _reject_control_chars(app_id, "app_id")
    stripped = app_id.strip()
    if not stripped:
        raise LinuxDesktopError("app_id must be non-empty")
    if "/" in stripped or "\\" in stripped or ".." in stripped:
        raise LinuxDesktopError(f"app_id contains forbidden path traversal characters: {app_id!r}")

    lowered = stripped.lower()
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", lowered)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip(".-")
    if not cleaned or ".." in cleaned:
        raise LinuxDesktopError(f"app_id produces an invalid desktop identifier: {app_id!r}")

    if len(cleaned) > _MAX_DESKTOP_ID_LEN:
        digest = hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:12]
        max_prefix = _MAX_DESKTOP_ID_LEN - 1 - len(digest)
        prefix = cleaned[: max(1, max_prefix)].rstrip(".-") or "app"
        cleaned = f"{prefix}-{digest}"

    if not _DESKTOP_ID_RE.fullmatch(cleaned) or len(cleaned) > _MAX_DESKTOP_ID_LEN:
        raise LinuxDesktopError(f"failed to sanitize desktop identifier from {app_id!r}")
    return cleaned


def escape_desktop_exec_arg(arg: str) -> str:
    """Escape one argument for a FreeDesktop ``.desktop`` ``Exec=`` entry.

    Rejects NUL bytes, newlines, and ASCII control characters with ``LinuxDesktopError``.
    Escapes ``%`` to ``%%`` to prevent field-code injection, and quotes/escapes reserved
    characters per the FreeDesktop Desktop Entry Specification.
    """
    _reject_control_chars(arg, "exec argument")
    escaped_pct = arg.replace("%", "%%")
    needs_quote = (escaped_pct == "") or any(ch in _DESKTOP_EXEC_RESERVED_CHARS for ch in escaped_pct)
    if not needs_quote:
        return escaped_pct

    # Inside Exec double quotes: backslash, double-quote, backtick, and dollar are escaped.
    # Because .desktop string values undergo general backslash unescaping before Exec parsing,
    # a single Exec backslash is encoded as '\\' in the raw key value.
    out_chars: list[str] = ['"']
    for ch in escaped_pct:
        if ch == "\\":
            out_chars.append("\\\\\\\\")
        elif ch in ('"', "`", "$"):
            out_chars.append(f"\\{ch}")
        else:
            out_chars.append(ch)
    out_chars.append('"')
    return "".join(out_chars)


def _validate_desktop_scalar(value: str, field_name: str, *, allow_empty: bool = False) -> str:
    _reject_control_chars(value, field_name)
    stripped = value.strip()
    if not allow_empty and not stripped:
        raise LinuxDesktopError(f"{field_name} must be non-empty")
    return stripped


def _validate_abs_runtime_path(runtime_executable: str | Path) -> str:
    raw = str(runtime_executable)
    _reject_control_chars(raw, "runtime_executable")
    if not raw.startswith("/"):
        raise LinuxDesktopError(f"runtime_executable must be an absolute POSIX path: {raw!r}")
    if ".." in [seg for seg in raw.split("/") if seg]:
        raise LinuxDesktopError(f"runtime_executable must not contain '..': {raw!r}")
    return raw


def _resolve_default_runtime() -> tuple[str, tuple[str, ...]]:
    venv_cli = Path(sys.executable).resolve().parent / "luvatrix"
    if venv_cli.is_file() and os.access(venv_cli, os.X_OK):
        return str(venv_cli), ()
    path_cli = shutil.which("luvatrix")
    if path_cli:
        return str(Path(path_cli).resolve()), ()
    repo_main = Path(__file__).resolve().parents[2] / "main.py"
    if repo_main.is_file():
        return str(Path(sys.executable).resolve()), (str(repo_main),)
    return str(Path(sys.executable).resolve()), ("-m", "main")


def _resolve_safe_icon_path(app_dir: Path, icon_rel_path: str) -> Path:
    _reject_control_chars(icon_rel_path, "icon_rel_path")
    if not icon_rel_path.strip():
        raise LinuxDesktopError("icon_rel_path must be non-empty")
    if icon_rel_path == "~" or icon_rel_path.startswith(("~/", "~\\")):
        raise LinuxDesktopError(f"icon path must be relative inside app_dir: {icon_rel_path!r}")
    if (
        icon_rel_path.startswith(("/", "\\"))
        or Path(icon_rel_path).is_absolute()
        or PurePosixPath(icon_rel_path).is_absolute()
        or PureWindowsPath(icon_rel_path).is_absolute()
        or bool(_WINDOWS_DRIVE_RE.match(icon_rel_path))
    ):
        raise LinuxDesktopError(f"absolute icon path is not allowed: {icon_rel_path!r}")

    segments = [seg for seg in re.split(r"[\\/]+", icon_rel_path) if seg]
    if not segments or ".." in segments or all(seg == "." for seg in segments):
        raise LinuxDesktopError(f"icon path escapes app_dir: {icon_rel_path!r}")

    resolved_root = app_dir.resolve(strict=True)
    current = resolved_root
    for segment in segments:
        if segment == ".":
            continue
        current = current / segment
        if current.is_symlink():
            target = current.resolve(strict=False)
            if not target.is_relative_to(resolved_root):
                raise LinuxDesktopError(f"icon symlink escapes app directory: {icon_rel_path!r}")

    candidate = resolved_root.joinpath(*segments)
    resolved_candidate = candidate.resolve(strict=False)
    if not resolved_candidate.is_relative_to(resolved_root) or resolved_candidate == resolved_root:
        raise LinuxDesktopError(f"icon path escapes app directory: {icon_rel_path!r}")
    return resolved_candidate


def _atomic_write_bytes(dest_path: Path, data: bytes, *, mode: int = 0o644) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=dest_path.parent,
        prefix=".luvatrix-desktop-",
        suffix=".tmp",
    )
    fd_owned = True
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            fd_owned = False
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, dest_path)
        if os.name == "posix":
            os.chmod(dest_path, mode)
    finally:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def build_desktop_entry(
    *,
    app_id: str,
    display_name: str,
    runtime_executable: str | Path,
    runtime_args: Sequence[str] = (),
    extra_args: Sequence[str] = (),
    categories: Sequence[str] = ("Utility",),
    comment: str | None = None,
    icon: str | Path | None = None,
    startup_wm_class: str | None = None,
    url_schemes: Sequence[str] = (),
    no_display: bool = False,
    content_hash: str | None = None,
) -> str:
    """Format a safe FreeDesktop ``[Desktop Entry]`` file string.

    Rejects newlines, control characters, and traversal in every field so key or
    ``Exec=`` command injection is impossible.
    """
    try:
        validated_app_id = sanitize_app_id(app_id)
    except InvalidAppIdError as exc:
        raise LinuxDesktopError(str(exc)) from exc
    sanitized_id = sanitize_desktop_id(validated_app_id)
    desktop_id = f"{DESKTOP_ENTRY_PREFIX}{sanitized_id}"

    safe_name = _validate_desktop_scalar(display_name, "display_name")
    safe_runtime = _validate_abs_runtime_path(runtime_executable)
    wm_class = (
        _validate_desktop_scalar(startup_wm_class, "startup_wm_class")
        if startup_wm_class is not None
        else desktop_id
    )

    cleaned_categories: list[str] = []
    for raw_cat in categories:
        cat = _validate_desktop_scalar(raw_cat, "category")
        if ";" in cat:
            raise LinuxDesktopError(f"category must not contain ';': {raw_cat!r}")
        if cat not in cleaned_categories:
            cleaned_categories.append(cat)
    if not cleaned_categories:
        cleaned_categories = ["Utility"]

    exec_tokens = [
        safe_runtime,
        *runtime_args,
        "run-app",
        "--installed",
        validated_app_id,
        *extra_args,
    ]
    exec_line = " ".join(escape_desktop_exec_arg(tok) for tok in exec_tokens)

    lines: list[str] = [
        "[Desktop Entry]",
        "Version=1.0",
        "Type=Application",
        f"Name={safe_name}",
    ]
    if comment is not None:
        safe_comment = _validate_desktop_scalar(comment, "comment", allow_empty=True)
        if safe_comment:
            lines.append(f"Comment={safe_comment}")

    lines.append(f"Exec={exec_line}")

    if icon is not None:
        safe_icon = _validate_desktop_scalar(str(icon), "icon")
        lines.append(f"Icon={safe_icon}")

    lines.extend(
        [
            "Terminal=false",
            f"StartupWMClass={wm_class}",
            f"Categories={';'.join(cleaned_categories)};",
        ]
    )

    if no_display:
        lines.append("NoDisplay=true")

    mime_types: list[str] = []
    for raw_scheme in url_schemes:
        scheme = _validate_desktop_scalar(raw_scheme, "url_scheme")
        if not _URL_SCHEME_RE.fullmatch(scheme):
            raise LinuxDesktopError(f"invalid URL scheme: {raw_scheme!r}")
        mime_types.append(f"x-scheme-handler/{scheme.lower()}")
    if mime_types:
        lines.append(f"MimeType={';'.join(mime_types)};")

    lines.append(f"X-Luvatrix-App-ID={validated_app_id}")
    if content_hash is not None:
        safe_hash = _validate_desktop_scalar(content_hash, "content_hash")
        lines.append(f"X-Luvatrix-Content-Hash={safe_hash}")

    return "\n".join(lines) + "\n"


def _extract_manifest_fields(manifest: Any, record: Any = None) -> dict[str, Any]:
    install = getattr(manifest, "install", None)
    record_cfg = getattr(record, "install_config", None)
    if not isinstance(record_cfg, Mapping):
        record_cfg = {}

    display_name = (
        getattr(install, "display_name", None)
        or getattr(manifest, "display_title", None)
        or record_cfg.get("display_name")
        or getattr(manifest, "app_id", None)
    )
    categories = getattr(install, "categories", None) or record_cfg.get("categories") or ("Utility",)
    icon = getattr(install, "icon", None) or getattr(manifest, "display_icon", None) or record_cfg.get("icon")
    url_schemes = getattr(install, "url_schemes", None)
    if url_schemes is None:
        url_schemes = record_cfg.get("url_schemes", ())
    return {
        "app_id": getattr(manifest, "app_id", None),
        "display_name": display_name,
        "categories": tuple(categories),
        "icon": icon,
        "url_schemes": tuple(url_schemes or ()),
        "content_hash": getattr(record, "content_hash", None),
    }


def install_linux_desktop_entry(
    manifest: Any = None,
    record: Any = None,
    *,
    app_id: str | None = None,
    display_name: str | None = None,
    runtime_executable: str | Path | None = None,
    runtime_args: Sequence[str] = (),
    extra_args: Sequence[str] = (),
    applications_dir: str | Path | None = None,
    icons_dir: str | Path | None = None,
    app_dir: str | Path | None = None,
    icon_rel_path: str | None = None,
    icon_name: str | None = None,
    categories: Sequence[str] | None = None,
    comment: str | None = None,
    startup_wm_class: str | None = None,
    url_schemes: Sequence[str] | None = None,
    no_display: bool = False,
    content_hash: str | None = None,
) -> LinuxDesktopInstallResult:
    """Atomically install ``luvatrix-<sanitized-id>.desktop`` (and optional icon) into XDG dirs."""
    extracted = _extract_manifest_fields(manifest, record) if manifest is not None else {}

    resolved_app_id = app_id if app_id is not None else extracted.get("app_id")
    if not isinstance(resolved_app_id, str) or not resolved_app_id.strip():
        raise LinuxDesktopError("app_id must be provided either directly or via manifest")
    try:
        validated_app_id = sanitize_app_id(resolved_app_id)
    except InvalidAppIdError as exc:
        raise LinuxDesktopError(str(exc)) from exc

    sanitized_id = sanitize_desktop_id(validated_app_id)
    desktop_id = f"{DESKTOP_ENTRY_PREFIX}{sanitized_id}"

    resolved_display_name = (
        display_name
        if display_name is not None
        else (extracted.get("display_name") or validated_app_id)
    )
    resolved_categories = tuple(
        categories if categories is not None else extracted.get("categories", ("Utility",))
    )
    resolved_url_schemes = tuple(
        url_schemes if url_schemes is not None else extracted.get("url_schemes", ())
    )
    resolved_content_hash = (
        content_hash if content_hash is not None else extracted.get("content_hash")
    )

    if runtime_executable is None:
        resolved_runtime_exe, default_runtime_args = _resolve_default_runtime()
        resolved_runtime_args = tuple(runtime_args) if runtime_args else default_runtime_args
    else:
        resolved_runtime_exe = _validate_abs_runtime_path(runtime_executable)
        resolved_runtime_args = tuple(runtime_args)

    apps_dir = (
        Path(applications_dir).resolve(strict=False)
        if applications_dir is not None
        else default_linux_applications_dir().resolve(strict=False)
    )
    desktop_file_path = apps_dir / f"{desktop_id}.desktop"
    if desktop_file_path.is_symlink():
        raise LinuxDesktopError(f"refusing to overwrite symlink desktop entry: {desktop_file_path}")
    if desktop_file_path.resolve(strict=False).parent != apps_dir:
        raise LinuxDesktopError(f"desktop entry path escapes applications_dir: {desktop_file_path}")

    # Optional icon installation (strictly validated against path traversal / symlink escapes).
    effective_app_dir: Path | None = None
    if app_dir is not None:
        effective_app_dir = Path(app_dir)
    elif record is not None:
        rec_dir = getattr(record, "effective_app_dir", None) or getattr(record, "app_dir", None)
        if rec_dir is not None:
            effective_app_dir = Path(rec_dir)

    effective_icon_rel = icon_rel_path if icon_rel_path is not None else extracted.get("icon")
    installed_icon_path: Path | None = None
    desktop_icon_value: str | None = icon_name

    if effective_icon_rel is not None:
        if effective_app_dir is None or not effective_app_dir.is_dir():
            # Still validate lexical safety even if app_dir is unavailable.
            _reject_control_chars(str(effective_icon_rel), "icon_rel_path")
            if (
                str(effective_icon_rel).startswith(("/", "\\", "~"))
                or ".." in re.split(r"[\\/]+", str(effective_icon_rel))
                or bool(_WINDOWS_DRIVE_RE.match(str(effective_icon_rel)))
            ):
                raise LinuxDesktopError(f"invalid icon_rel_path: {effective_icon_rel!r}")
        else:
            src_icon = _resolve_safe_icon_path(effective_app_dir, str(effective_icon_rel))
            if src_icon.exists():
                if not src_icon.is_file():
                    raise LinuxDesktopError(f"icon path is not a regular file: {effective_icon_rel!r}")
                ext = src_icon.suffix.lower()
                if ext not in _SAFE_ICON_EXTENSIONS:
                    ext = ".png"
                target_icons_dir = (
                    Path(icons_dir).resolve(strict=False)
                    if icons_dir is not None
                    else default_linux_icons_dir().resolve(strict=False)
                )
                dest_icon = target_icons_dir / f"{desktop_id}{ext}"
                if dest_icon.is_symlink():
                    raise LinuxDesktopError(f"refusing to overwrite symlink icon path: {dest_icon}")
                if dest_icon.resolve(strict=False).parent != target_icons_dir:
                    raise LinuxDesktopError(f"icon destination escapes icons_dir: {dest_icon}")
                _atomic_write_bytes(dest_icon, src_icon.read_bytes(), mode=0o644)
                installed_icon_path = dest_icon
                desktop_icon_value = str(dest_icon)

    wm_class = startup_wm_class if startup_wm_class is not None else desktop_id
    entry_text = build_desktop_entry(
        app_id=validated_app_id,
        display_name=str(resolved_display_name),
        runtime_executable=resolved_runtime_exe,
        runtime_args=resolved_runtime_args,
        extra_args=extra_args,
        categories=resolved_categories,
        comment=comment,
        icon=desktop_icon_value,
        startup_wm_class=wm_class,
        url_schemes=resolved_url_schemes,
        no_display=no_display,
        content_hash=resolved_content_hash,
    )

    _atomic_write_bytes(desktop_file_path, entry_text.encode("utf-8"), mode=0o644)

    exec_line = ""
    for line in entry_text.splitlines():
        if line.startswith("Exec="):
            exec_line = line[len("Exec=") :]
            break

    return LinuxDesktopInstallResult(
        app_id=validated_app_id,
        desktop_id=desktop_id,
        desktop_file_path=desktop_file_path,
        icon_path=installed_icon_path,
        exec_line=exec_line,
        startup_wm_class=wm_class,
        categories=tuple(resolved_categories) if resolved_categories else ("Utility",),
    )


def remove_linux_desktop_entry(
    app_id_or_path: str | Path,
    *,
    applications_dir: str | Path | None = None,
    icons_dir: str | Path | None = None,
    missing_ok: bool = True,
) -> bool:
    """Safely remove a ``luvatrix-<sanitized-id>.desktop`` file (and owned icon if ``icons_dir`` given)."""
    apps_dir = (
        Path(applications_dir).resolve(strict=False)
        if applications_dir is not None
        else default_linux_applications_dir().resolve(strict=False)
    )

    desktop_id: str | None = None
    if isinstance(app_id_or_path, Path) or (
        isinstance(app_id_or_path, str) and app_id_or_path.endswith(".desktop")
    ):
        raw_path = Path(app_id_or_path)
        if ".." in raw_path.parts:
            raise LinuxDesktopError(f"desktop_file_path must not contain '..': {app_id_or_path}")
        if raw_path.suffix != ".desktop":
            raise LinuxDesktopError(f"refusing to remove non-.desktop file: {app_id_or_path}")
        target_path = raw_path if raw_path.is_absolute() else (apps_dir / raw_path)
        desktop_id = target_path.stem
    else:
        sanitized_id = sanitize_desktop_id(str(app_id_or_path))
        desktop_id = f"{DESKTOP_ENTRY_PREFIX}{sanitized_id}"
        target_path = apps_dir / f"{desktop_id}.desktop"

    if target_path.is_symlink():
        raise LinuxDesktopError(f"refusing to remove symlink desktop entry: {target_path}")
    resolved_target = target_path.resolve(strict=False)
    if applications_dir is not None or not (
        isinstance(app_id_or_path, Path) and app_id_or_path.is_absolute()
    ):
        if resolved_target.parent != apps_dir:
            raise LinuxDesktopError(f"desktop entry path escapes applications_dir: {target_path}")

    removed = False
    if target_path.exists():
        if not target_path.is_file():
            raise LinuxDesktopError(f"desktop entry target is not a regular file: {target_path}")
        target_path.unlink()
        removed = True
    elif not missing_ok:
        raise FileNotFoundError(f"Linux desktop entry not found: {target_path}")

    if icons_dir is not None and desktop_id is not None and desktop_id.startswith(DESKTOP_ENTRY_PREFIX):
        resolved_icons = Path(icons_dir).resolve(strict=False)
        for ext in sorted(_SAFE_ICON_EXTENSIONS):
            icon_candidate = resolved_icons / f"{desktop_id}{ext}"
            if icon_candidate.is_symlink():
                continue
            if icon_candidate.is_file() and icon_candidate.resolve(strict=False).parent == resolved_icons:
                icon_candidate.unlink()

    return removed


# ---------------------------------------------------------------------------
# Part 2: Platform-Neutral Linux DBus Notifications & StatusNotifier Tray Hooks
# ---------------------------------------------------------------------------


def _normalize_capability_checker(
    granted_capabilities: Iterable[str] | CapabilityCheck | None,
) -> CapabilityCheck:
    if granted_capabilities is None:
        return lambda _cap: False
    if callable(granted_capabilities):
        return granted_capabilities
    granted_set = frozenset(str(cap) for cap in granted_capabilities)
    return lambda cap: cap in granted_set


def _has_dbus_session_bus(env: Mapping[str, str], *, platform_name: str) -> bool:
    if str(env.get("DBUS_SESSION_BUS_ADDRESS", "")).strip():
        return True
    if platform_name == "linux" and hasattr(os, "getuid"):
        runtime_dir = str(env.get("XDG_RUNTIME_DIR", "")).strip()
        if runtime_dir and (Path(runtime_dir) / "bus").exists():
            return True
    return False


@dataclass(frozen=True)
class DBusCallRequest:
    """Platform-neutral representation of a DBus session-bus method call."""

    bus_name: str
    object_path: str
    interface: str
    method: str
    args: tuple[Any, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DBusCallResponse:
    """Outcome of executing a ``DBusCallRequest`` over a DBus transport."""

    ok: bool
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""
    value: Any = None
    error: str | None = None


DBusTransport = Callable[[DBusCallRequest], DBusCallResponse]


@dataclass(frozen=True)
class LinuxDesktopHookResult:
    """Shared result envelope matching ``DesktopHookResult`` semantics."""

    status: DesktopHookStatus
    backend: str = "linux_dbus"
    reason: str | None = None
    data: dict[str, object] = field(default_factory=dict)
    ts_ns: int = field(default_factory=time.time_ns)

    @property
    def ok(self) -> bool:
        return self.status == "OK"

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "backend": self.backend,
            "reason": self.reason,
            "data": dict(self.data),
            "ts_ns": self.ts_ns,
        }


@dataclass(frozen=True)
class LinuxDesktopEvent:
    """Host-to-app Linux desktop event record."""

    event_type: str
    ts_ns: int = field(default_factory=time.time_ns)
    payload: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "event_type": self.event_type,
            "ts_ns": self.ts_ns,
            "payload": dict(self.payload),
        }


def _escape_gvariant_string(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _parse_dbus_uint32(output: str) -> int | None:
    match = _GDBUS_UINT32_RE.search(output)
    if match is not None:
        return int(match.group(1))
    match_send = _DBUS_SEND_UINT32_RE.search(output)
    if match_send is not None:
        return int(match_send.group(1))
    return None


class LinuxDesktopHooks:
    """Capability-gated Linux DBus notifications & StatusNotifier tray hook abstraction.

    Supports an injectable ``transport`` callable for deterministic offline CI and
    degrades cleanly to ``status="UNAVAILABLE"`` when DBus tools or session bus are
    absent. Never invokes ``shell=True``.
    """

    def __init__(
        self,
        *,
        app_id: str = "luvatrix",
        capability_checker: Iterable[str] | CapabilityCheck | None = None,
        transport: DBusTransport | None = None,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] = shutil.which,
        audit_logger: AuditLogger | None = None,
        platform_name: str | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        self._app_id = str(app_id).strip() or "luvatrix"
        self._check_cap = _normalize_capability_checker(capability_checker)
        self._transport = transport
        self._env = env
        self._which = which
        self._audit_logger = audit_logger
        self._platform_name = platform_name
        self._timeout_s = max(0.1, float(timeout_s))
        self._lock = threading.RLock()
        self._events: list[LinuxDesktopEvent] = []
        self._tray_state: dict[str, Any] | None = None

    @property
    def tray_state(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._tray_state) if self._tray_state is not None else None

    def _effective_platform(self) -> str:
        raw = (self._platform_name if self._platform_name is not None else sys.platform).lower()
        return "linux" if raw.startswith("linux") else raw

    def _effective_env(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    def _locate_dbus_tool(self) -> tuple[str, str] | None:
        for tool in ("gdbus", "dbus-send"):
            located = self._which(tool)
            if located:
                return tool, located
        return None

    def is_available(self) -> bool:
        """Return True when an injected DBus transport or Linux session DBus CLI is available."""
        if self._transport is not None:
            return True
        plat = self._effective_platform()
        if plat != "linux":
            return False
        if not _has_dbus_session_bus(self._effective_env(), platform_name=plat):
            return False
        return self._locate_dbus_tool() is not None

    def _emit_audit(self, action: str, capability: str, status: DesktopHookStatus, **fields: object) -> None:
        if self._audit_logger is None:
            return
        entry: dict[str, object] = {
            "ts_ns": time.time_ns(),
            "action": action,
            "actor": self._app_id,
            "app_id": self._app_id,
            "capability": capability,
            "status": status,
        }
        entry.update(fields)
        self._audit_logger(entry)

    def _invoke_subprocess_dbus(self, request: DBusCallRequest) -> DBusCallResponse:
        located = self._locate_dbus_tool()
        if located is None:
            return DBusCallResponse(ok=False, returncode=127, error="no DBus CLI tool (gdbus/dbus-send) found")
        tool_name, tool_path = located

        if tool_name == "gdbus":
            argv = [
                tool_path,
                "call",
                "--session",
                "--dest",
                request.bus_name,
                "--object-path",
                request.object_path,
                "--method",
                f"{request.interface}.{request.method}",
            ]
            if request.interface == DBUS_NOTIFICATIONS_INTERFACE and request.method == "Notify":
                app_name, replaces_id, icon, summary, body, _actions, urgency_byte, timeout_ms = request.args
                argv.extend(
                    [
                        _escape_gvariant_string(str(app_name)),
                        f"uint32 {int(replaces_id)}",
                        _escape_gvariant_string(str(icon)),
                        _escape_gvariant_string(str(summary)),
                        _escape_gvariant_string(str(body)),
                        "@as []",
                        f"{{'urgency': <byte {int(urgency_byte)}>}}",
                        f"int32 {int(timeout_ms)}",
                    ]
                )
            elif request.interface == DBUS_NOTIFICATIONS_INTERFACE and request.method == "CloseNotification":
                argv.append(f"uint32 {int(request.args[0])}")
            elif request.interface == DBUS_SNI_WATCHER_INTERFACE and request.method == "RegisterStatusNotifierItem":
                argv.append(_escape_gvariant_string(str(request.args[0])))
        else:
            argv = [
                tool_path,
                "--session",
                "--print-reply",
                f"--dest={request.bus_name}",
                request.object_path,
                f"{request.interface}.{request.method}",
            ]
            if request.interface == DBUS_NOTIFICATIONS_INTERFACE and request.method == "Notify":
                app_name, replaces_id, icon, summary, body, _actions, _urgency_byte, timeout_ms = request.args
                argv.extend(
                    [
                        f"string:{app_name}",
                        f"uint32:{int(replaces_id)}",
                        f"string:{icon}",
                        f"string:{summary}",
                        f"string:{body}",
                        "array:string:",
                        "dict:string:string:",
                        f"int32:{int(timeout_ms)}",
                    ]
                )
            elif request.interface == DBUS_NOTIFICATIONS_INTERFACE and request.method == "CloseNotification":
                argv.append(f"uint32:{int(request.args[0])}")
            elif request.interface == DBUS_SNI_WATCHER_INTERFACE and request.method == "RegisterStatusNotifierItem":
                argv.append(f"string:{request.args[0]}")

        try:
            # Explicit argv list with shell=False to validated gdbus/dbus-send binary.
            proc = subprocess.run(  # nosec B603
                argv,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                timeout=self._timeout_s,
                env=dict(self._effective_env()),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DBusCallResponse(ok=False, returncode=-1, error=str(exc))

        if proc.returncode != 0:
            return DBusCallResponse(
                ok=False,
                returncode=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                error=proc.stderr.strip() or f"{tool_name} exited with code {proc.returncode}",
            )
        parsed_val = _parse_dbus_uint32(proc.stdout) if request.method == "Notify" else None
        return DBusCallResponse(
            ok=True,
            returncode=0,
            stdout=proc.stdout,
            stderr=proc.stderr,
            value=parsed_val,
        )

    def _call_dbus(self, request: DBusCallRequest) -> DBusCallResponse:
        if self._transport is not None:
            return self._transport(request)
        return self._invoke_subprocess_dbus(request)

    def send_notification(
        self,
        title: str,
        body: str = "",
        *,
        app_name: str | None = None,
        replaces_id: int = 0,
        icon: str = "",
        timeout_ms: int = -1,
        urgency: Literal["low", "normal", "critical"] = "normal",
        notification_id: str | None = None,
    ) -> LinuxDesktopHookResult:
        """Dispatch a desktop notification via ``org.freedesktop.Notifications.Notify``."""
        if not isinstance(title, str) or not title.strip() or "\x00" in title:
            raise ValueError("notification title must be a non-empty string without NUL bytes")
        if not isinstance(body, str) or "\x00" in body:
            raise ValueError("notification body must be a string without NUL bytes")
        urgency_map = {"low": 0, "normal": 1, "critical": 2}
        if urgency not in urgency_map:
            raise ValueError(f"unsupported notification urgency: {urgency!r}")

        if not self._check_cap(CAPABILITY_DESKTOP_NOTIFICATIONS):
            reason = f"missing capability: {CAPABILITY_DESKTOP_NOTIFICATIONS}"
            self._emit_audit("desktop.notifications.send", CAPABILITY_DESKTOP_NOTIFICATIONS, "DENIED", reason=reason)
            return LinuxDesktopHookResult(status="DENIED", backend="linux_dbus", reason=reason)

        if not self.is_available():
            reason = "Linux DBus notification service unavailable (missing session bus or gdbus/dbus-send)"
            self._emit_audit("desktop.notifications.send", CAPABILITY_DESKTOP_NOTIFICATIONS, "UNAVAILABLE", reason=reason)
            return LinuxDesktopHookResult(status="UNAVAILABLE", backend="linux_dbus", reason=reason)

        req = DBusCallRequest(
            bus_name=DBUS_NOTIFICATIONS_BUS,
            object_path=DBUS_NOTIFICATIONS_PATH,
            interface=DBUS_NOTIFICATIONS_INTERFACE,
            method="Notify",
            args=(
                app_name if app_name is not None else self._app_id,
                int(replaces_id),
                str(icon),
                title,
                body,
                (),
                urgency_map[urgency],
                int(timeout_ms),
            ),
            metadata={"urgency": urgency, "notification_id": notification_id},
        )
        resp = self._call_dbus(req)
        if not resp.ok:
            err = resp.error or f"DBus Notify failed (returncode={resp.returncode})"
            self._emit_audit("desktop.notifications.send", CAPABILITY_DESKTOP_NOTIFICATIONS, "ERROR", reason=err)
            return LinuxDesktopHookResult(status="ERROR", backend="linux_dbus", reason=err)

        dbus_id = resp.value if isinstance(resp.value, int) else _parse_dbus_uint32(resp.stdout)
        data: dict[str, object] = {"dbus_id": dbus_id}
        if notification_id is not None:
            data["notification_id"] = notification_id
        self._emit_audit("desktop.notifications.send", CAPABILITY_DESKTOP_NOTIFICATIONS, "OK")
        return LinuxDesktopHookResult(status="OK", backend="linux_dbus", data=data)

    def close_notification(self, dbus_id: int) -> LinuxDesktopHookResult:
        """Close an active notification via ``org.freedesktop.Notifications.CloseNotification``."""
        if not self._check_cap(CAPABILITY_DESKTOP_NOTIFICATIONS):
            reason = f"missing capability: {CAPABILITY_DESKTOP_NOTIFICATIONS}"
            self._emit_audit("desktop.notifications.cancel", CAPABILITY_DESKTOP_NOTIFICATIONS, "DENIED", reason=reason)
            return LinuxDesktopHookResult(status="DENIED", backend="linux_dbus", reason=reason)

        if not self.is_available():
            reason = "Linux DBus notification service unavailable (missing session bus or gdbus/dbus-send)"
            self._emit_audit(
                "desktop.notifications.cancel", CAPABILITY_DESKTOP_NOTIFICATIONS, "UNAVAILABLE", reason=reason
            )
            return LinuxDesktopHookResult(status="UNAVAILABLE", backend="linux_dbus", reason=reason)

        req = DBusCallRequest(
            bus_name=DBUS_NOTIFICATIONS_BUS,
            object_path=DBUS_NOTIFICATIONS_PATH,
            interface=DBUS_NOTIFICATIONS_INTERFACE,
            method="CloseNotification",
            args=(int(dbus_id),),
        )
        resp = self._call_dbus(req)
        if not resp.ok:
            err = resp.error or f"DBus CloseNotification failed (returncode={resp.returncode})"
            self._emit_audit("desktop.notifications.cancel", CAPABILITY_DESKTOP_NOTIFICATIONS, "ERROR", reason=err)
            return LinuxDesktopHookResult(status="ERROR", backend="linux_dbus", reason=err)

        self._emit_audit("desktop.notifications.cancel", CAPABILITY_DESKTOP_NOTIFICATIONS, "OK")
        return LinuxDesktopHookResult(status="OK", backend="linux_dbus", data={"dbus_id": int(dbus_id)})

    def set_tray(
        self,
        *,
        title: str = "",
        tooltip: str = "",
        icon_name: str = "",
        status: Literal["Active", "Passive", "NeedsAttention"] = "Active",
        menu_items: Sequence[Mapping[str, Any]] = (),
        background_mode: bool = False,
    ) -> LinuxDesktopHookResult:
        """Register or update a StatusNotifierItem tray icon via DBus."""
        if status not in ("Active", "Passive", "NeedsAttention"):
            raise ValueError(f"unsupported StatusNotifier status: {status!r}")
        if not self._check_cap(CAPABILITY_DESKTOP_TRAY):
            reason = f"missing capability: {CAPABILITY_DESKTOP_TRAY}"
            self._emit_audit("desktop.tray.set", CAPABILITY_DESKTOP_TRAY, "DENIED", reason=reason)
            return LinuxDesktopHookResult(status="DENIED", backend="linux_sni", reason=reason)

        if not self.is_available():
            reason = "Linux DBus StatusNotifierWatcher unavailable (missing session bus or gdbus/dbus-send)"
            self._emit_audit("desktop.tray.set", CAPABILITY_DESKTOP_TRAY, "UNAVAILABLE", reason=reason)
            return LinuxDesktopHookResult(status="UNAVAILABLE", backend="linux_sni", reason=reason)

        service_slug = re.sub(r"[^A-Za-z0-9_]+", "_", self._app_id).strip("_") or "app"
        sni_service = f"org.kde.StatusNotifierItem-{os.getpid()}-{service_slug}"
        req = DBusCallRequest(
            bus_name=DBUS_SNI_WATCHER_BUS,
            object_path=DBUS_SNI_WATCHER_PATH,
            interface=DBUS_SNI_WATCHER_INTERFACE,
            method="RegisterStatusNotifierItem",
            args=(sni_service,),
            metadata={
                "title": str(title),
                "tooltip": str(tooltip),
                "icon_name": str(icon_name),
                "status": status,
                "menu_items": [dict(item) for item in menu_items],
                "background_mode": bool(background_mode),
            },
        )
        resp = self._call_dbus(req)
        if not resp.ok:
            err = resp.error or f"DBus RegisterStatusNotifierItem failed (returncode={resp.returncode})"
            self._emit_audit("desktop.tray.set", CAPABILITY_DESKTOP_TRAY, "ERROR", reason=err)
            return LinuxDesktopHookResult(status="ERROR", backend="linux_sni", reason=err)

        state = {
            "service": sni_service,
            "title": str(title),
            "tooltip": str(tooltip),
            "icon_name": str(icon_name),
            "status": status,
            "menu_items": [dict(item) for item in menu_items],
            "background_mode": bool(background_mode),
        }
        with self._lock:
            self._tray_state = state

        self._emit_audit("desktop.tray.set", CAPABILITY_DESKTOP_TRAY, "OK")
        return LinuxDesktopHookResult(status="OK", backend="linux_sni", data=dict(state))

    def remove_tray(self) -> LinuxDesktopHookResult:
        """Clear the active StatusNotifierItem tray registration."""
        if not self._check_cap(CAPABILITY_DESKTOP_TRAY):
            reason = f"missing capability: {CAPABILITY_DESKTOP_TRAY}"
            self._emit_audit("desktop.tray.remove", CAPABILITY_DESKTOP_TRAY, "DENIED", reason=reason)
            return LinuxDesktopHookResult(status="DENIED", backend="linux_sni", reason=reason)
        with self._lock:
            self._tray_state = None
        self._emit_audit("desktop.tray.remove", CAPABILITY_DESKTOP_TRAY, "OK")
        return LinuxDesktopHookResult(status="OK", backend="linux_sni")

    def emit_event(self, event_type: str, payload: Mapping[str, Any] | None = None) -> LinuxDesktopEvent:
        """Record a desktop hook event for host IPC draining."""
        event = LinuxDesktopEvent(
            event_type=str(event_type),
            payload=dict(payload) if payload is not None else {},
        )
        with self._lock:
            self._events.append(event)
        return event

    def drain_events(self) -> list[LinuxDesktopEvent]:
        """Return and clear all queued desktop events."""
        with self._lock:
            out = list(self._events)
            self._events.clear()
            return out

    def close(self) -> None:
        with self._lock:
            self._tray_state = None
            self._events.clear()


# ---------------------------------------------------------------------------
# Part 3: Linux Secret Service / libsecret (`secret-tool`) KeychainBackend
# ---------------------------------------------------------------------------

SecretToolTransport = Callable[..., subprocess.CompletedProcess[str]]


def linux_secret_service_name(app_id: str) -> str:
    """Return a deterministic, case-collision-safe Secret Service namespace for ``app_id``."""
    return f"{KEYCHAIN_SERVICE_PREFIX}{app_storage_dir_name(app_id)}"


def _validate_libsecret_service(service: str) -> str:
    if not isinstance(service, str) or not service:
        raise ValueError("secret service must be a non-empty string")
    if "\x00" in service or "\n" in service or "\r" in service:
        raise ValueError("secret service must not contain NUL or newline characters")
    if not service.startswith(KEYCHAIN_SERVICE_PREFIX) or len(service) <= len(KEYCHAIN_SERVICE_PREFIX):
        raise ValueError(
            f"secret service must be isolated under {KEYCHAIN_SERVICE_PREFIX!r} namespace: {service!r}"
        )
    return service


def _validate_libsecret_key(key: str) -> str:
    if not isinstance(key, str) or not key:
        raise ValueError("secret key must be a non-empty string")
    if len(key) > _MAX_SECRET_KEY_LEN:
        raise ValueError(f"secret key exceeds maximum length ({_MAX_SECRET_KEY_LEN})")
    if "\x00" in key or "\n" in key or "\r" in key:
        raise ValueError("secret key must not contain NUL or newline characters")
    return key


def _validate_libsecret_prefix(prefix: str | None) -> str | None:
    if prefix is None:
        return None
    if not isinstance(prefix, str):
        raise ValueError("prefix must be a string or None")
    if "\x00" in prefix or "\n" in prefix or "\r" in prefix:
        raise ValueError("prefix must not contain NUL or newline characters")
    return prefix


def _validate_libsecret_value(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("secret value must be a string")
    if "\x00" in value:
        raise ValueError("secret value must not contain NUL bytes")
    return value


def _strip_single_trailing_newline(text: str) -> str:
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith("\n"):
        return text[:-1]
    return text


def _parse_secret_tool_search_accounts(output: str, service: str) -> list[str]:
    """Parse ``secret-tool search --all`` output for ``attribute.account`` values only.

    Explicitly ignores any ``secret = ...`` lines so secret values are never retained.
    """
    accounts: set[str] = set()
    cur_service: str | None = None
    cur_account: str | None = None

    def flush() -> None:
        nonlocal cur_service, cur_account
        if cur_service == service and cur_account is not None:
            accounts.add(cur_account)
        cur_service = None
        cur_account = None

    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            flush()
            continue
        if stripped.startswith("attribute.service ="):
            cur_service = stripped.split("=", 1)[1].strip()
        elif stripped.startswith("attribute.account ="):
            cur_account = stripped.split("=", 1)[1].strip()

    flush()
    return sorted(accounts)


class LinuxLibsecretBackend:
    """Linux Secret Service (``libsecret`` / ``secret-tool``) implementation of ``KeychainBackend``.

    Security invariants:
    - Enforces strict per-app namespace isolation (``com.luvatrix.app.<app_id>``).
    - NEVER passes secret values on CLI argv; transmits secrets exclusively via stdin pipe.
    - Fails closed with ``LibsecretUnavailableError`` when unavailable.
    - Never echoes secret values, stdout, or stderr in exception messages.
    """

    def __init__(
        self,
        *,
        transport: SecretToolTransport | None = None,
        runner: SecretToolTransport | None = None,
        secret_tool_path: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] = shutil.which,
        platform_name: str | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self._transport = transport if transport is not None else runner
        self._explicit_tool_path = str(secret_tool_path) if secret_tool_path is not None else None
        self._env = env
        self._which = which
        self._platform_name = platform_name
        self._timeout_s = max(0.1, float(timeout_s))

    def _effective_platform(self) -> str:
        raw = (self._platform_name if self._platform_name is not None else sys.platform).lower()
        return "linux" if raw.startswith("linux") else raw

    def _effective_env(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    def _resolve_secret_tool(self) -> str:
        if self._transport is not None:
            return self._explicit_tool_path or "secret-tool"

        plat = self._effective_platform()
        if plat != "linux":
            raise LibsecretUnavailableError(
                f"Linux libsecret backend is unavailable on platform {plat!r}"
            )
        if not _has_dbus_session_bus(self._effective_env(), platform_name=plat):
            raise LibsecretUnavailableError(
                "Linux Secret Service unavailable (DBUS_SESSION_BUS_ADDRESS is unset)"
            )
        located = self._explicit_tool_path or self._which("secret-tool")
        if not located:
            raise LibsecretUnavailableError(
                "Linux secret-tool binary (libsecret-tools) is not installed or not on PATH"
            )
        return located

    def _run_secret_tool(
        self,
        args: Sequence[str],
        *,
        stdin_value: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        tool_bin = self._resolve_secret_tool()
        argv = [tool_bin, *args]
        try:
            if self._transport is not None:
                return self._transport(argv, input=stdin_value)
            # Fixed argv invocation to validated secret-tool binary with shell=False.
            return subprocess.run(  # nosec B603
                argv,
                input=stdin_value,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                timeout=self._timeout_s,
                env=dict(self._effective_env()),
            )
        except OSError:
            raise LibsecretUnavailableError("Linux secret-tool executable is unavailable") from None
        except subprocess.TimeoutExpired:
            raise LibsecretError("Linux libsecret operation timed out") from None

    def service_name(self, app_id: str) -> str:
        """Return the isolated per-app Secret Service namespace for ``app_id``."""
        return linux_secret_service_name(app_id)

    def get_secret(self, service: str, key: str) -> str | None:
        valid_service = _validate_libsecret_service(service)
        valid_key = _validate_libsecret_key(key)
        proc = self._run_secret_tool(["lookup", "service", valid_service, "account", valid_key])
        if proc.returncode == 1 and not proc.stdout:
            return None
        if proc.returncode != 0:
            raise LibsecretError(f"Linux libsecret get failed (exit_code={proc.returncode})")
        return _strip_single_trailing_newline(proc.stdout)

    def set_secret(self, service: str, key: str, value: str) -> None:
        valid_service = _validate_libsecret_service(service)
        valid_key = _validate_libsecret_key(key)
        valid_value = _validate_libsecret_value(value)
        label = f"luvatrix:{valid_service}:{valid_key}"
        proc = self._run_secret_tool(
            ["store", "--label", label, "service", valid_service, "account", valid_key],
            stdin_value=valid_value,
        )
        if proc.returncode != 0:
            raise LibsecretError(f"Linux libsecret set failed (exit_code={proc.returncode})")

    def delete_secret(self, service: str, key: str) -> bool:
        valid_service = _validate_libsecret_service(service)
        valid_key = _validate_libsecret_key(key)
        # Check existence first so delete_secret returns False when absent (KeychainBackend parity).
        existed = self.get_secret(valid_service, valid_key) is not None
        if not existed:
            return False
        proc = self._run_secret_tool(["clear", "service", valid_service, "account", valid_key])
        if proc.returncode != 0:
            raise LibsecretError(f"Linux libsecret delete failed (exit_code={proc.returncode})")
        return True

    def list_keys(self, service: str, *, prefix: str | None = None) -> list[str]:
        valid_service = _validate_libsecret_service(service)
        valid_prefix = _validate_libsecret_prefix(prefix)
        proc = self._run_secret_tool(["search", "--all", "service", valid_service])
        if proc.returncode == 1 and not proc.stdout.strip():
            return []
        if proc.returncode != 0:
            raise LibsecretError(f"Linux libsecret list_keys failed (exit_code={proc.returncode})")
        keys = _parse_secret_tool_search_accounts(proc.stdout, valid_service)
        if valid_prefix:
            return [k for k in keys if k.startswith(valid_prefix)]
        return keys


__all__ = [
    "AuditLogger",
    "CAPABILITY_DESKTOP_NOTIFICATIONS",
    "CAPABILITY_DESKTOP_TRAY",
    "CapabilityCheck",
    "DBUS_NOTIFICATIONS_BUS",
    "DBUS_NOTIFICATIONS_INTERFACE",
    "DBUS_NOTIFICATIONS_PATH",
    "DBUS_SNI_WATCHER_BUS",
    "DBUS_SNI_WATCHER_INTERFACE",
    "DBUS_SNI_WATCHER_PATH",
    "DBusCallRequest",
    "DBusCallResponse",
    "DBusTransport",
    "DESKTOP_ENTRY_PREFIX",
    "DesktopHookStatus",
    "KEYCHAIN_SERVICE_PREFIX",
    "LibsecretError",
    "LibsecretUnavailableError",
    "LinuxDesktopError",
    "LinuxDesktopEvent",
    "LinuxDesktopHookResult",
    "LinuxDesktopHooks",
    "LinuxDesktopInstallResult",
    "LinuxLibsecretBackend",
    "SecretToolTransport",
    "build_desktop_entry",
    "default_linux_applications_dir",
    "default_linux_icons_dir",
    "escape_desktop_exec_arg",
    "install_linux_desktop_entry",
    "linux_secret_service_name",
    "remove_linux_desktop_entry",
    "sanitize_desktop_id",
]
