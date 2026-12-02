"""Windows Start Menu / ``AppUserModelID`` installer & Credential Manager secrets backend.

Stdlib-only module with zero eager platform, ``ctypes``, Win32, or ``torch`` imports.
Provides:
- ``sanitize_app_user_model_id(app_id)`` -> ``Luvatrix.App.<sanitized>``
- ``default_windows_start_menu_dir()`` -> ``%APPDATA%/Microsoft/Windows/Start Menu/Programs/Luvatrix Apps``
- ``install_windows_start_menu_entry(...)`` & ``remove_windows_start_menu_entry(...)``
- ``WindowsCredentialManagerBackend`` implementing ``P2-PR2``'s ``KeychainBackend``
  protocol targeting Windows Credential Manager (``CRED_TYPE_GENERIC``, target
  ``LuvatrixApp:<sanitized_app_id>:<key>``) with strict per-app isolation and
  an injectable Win32 credential adapter for offline CI testing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import sys
import tempfile
import threading
from typing import Any, Protocol, runtime_checkable

from luvatrix_core.core.app_storage import InvalidAppIdError, sanitize_app_id

DEFAULT_AUMID_PREFIX = "Luvatrix.App"
_MAX_AUMID_LEN = 128
WINDOWS_SHORTCUT_SCHEMA_VERSION = 1
WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX = ".luvatrix-shortcut.json"
WINDOWS_LNK_SUFFIX = ".lnk"
DEFAULT_WINDOWS_LAUNCHER_TARGET = "luvatrix"

# Windows Credential Manager constants (wincred.h).
CRED_TYPE_GENERIC = 1
CRED_PERSIST_SESSION = 1
CRED_PERSIST_LOCAL_MACHINE = 2
CRED_PERSIST_ENTERPRISE = 3
WINDOWS_CREDENTIAL_TARGET_PREFIX = "LuvatrixApp"
_WIN32_ERROR_NOT_FOUND = 1168
_MAX_SECRET_KEY_LEN = 1024

_KEYCHAIN_SERVICE_PREFIX = "com.luvatrix.app."
_KEYCHAIN_HASHED_SERVICE_RE = re.compile(r"^com\.luvatrix\.app\.(.+--[0-9a-f]{12})$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WINDOWS_FORBIDDEN_NAME_CHARS: frozenset[str] = frozenset({'/', '\\', ':', '*', '?', '"', '<', '>', '|'})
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


class WindowsAppInstallError(ValueError):
    """Base error for Windows Start Menu shortcut & AUMID operations."""


class WindowsPathEscapeError(WindowsAppInstallError):
    """Raised when a shortcut name, target, icon, or working directory escapes safely scoped paths."""


class WindowsCredentialError(RuntimeError):
    """Base error for Windows Credential Manager operations (never leaks secret values)."""


class WindowsCredentialUnavailableError(WindowsCredentialError):
    """Raised fail-closed when Windows Credential Manager is unavailable on the current host."""


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _sanitize_aumid_segment(segment: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", segment)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
    return cleaned


def sanitize_app_user_model_id(
    app_id: str,
    *,
    prefix: str = DEFAULT_AUMID_PREFIX,
) -> str:
    """Return a safe Windows ``AppUserModelID`` of the form ``Luvatrix.App.<sanitized>``.

    Enforces Windows' 128-character AUMID length ceiling and rejects control
    characters, null bytes, and path-traversal segments.
    """
    if not isinstance(app_id, str):
        raise WindowsAppInstallError("app_id must be a string")
    if _has_control_chars(app_id):
        raise WindowsAppInstallError("app_id must not contain control characters or null bytes")
    stripped = app_id.strip()
    if not stripped:
        raise WindowsAppInstallError("app_id must be a non-empty string")
    if "/" in stripped or "\\" in stripped or ".." in stripped:
        raise WindowsAppInstallError(f"app_id contains forbidden path traversal characters: {app_id!r}")

    prefix_segments = [seg for seg in (_sanitize_aumid_segment(p) for p in prefix.split(".")) if seg]
    if len(prefix_segments) < 2:
        raise WindowsAppInstallError(f"invalid AppUserModelID prefix: {prefix!r}")
    normalized_prefix = ".".join(prefix_segments)

    cleaned_segments = [seg for seg in (_sanitize_aumid_segment(p) for p in stripped.split(".")) if seg]
    if not cleaned_segments:
        raise WindowsAppInstallError(f"app_id produces an empty AppUserModelID: {app_id!r}")

    suffix = ".".join(cleaned_segments)
    candidate = f"{normalized_prefix}.{suffix}"
    if len(candidate) > _MAX_AUMID_LEN:
        digest = hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:12]
        max_suffix_len = _MAX_AUMID_LEN - len(normalized_prefix) - 1 - 1 - len(digest)
        trimmed = suffix[: max(1, max_suffix_len)].rstrip(".-_")
        if not trimmed:
            trimmed = "app"
        candidate = f"{normalized_prefix}.{trimmed}-{digest}"
    return candidate


def default_windows_start_menu_dir(
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the default Windows Start Menu folder for Luvatrix apps.

    Resolves ``%APPDATA%/Microsoft/Windows/Start Menu/Programs/Luvatrix Apps``
    (or ``LUVATRIX_WINDOWS_START_MENU_DIR`` when explicitly overridden).
    """
    environ = env if env is not None else os.environ
    override = environ.get("LUVATRIX_WINDOWS_START_MENU_DIR", "").strip()
    if override:
        return Path(override).expanduser()

    appdata = environ.get("APPDATA", "").strip()
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Luvatrix Apps"

    home_dir = Path(home) if home is not None else Path.home()
    return (
        home_dir
        / "AppData"
        / "Roaming"
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Luvatrix Apps"
    )


def _validate_windows_display_name(name: str) -> str:
    if not isinstance(name, str):
        raise WindowsPathEscapeError("display_name must be a string")
    if _has_control_chars(name):
        raise WindowsPathEscapeError("display_name must not contain control characters or null bytes")
    stripped = name.strip()
    if not stripped or stripped in {".", ".."}:
        raise WindowsPathEscapeError(f"invalid Windows shortcut display name: {name!r}")
    if stripped.endswith(".") or stripped.startswith("."):
        raise WindowsPathEscapeError(f"display_name must not start or end with '.': {name!r}")
    if ".." in stripped or any(ch in _WINDOWS_FORBIDDEN_NAME_CHARS for ch in stripped):
        raise WindowsPathEscapeError(f"display_name contains forbidden path characters: {name!r}")
    stem = stripped.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise WindowsPathEscapeError(f"display_name uses a Windows reserved device name: {name!r}")
    return stripped


def _validate_path_string(value: str | Path, field_name: str) -> str:
    raw = os.fspath(value) if isinstance(value, (str, os.PathLike)) else None
    if not isinstance(raw, str) or not raw.strip():
        raise WindowsAppInstallError(f"{field_name} must be a non-empty path string")
    if _has_control_chars(raw):
        raise WindowsAppInstallError(f"{field_name} must not contain control characters or null bytes")
    segments = [seg for seg in re.split(r"[\\/]+", raw) if seg]
    if ".." in segments:
        raise WindowsPathEscapeError(f"{field_name} must not contain '..' path traversal: {raw!r}")
    return raw


def _validate_icon_path(icon_path: str | Path, *, app_dir: Path | None) -> str:
    raw = _validate_path_string(icon_path, "icon_path")
    if app_dir is None:
        return raw

    is_abs = (
        raw.startswith(("/", "\\"))
        or Path(raw).is_absolute()
        or PurePosixPath(raw).is_absolute()
        or PureWindowsPath(raw).is_absolute()
        or bool(_WINDOWS_DRIVE_RE.match(raw))
    )
    resolved_app = Path(app_dir).resolve(strict=False)
    if is_abs:
        candidate = Path(raw)
        if candidate.is_symlink():
            target = candidate.resolve(strict=False)
            if not target.is_relative_to(resolved_app):
                raise WindowsPathEscapeError(f"icon symlink escapes app_dir: {raw!r}")
        return raw

    segments = [seg for seg in re.split(r"[\\/]+", raw) if seg]
    if not segments or ".." in segments or all(seg == "." for seg in segments):
        raise WindowsPathEscapeError(f"icon_path escapes app_dir: {raw!r}")
    current = resolved_app
    for seg in segments:
        if seg == ".":
            continue
        current = current / seg
        if current.is_symlink():
            target = current.resolve(strict=False)
            if not target.is_relative_to(resolved_app):
                raise WindowsPathEscapeError(f"icon symlink escapes app_dir: {raw!r}")
    resolved_candidate = resolved_app.joinpath(*segments).resolve(strict=False)
    if not resolved_candidate.is_relative_to(resolved_app) or resolved_candidate == resolved_app:
        raise WindowsPathEscapeError(f"icon_path escapes app_dir: {raw!r}")
    return str(resolved_candidate)


@dataclass(frozen=True)
class WindowsShortcutSpec:
    """Serialized Start Menu shortcut launcher specification."""

    app_id: str
    display_name: str
    app_user_model_id: str
    target: str = DEFAULT_WINDOWS_LAUNCHER_TARGET
    arguments: tuple[str, ...] = ()
    working_directory: str | None = None
    icon_path: str | None = None
    description: str | None = None
    schema_version: int = WINDOWS_SHORTCUT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "app_id": self.app_id,
            "display_name": self.display_name,
            "AppUserModelID": self.app_user_model_id,
            "target": self.target,
            "arguments": list(self.arguments),
            "working_directory": self.working_directory,
            "icon_path": self.icon_path,
            "description": self.description,
        }


@runtime_checkable
class WindowsShortcutGenerator(Protocol):
    """Optional `.lnk` generator adapter hook invoked by ``install_windows_start_menu_entry``."""

    def write_lnk(self, lnk_path: Path, spec: WindowsShortcutSpec) -> Path: ...


LnkGeneratorHook = WindowsShortcutGenerator | Callable[[Path, WindowsShortcutSpec], Path | None]


@dataclass(frozen=True)
class WindowsStartMenuEntryResult:
    """Structured outcome returned by ``install_windows_start_menu_entry``."""

    app_id: str
    display_name: str
    app_user_model_id: str
    descriptor_path: Path
    lnk_path: Path | None
    spec: WindowsShortcutSpec


def _write_json_atomic(dest_path: Path, payload: Mapping[str, Any]) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=dest_path.parent,
        prefix=".luvatrix-shortcut.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(dict(payload), handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, dest_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def install_windows_start_menu_entry(
    *,
    app_id: str,
    display_name: str,
    start_menu_dir: str | Path | None = None,
    target: str | Path = DEFAULT_WINDOWS_LAUNCHER_TARGET,
    extra_args: Sequence[str] = (),
    working_directory: str | Path | None = None,
    icon_path: str | Path | None = None,
    app_dir: str | Path | None = None,
    description: str | None = None,
    app_user_model_id: str | None = None,
    lnk_generator: LnkGeneratorHook | None = None,
) -> WindowsStartMenuEntryResult:
    """Atomically write a sanitized Windows Start Menu shortcut descriptor (and optional ``.lnk``).

    Writes ``<Name>.luvatrix-shortcut.json`` containing ``AppUserModelID``,
    ``target`` (default ``"luvatrix"``), ``arguments`` (``["run-app", "--installed", app_id, ...]``),
    working directory, and icon path, rejecting path traversal, symlinks, Windows
    reserved device names, and control-character injection.
    """
    try:
        safe_app_id = sanitize_app_id(app_id)
    except InvalidAppIdError as exc:
        raise WindowsAppInstallError(str(exc)) from exc

    safe_display_name = _validate_windows_display_name(display_name)
    resolved_aumid = (
        sanitize_app_user_model_id(app_user_model_id)
        if app_user_model_id is not None
        else sanitize_app_user_model_id(safe_app_id)
    )

    safe_target = _validate_path_string(target, "target")

    validated_extra_args: list[str] = []
    for idx, arg in enumerate(extra_args):
        if not isinstance(arg, str) or _has_control_chars(arg):
            raise WindowsAppInstallError(
                f"extra_args[{idx}] must be a string without control characters or null bytes"
            )
        validated_extra_args.append(arg)

    safe_working_dir = (
        _validate_path_string(working_directory, "working_directory")
        if working_directory is not None
        else None
    )
    resolved_app_dir = Path(app_dir) if app_dir is not None else None
    safe_icon_path = (
        _validate_icon_path(icon_path, app_dir=resolved_app_dir) if icon_path is not None else None
    )

    safe_description: str | None = None
    if description is not None:
        if not isinstance(description, str) or _has_control_chars(description):
            raise WindowsAppInstallError("description must be a string without control characters")
        safe_description = description

    menu_dir = (
        Path(start_menu_dir) if start_menu_dir is not None else default_windows_start_menu_dir()
    )
    resolved_menu_dir = menu_dir.resolve(strict=False)
    descriptor_path = resolved_menu_dir / f"{safe_display_name}{WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX}"
    lnk_candidate = resolved_menu_dir / f"{safe_display_name}{WINDOWS_LNK_SUFFIX}"

    if descriptor_path.is_symlink():
        raise WindowsPathEscapeError(
            f"refusing to overwrite symlink shortcut descriptor: {descriptor_path}"
        )
    if descriptor_path.resolve(strict=False).parent != resolved_menu_dir:
        raise WindowsPathEscapeError(
            f"shortcut descriptor path escapes start_menu_dir: {descriptor_path}"
        )
    if descriptor_path.exists() and descriptor_path.is_dir():
        raise WindowsAppInstallError(f"shortcut descriptor path is a directory: {descriptor_path}")

    if lnk_generator is not None:
        if lnk_candidate.is_symlink():
            raise WindowsPathEscapeError(f"refusing to overwrite symlink .lnk path: {lnk_candidate}")
        if lnk_candidate.resolve(strict=False).parent != resolved_menu_dir:
            raise WindowsPathEscapeError(f".lnk path escapes start_menu_dir: {lnk_candidate}")

    arguments = ("run-app", "--installed", safe_app_id, *validated_extra_args)
    spec = WindowsShortcutSpec(
        app_id=safe_app_id,
        display_name=safe_display_name,
        app_user_model_id=resolved_aumid,
        target=safe_target,
        arguments=arguments,
        working_directory=safe_working_dir,
        icon_path=safe_icon_path,
        description=safe_description,
    )

    _write_json_atomic(descriptor_path, spec.to_dict())

    created_lnk: Path | None = None
    if lnk_generator is not None:
        if isinstance(lnk_generator, WindowsShortcutGenerator):
            out_path = lnk_generator.write_lnk(lnk_candidate, spec)
        else:
            out_path = lnk_generator(lnk_candidate, spec)
        created_lnk = Path(out_path) if out_path is not None else lnk_candidate

    return WindowsStartMenuEntryResult(
        app_id=safe_app_id,
        display_name=safe_display_name,
        app_user_model_id=resolved_aumid,
        descriptor_path=descriptor_path,
        lnk_path=created_lnk,
        spec=spec,
    )


def remove_windows_start_menu_entry(
    entry: str | Path,
    *,
    start_menu_dir: str | Path | None = None,
    missing_ok: bool = True,
) -> bool:
    """Safely remove a Windows Start Menu shortcut descriptor and sibling ``.lnk``."""
    raw = os.fspath(entry) if isinstance(entry, (str, os.PathLike)) else ""
    if not isinstance(raw, str) or not raw.strip() or _has_control_chars(raw):
        raise WindowsPathEscapeError(f"invalid Start Menu entry identifier: {entry!r}")

    is_path_like = (
        isinstance(entry, Path)
        or raw.endswith(WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX)
        or "/" in raw
        or "\\" in raw
    )

    if is_path_like:
        raw_path = Path(raw)
        if ".." in raw_path.parts or ".." in re.split(r"[\\/]+", raw):
            raise WindowsPathEscapeError(f"Start Menu entry path must not contain '..': {entry!r}")
        if not raw_path.name.endswith(WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX):
            raise WindowsPathEscapeError(
                f"refusing to remove non-shortcut descriptor path: {entry!r}"
            )
        if raw_path.is_symlink():
            raise WindowsPathEscapeError(f"refusing to remove symlink shortcut descriptor: {raw_path}")
        resolved_desc = raw_path.resolve(strict=False)
        if start_menu_dir is not None:
            resolved_menu = Path(start_menu_dir).resolve(strict=False)
            if resolved_desc.parent != resolved_menu:
                raise WindowsPathEscapeError(
                    f"refusing to remove shortcut outside start_menu_dir: {entry!r}"
                )
        base_name = raw_path.name[: -len(WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX)]
        _validate_windows_display_name(base_name)
        descriptor_path = raw_path
        lnk_path = raw_path.parent / f"{base_name}{WINDOWS_LNK_SUFFIX}"
    else:
        safe_name = _validate_windows_display_name(raw)
        menu_dir = (
            Path(start_menu_dir)
            if start_menu_dir is not None
            else default_windows_start_menu_dir()
        )
        resolved_menu = menu_dir.resolve(strict=False)
        descriptor_path = resolved_menu / f"{safe_name}{WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX}"
        lnk_path = resolved_menu / f"{safe_name}{WINDOWS_LNK_SUFFIX}"
        if descriptor_path.is_symlink():
            raise WindowsPathEscapeError(
                f"refusing to remove symlink shortcut descriptor: {descriptor_path}"
            )
        if descriptor_path.resolve(strict=False).parent != resolved_menu:
            raise WindowsPathEscapeError(
                f"shortcut descriptor escapes start_menu_dir: {descriptor_path}"
            )

    if lnk_path.is_symlink():
        raise WindowsPathEscapeError(f"refusing to remove symlink .lnk file: {lnk_path}")

    removed = False
    if descriptor_path.exists():
        if descriptor_path.is_dir():
            raise WindowsAppInstallError(f"shortcut descriptor path is a directory: {descriptor_path}")
        descriptor_path.unlink()
        removed = True

    if lnk_path.exists():
        if lnk_path.is_dir():
            raise WindowsAppInstallError(f"shortcut .lnk path is a directory: {lnk_path}")
        lnk_path.unlink()
        removed = True

    if not removed and not missing_ok:
        raise FileNotFoundError(f"Windows Start Menu shortcut not found: {descriptor_path}")
    return removed


# ---------------------------------------------------------------------------
# Windows Credential Manager Secrets Backend (implements P2-PR2 KeychainBackend)
# ---------------------------------------------------------------------------


def _normalize_credential_app_id(service_or_app_id: str) -> str:
    if not isinstance(service_or_app_id, str):
        raise InvalidAppIdError("app_id/service must be a string")
    match = _KEYCHAIN_HASHED_SERVICE_RE.fullmatch(service_or_app_id)
    candidate = match.group(1) if match is not None else service_or_app_id
    return sanitize_app_id(candidate)


def _validate_secret_key(key: str) -> str:
    if not isinstance(key, str) or not key:
        raise ValueError("secret key must be a non-empty string")
    if len(key) > _MAX_SECRET_KEY_LEN:
        raise ValueError(f"secret key exceeds maximum length ({_MAX_SECRET_KEY_LEN})")
    if "\x00" in key or "\n" in key or "\r" in key:
        raise ValueError("secret key must not contain NUL or newline characters")
    return key


def _validate_secret_value(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("secret value must be a string")
    if "\x00" in value:
        raise ValueError("secret value must not contain NUL bytes")
    return value


def _validate_prefix(prefix: str | None) -> str | None:
    if prefix is None:
        return None
    if not isinstance(prefix, str):
        raise ValueError("prefix must be a string or None")
    if "\x00" in prefix or "\n" in prefix or "\r" in prefix:
        raise ValueError("prefix must not contain NUL or newline characters")
    return prefix


def windows_credential_target_prefix(service_or_app_id: str) -> str:
    """Return the isolated Windows Credential Manager target prefix for an app."""
    safe_app_id = _normalize_credential_app_id(service_or_app_id)
    return f"{WINDOWS_CREDENTIAL_TARGET_PREFIX}:{safe_app_id}:"


def windows_credential_target_name(service_or_app_id: str, key: str) -> str:
    """Return the strict target name ``LuvatrixApp:<sanitized_app_id>:<key>``."""
    prefix = windows_credential_target_prefix(service_or_app_id)
    valid_key = _validate_secret_key(key)
    return f"{prefix}{valid_key}"


@dataclass(frozen=True)
class WindowsCredentialRecord:
    """Record stored in or retrieved from Windows Credential Manager."""

    target_name: str
    cred_type: int = CRED_TYPE_GENERIC
    secret_bytes: bytes = b""
    username: str | None = None
    persist: int = CRED_PERSIST_LOCAL_MACHINE


@runtime_checkable
class WindowsCredentialAdapter(Protocol):
    """Injectable Win32 Credential Manager adapter protocol."""

    def is_available(self) -> bool: ...

    def read_credential(
        self,
        target_name: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> WindowsCredentialRecord | None: ...

    def write_credential(
        self,
        target_name: str,
        secret_bytes: bytes,
        *,
        cred_type: int = CRED_TYPE_GENERIC,
        username: str | None = None,
        persist: int = CRED_PERSIST_LOCAL_MACHINE,
    ) -> None: ...

    def delete_credential(
        self,
        target_name: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> bool: ...

    def enumerate_targets(
        self,
        filter_prefix: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> list[str]: ...


class Win32NativeCredentialAdapter:
    """Lazy Win32 ``advapi32.dll`` Credential Manager adapter for native Windows hosts.

    Defers all ``ctypes`` / ``advapi32`` loading until runtime calls on Windows.
    Never includes secret bytes or values in raised exception messages.
    """

    def __init__(self, *, platform_name: str | None = None) -> None:
        self._platform_name = platform_name

    def _is_windows(self) -> bool:
        plat = (self._platform_name if self._platform_name is not None else sys.platform).lower()
        return plat in ("win32", "windows", "cygwin")

    def _load_advapi32(self) -> tuple[Any, Any, Any]:
        if not self._is_windows() or sys.platform != "win32":
            raise WindowsCredentialUnavailableError(
                "Windows Credential Manager is only available on Windows"
            )
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            raise WindowsCredentialUnavailableError(
                "ctypes.windll is unavailable in this Python runtime"
            )
        try:
            advapi32 = windll.advapi32
            kernel32 = windll.kernel32
        except (AttributeError, OSError) as exc:
            raise WindowsCredentialUnavailableError(
                "failed to load Windows advapi32/kernel32 libraries"
            ) from exc
        return ctypes, advapi32, kernel32

    def is_available(self) -> bool:
        if not self._is_windows() or sys.platform != "win32":
            return False
        try:
            _, advapi32, _ = self._load_advapi32()
        except WindowsCredentialUnavailableError:
            return False
        return (
            hasattr(advapi32, "CredReadW")
            and hasattr(advapi32, "CredWriteW")
            and hasattr(advapi32, "CredDeleteW")
            and hasattr(advapi32, "CredEnumerateW")
            and hasattr(advapi32, "CredFree")
        )

    def _credential_struct_type(self, ctypes: Any) -> type[Any]:
        from ctypes import wintypes

        class _FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class _CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", _FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        return _CREDENTIALW

    def read_credential(
        self,
        target_name: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> WindowsCredentialRecord | None:
        ctypes, advapi32, kernel32 = self._load_advapi32()
        from ctypes import wintypes

        cred_cls = self._credential_struct_type(ctypes)
        cred_ptr = ctypes.POINTER(cred_cls)()
        ok = advapi32.CredReadW(
            wintypes.LPCWSTR(target_name),
            wintypes.DWORD(int(cred_type)),
            wintypes.DWORD(0),
            ctypes.byref(cred_ptr),
        )
        if not ok:
            err = int(kernel32.GetLastError())
            if err == _WIN32_ERROR_NOT_FOUND:
                return None
            raise WindowsCredentialError(f"Windows CredReadW failed (error={err})")
        try:
            cred = cred_ptr.contents
            blob_size = int(cred.CredentialBlobSize)
            secret_bytes = (
                bytes(ctypes.string_at(cred.CredentialBlob, blob_size))
                if blob_size > 0 and cred.CredentialBlob
                else b""
            )
            return WindowsCredentialRecord(
                target_name=str(cred.TargetName or target_name),
                cred_type=int(cred.Type),
                secret_bytes=secret_bytes,
                username=str(cred.UserName) if cred.UserName else None,
                persist=int(cred.Persist),
            )
        finally:
            advapi32.CredFree(cred_ptr)

    def write_credential(
        self,
        target_name: str,
        secret_bytes: bytes,
        *,
        cred_type: int = CRED_TYPE_GENERIC,
        username: str | None = None,
        persist: int = CRED_PERSIST_LOCAL_MACHINE,
    ) -> None:
        ctypes, advapi32, kernel32 = self._load_advapi32()
        from ctypes import wintypes

        cred_cls = self._credential_struct_type(ctypes)
        cred = cred_cls()
        cred.Flags = 0
        cred.Type = int(cred_type)
        cred.TargetName = target_name
        cred.UserName = username
        cred.Persist = int(persist)
        buf = (ctypes.c_ubyte * len(secret_bytes)).from_buffer_copy(secret_bytes) if secret_bytes else None
        cred.CredentialBlobSize = len(secret_bytes)
        cred.CredentialBlob = buf
        ok = advapi32.CredWriteW(ctypes.byref(cred), wintypes.DWORD(0))
        if not ok:
            err = int(kernel32.GetLastError())
            raise WindowsCredentialError(f"Windows CredWriteW failed (error={err})")

    def delete_credential(
        self,
        target_name: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> bool:
        _, advapi32, kernel32 = self._load_advapi32()
        from ctypes import wintypes

        ok = advapi32.CredDeleteW(
            wintypes.LPCWSTR(target_name),
            wintypes.DWORD(int(cred_type)),
            wintypes.DWORD(0),
        )
        if not ok:
            err = int(kernel32.GetLastError())
            if err == _WIN32_ERROR_NOT_FOUND:
                return False
            raise WindowsCredentialError(f"Windows CredDeleteW failed (error={err})")
        return True

    def enumerate_targets(
        self,
        filter_prefix: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> list[str]:
        ctypes, advapi32, kernel32 = self._load_advapi32()
        from ctypes import wintypes

        cred_cls = self._credential_struct_type(ctypes)
        count = wintypes.DWORD(0)
        creds_ptr = ctypes.POINTER(ctypes.POINTER(cred_cls))()
        pattern = f"{filter_prefix}*"
        ok = advapi32.CredEnumerateW(
            wintypes.LPCWSTR(pattern),
            wintypes.DWORD(0),
            ctypes.byref(count),
            ctypes.byref(creds_ptr),
        )
        if not ok:
            err = int(kernel32.GetLastError())
            if err == _WIN32_ERROR_NOT_FOUND:
                return []
            raise WindowsCredentialError(f"Windows CredEnumerateW failed (error={err})")
        try:
            targets: list[str] = []
            for idx in range(int(count.value)):
                entry = creds_ptr[idx].contents
                if int(entry.Type) != int(cred_type):
                    continue
                if entry.TargetName:
                    targets.append(str(entry.TargetName))
            return sorted(targets)
        finally:
            advapi32.CredFree(creds_ptr)


class WindowsCredentialManagerBackend:
    """Windows Credential Manager secrets backend conforming to ``P2-PR2`` ``KeychainBackend``.

    Uses ``CRED_TYPE_GENERIC`` with strict per-app target isolation
    (``LuvatrixApp:<sanitized_app_id>:<key>``), fails closed with
    ``WindowsCredentialUnavailableError`` when unavailable on non-Windows hosts,
    and never leaks secret values in exception messages.
    """

    def __init__(
        self,
        *,
        adapter: WindowsCredentialAdapter | None = None,
        platform_name: str | None = None,
        persist: int = CRED_PERSIST_LOCAL_MACHINE,
    ) -> None:
        self._adapter = adapter
        self._platform_name = platform_name
        self._persist = int(persist)
        self._lock = threading.RLock()

    def _is_windows(self) -> bool:
        plat = (self._platform_name if self._platform_name is not None else sys.platform).lower()
        return plat in ("win32", "windows", "cygwin")

    def _resolve_adapter(self) -> WindowsCredentialAdapter:
        if self._adapter is not None:
            if not self._adapter.is_available():
                raise WindowsCredentialUnavailableError(
                    "Windows Credential Manager adapter reported unavailable"
                )
            return self._adapter
        if not self._is_windows():
            raise WindowsCredentialUnavailableError(
                "Windows Credential Manager backend is only available on Windows (win32)"
            )
        native = Win32NativeCredentialAdapter(platform_name=self._platform_name)
        if not native.is_available():
            raise WindowsCredentialUnavailableError(
                "Windows Credential Manager Win32 APIs are unavailable on this host"
            )
        return native

    def get_secret(self, service: str, key: str) -> str | None:
        target = windows_credential_target_name(service, key)
        with self._lock:
            adapter = self._resolve_adapter()
            try:
                record = adapter.read_credential(target, cred_type=CRED_TYPE_GENERIC)
            except WindowsCredentialError:
                raise
            except Exception:
                raise WindowsCredentialError("Windows Credential Manager get failed") from None
        if record is None:
            return None
        try:
            return record.secret_bytes.decode("utf-8")
        except (TypeError, UnicodeDecodeError):
            raise WindowsCredentialError(
                "Windows Credential Manager returned non-UTF-8 secret payload"
            ) from None

    def set_secret(self, service: str, key: str, value: str) -> None:
        safe_app_id = _normalize_credential_app_id(service)
        target = windows_credential_target_name(service, key)
        valid_value = _validate_secret_value(value)
        encoded = valid_value.encode("utf-8")
        with self._lock:
            adapter = self._resolve_adapter()
            try:
                adapter.write_credential(
                    target,
                    encoded,
                    cred_type=CRED_TYPE_GENERIC,
                    username=safe_app_id,
                    persist=self._persist,
                )
            except WindowsCredentialError:
                raise
            except Exception:
                raise WindowsCredentialError("Windows Credential Manager set failed") from None

    def delete_secret(self, service: str, key: str) -> bool:
        target = windows_credential_target_name(service, key)
        with self._lock:
            adapter = self._resolve_adapter()
            try:
                return bool(adapter.delete_credential(target, cred_type=CRED_TYPE_GENERIC))
            except WindowsCredentialError:
                raise
            except Exception:
                raise WindowsCredentialError("Windows Credential Manager delete failed") from None

    def list_keys(self, service: str, *, prefix: str | None = None) -> list[str]:
        app_prefix = windows_credential_target_prefix(service)
        valid_prefix = _validate_prefix(prefix)
        with self._lock:
            adapter = self._resolve_adapter()
            try:
                targets = adapter.enumerate_targets(app_prefix, cred_type=CRED_TYPE_GENERIC)
            except WindowsCredentialError:
                raise
            except Exception:
                raise WindowsCredentialError("Windows Credential Manager list_keys failed") from None

        keys: set[str] = set()
        for target in targets:
            if not isinstance(target, str) or not target.startswith(app_prefix):
                continue
            key = target[len(app_prefix) :]
            if not key:
                continue
            if valid_prefix is None or key.startswith(valid_prefix):
                keys.add(key)
        return sorted(keys)


__all__ = [
    "CRED_PERSIST_ENTERPRISE",
    "CRED_PERSIST_LOCAL_MACHINE",
    "CRED_PERSIST_SESSION",
    "CRED_TYPE_GENERIC",
    "DEFAULT_AUMID_PREFIX",
    "DEFAULT_WINDOWS_LAUNCHER_TARGET",
    "LnkGeneratorHook",
    "WINDOWS_CREDENTIAL_TARGET_PREFIX",
    "WINDOWS_LNK_SUFFIX",
    "WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX",
    "WINDOWS_SHORTCUT_SCHEMA_VERSION",
    "Win32NativeCredentialAdapter",
    "WindowsAppInstallError",
    "WindowsCredentialAdapter",
    "WindowsCredentialError",
    "WindowsCredentialManagerBackend",
    "WindowsCredentialRecord",
    "WindowsCredentialUnavailableError",
    "WindowsPathEscapeError",
    "WindowsShortcutGenerator",
    "WindowsShortcutSpec",
    "WindowsStartMenuEntryResult",
    "default_windows_start_menu_dir",
    "install_windows_start_menu_entry",
    "remove_windows_start_menu_entry",
    "sanitize_app_user_model_id",
    "windows_credential_target_name",
    "windows_credential_target_prefix",
]
