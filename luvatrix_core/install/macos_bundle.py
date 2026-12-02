"""macOS ``.app`` bundle generator and tiny native launcher builder.

Stdlib-only module with zero eager macOS/PyObjC or ``torch`` imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import plistlib
import re
import shutil
import stat
import struct
# subprocess is used strictly with shell=False and a fixed argv for clang.
import subprocess  # nosec B404
import sys
import tempfile
from typing import Any, Literal
import zlib

from luvatrix_core.core.app_storage import InvalidAppIdError, sanitize_app_id

MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME = "luvatrix-app.json"
MACOS_LAUNCHER_SCHEMA_VERSION = 1
MAX_COMPILED_LAUNCHER_BYTES = 100 * 1024  # 100 KB
DEFAULT_BUNDLE_ID_PREFIX = "com.luvatrix.app"
DEFAULT_EXECUTABLE_NAME = "luvatrix-launcher"
DEFAULT_ICON_FILENAME = "app.icns"
DEFAULT_MACOS_RENDER = "macos-metal"
LAUNCHER_SOURCE_PATH = Path(__file__).resolve().parent / "launcher" / "launcher.c"

_ICNS_MAGIC = b"icns"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_SIZE_TO_OSTYPE: dict[int, bytes] = {
    16: b"icp4",
    32: b"icp5",
    64: b"icp6",
    128: b"ic07",
    256: b"ic08",
    512: b"ic09",
    1024: b"ic10",
}

_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_APPLE_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class MacOSBundleError(ValueError):
    """Base error for macOS ``.app`` bundle generation, validation, or removal."""


class BundlePathEscapeError(MacOSBundleError):
    """Raised when an app name, bundle path, or icon path attempts traversal or symlink escape."""


class LauncherBuildError(MacOSBundleError):
    """Raised when compiling the native C launcher fails or exceeds the size ceiling."""


@dataclass(frozen=True)
class MacOSBundleResult:
    """Structured metadata describing a generated macOS ``.app`` bundle."""

    app_id: str
    bundle_id: str
    display_name: str
    bundle_path: Path
    info_plist_path: Path
    executable_path: Path
    launcher_config_path: Path
    icon_path: Path
    pkginfo_path: Path
    launcher_kind: Literal["native", "posix_stub"]
    launcher_size_bytes: int


def default_macos_applications_dir(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Return the default macOS installed apps folder (``~/Applications/Luvatrix Apps``)."""
    environ = env if env is not None else os.environ
    override = environ.get("LUVATRIX_MACOS_APPS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    home_dir = Path(home) if home is not None else Path.home()
    return home_dir / "Applications" / "Luvatrix Apps"


def _sanitize_bundle_segment(segment: str) -> str:
    lowered = segment.lower()
    cleaned = re.sub(r"[^a-z0-9-]+", "-", lowered)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    return cleaned


def sanitize_bundle_identifier(
    app_id: str,
    *,
    prefix: str = DEFAULT_BUNDLE_ID_PREFIX,
) -> str:
    """Return a safe Apple ``CFBundleIdentifier`` of the form ``com.luvatrix.app.<sanitized>``."""
    if not isinstance(app_id, str) or "\x00" in app_id:
        raise MacOSBundleError("app_id must be a string without null bytes")

    prefix_segments = [seg for seg in (_sanitize_bundle_segment(p) for p in prefix.split(".")) if seg]
    if len(prefix_segments) < 2:
        raise MacOSBundleError(f"invalid bundle identifier prefix: {prefix!r}")
    normalized_prefix = ".".join(prefix_segments)

    raw_segments = re.split(r"\.+", app_id)
    cleaned_segments = [seg for seg in (_sanitize_bundle_segment(part) for part in raw_segments) if seg]
    if not cleaned_segments:
        raise MacOSBundleError(f"app_id produces an empty bundle identifier: {app_id!r}")

    suffix = ".".join(cleaned_segments)
    candidate = f"{normalized_prefix}.{suffix}"
    if len(candidate) > 255:
        digest = hashlib.sha256(app_id.encode("utf-8")).hexdigest()[:12]
        max_suffix_len = 255 - len(normalized_prefix) - 1 - 1 - len(digest)
        trimmed = suffix[: max(1, max_suffix_len)].rstrip(".-")
        if not trimmed:
            trimmed = "app"
        candidate = f"{normalized_prefix}.{trimmed}-{digest}"

    if not _APPLE_BUNDLE_ID_RE.fullmatch(candidate) or len(candidate) > 255:
        raise MacOSBundleError(f"failed to build valid bundle identifier from {app_id!r}")
    return candidate


def _normalize_explicit_bundle_id(bundle_id: str) -> str:
    if not isinstance(bundle_id, str) or not bundle_id.strip() or "\x00" in bundle_id:
        raise MacOSBundleError(f"invalid bundle_id: {bundle_id!r}")
    segments = [seg for seg in (_sanitize_bundle_segment(part) for part in bundle_id.split(".")) if seg]
    if len(segments) < 2:
        raise MacOSBundleError(f"bundle_id must be a reverse-DNS identifier: {bundle_id!r}")
    normalized = ".".join(segments)
    if len(normalized) > 255 or not _APPLE_BUNDLE_ID_RE.fullmatch(normalized):
        raise MacOSBundleError(f"invalid bundle_id: {bundle_id!r}")
    return normalized


def _validate_bundle_display_name(name: str) -> str:
    if not isinstance(name, str):
        raise BundlePathEscapeError("display_name must be a string")
    if "\x00" in name:
        raise BundlePathEscapeError("display_name must not contain null bytes")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise BundlePathEscapeError("display_name must not contain control characters")
    stripped = name.strip()
    if not stripped or stripped in {".", ".."}:
        raise BundlePathEscapeError(f"invalid app bundle display name: {name!r}")
    if "/" in stripped or "\\" in stripped or ".." in stripped or ":" in stripped:
        raise BundlePathEscapeError(
            f"display_name contains forbidden path characters: {name!r}"
        )
    return stripped


def _validate_safe_filename(name: str, field_name: str, *, required_suffix: str | None = None) -> str:
    if not isinstance(name, str) or not _SAFE_FILENAME_RE.fullmatch(name) or ".." in name:
        raise BundlePathEscapeError(f"invalid {field_name}: {name!r}")
    if required_suffix is not None and not name.endswith(required_suffix):
        raise BundlePathEscapeError(f"{field_name} must end with {required_suffix!r}: {name!r}")
    return name


def _validate_abs_path_string(value: str | Path, field_name: str) -> str:
    raw = str(value)
    if not raw or "\x00" in raw:
        raise MacOSBundleError(f"{field_name} must be a non-empty path without null bytes")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise MacOSBundleError(f"{field_name} must not contain control characters")
    if not raw.startswith("/"):
        raise MacOSBundleError(f"{field_name} must be an absolute POSIX path: {raw!r}")
    segments = [seg for seg in raw.split("/") if seg]
    if ".." in segments:
        raise BundlePathEscapeError(f"{field_name} must not contain '..' path traversal: {raw!r}")
    return raw


def _extract_install_fields(manifest: Any, record: Any = None) -> dict[str, Any]:
    install = getattr(manifest, "install", None)
    record_cfg = getattr(record, "install_config", None)
    if not isinstance(record_cfg, Mapping):
        record_cfg = {}

    raw_install_display_name = getattr(install, "display_name", None)
    if raw_install_display_name is not None:
        display_name = raw_install_display_name
    elif getattr(manifest, "display_title", None) is not None:
        display_name = getattr(manifest, "display_title", None)
    elif record_cfg.get("display_name") is not None:
        display_name = record_cfg.get("display_name")
    else:
        display_name = getattr(manifest, "app_id", None)
    bundle_id = getattr(install, "bundle_id", None) or record_cfg.get("bundle_id")
    icon = getattr(install, "icon", None) or getattr(manifest, "display_icon", None) or record_cfg.get("icon")
    url_schemes_raw = getattr(install, "url_schemes", None)
    if url_schemes_raw is None:
        url_schemes_raw = record_cfg.get("url_schemes", ())
    background_agent = getattr(install, "background_agent", None)
    if background_agent is None:
        background_agent = bool(record_cfg.get("background_agent", False))

    return {
        "display_name": display_name,
        "bundle_id": bundle_id,
        "icon": icon,
        "url_schemes": tuple(url_schemes_raw or ()),
        "background_agent": bool(background_agent),
    }


def build_info_plist(
    manifest: Any,
    record: Any = None,
    *,
    display_name: str | None = None,
    bundle_identifier: str | None = None,
    version: str | None = None,
    executable_name: str = DEFAULT_EXECUTABLE_NAME,
    icon_file: str = DEFAULT_ICON_FILENAME,
) -> dict[str, Any]:
    """Build a macOS ``Info.plist`` dictionary for an installed Luvatrix app."""
    raw_app_id = getattr(manifest, "app_id", None)
    if not isinstance(raw_app_id, str) or not raw_app_id.strip():
        raise MacOSBundleError("manifest must provide a non-empty app_id")
    try:
        app_id = sanitize_app_id(raw_app_id)
    except InvalidAppIdError as exc:
        raise MacOSBundleError(str(exc)) from exc

    fields = _extract_install_fields(manifest, record)
    resolved_display_name = _validate_bundle_display_name(
        display_name
        if display_name is not None
        else (fields["display_name"] if fields["display_name"] is not None else app_id)
    )
    safe_exec = _validate_safe_filename(executable_name, "executable_name")
    safe_icon = _validate_safe_filename(icon_file, "icon_file", required_suffix=".icns")

    if bundle_identifier is not None:
        resolved_bundle_id = _normalize_explicit_bundle_id(bundle_identifier)
    elif fields["bundle_id"]:
        resolved_bundle_id = _normalize_explicit_bundle_id(str(fields["bundle_id"]))
    else:
        resolved_bundle_id = sanitize_bundle_identifier(app_id)

    resolved_version = (
        version
        or getattr(record, "version", None)
        or "0.0.0"
    )
    if not isinstance(resolved_version, str) or not resolved_version.strip():
        raise MacOSBundleError(f"invalid version: {resolved_version!r}")
    resolved_version = resolved_version.strip()

    plist: dict[str, Any] = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": resolved_display_name,
        "CFBundleName": resolved_display_name,
        "CFBundleIdentifier": resolved_bundle_id,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleExecutable": safe_exec,
        "CFBundlePackageType": "APPL",
        "CFBundleSignature": "????",
        "CFBundleVersion": resolved_version,
        "CFBundleShortVersionString": resolved_version,
        "CFBundleIconFile": safe_icon,
        "NSHighResolutionCapable": True,
        "LSUIElement": bool(fields["background_agent"]),
        "LuvatrixAppID": app_id,
    }

    protocol_version = getattr(manifest, "protocol_version", None)
    if isinstance(protocol_version, str) and protocol_version.strip():
        plist["LuvatrixProtocolVersion"] = protocol_version.strip()

    content_hash = getattr(record, "content_hash", None)
    if isinstance(content_hash, str) and content_hash.strip():
        plist["LuvatrixAppContentHash"] = content_hash.strip()

    install_mode = getattr(record, "mode", None)
    if isinstance(install_mode, str) and install_mode.strip():
        plist["LuvatrixInstallMode"] = install_mode.strip()

    schemes: list[str] = []
    for raw_scheme in fields["url_schemes"]:
        if not isinstance(raw_scheme, str) or not _URL_SCHEME_RE.fullmatch(raw_scheme):
            raise MacOSBundleError(f"invalid URL scheme: {raw_scheme!r}")
        schemes.append(raw_scheme.lower())
    if schemes:
        plist["CFBundleURLTypes"] = [
            {
                "CFBundleURLName": resolved_bundle_id,
                "CFBundleURLSchemes": schemes,
                "CFBundleTypeRole": "Editor",
            }
        ]

    return plist


def serialize_info_plist(plist_data: Mapping[str, Any]) -> bytes:
    """Serialize an ``Info.plist`` dictionary to canonical XML bytes via ``plistlib``."""
    return plistlib.dumps(dict(plist_data), fmt=plistlib.FMT_XML, sort_keys=True)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _generate_default_png_bytes(size: int = 128) -> bytes:
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    bg = bytes((24, 28, 44, 255))
    accent = bytes((96, 165, 250, 255))
    margin = size // 6
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter type 0 (None)
        if margin <= y < size - margin:
            rows.extend(bg * margin)
            rows.extend(accent * (size - 2 * margin))
            rows.extend(bg * margin)
        else:
            rows.extend(bg * size)
    idat = zlib.compress(bytes(rows), level=6)
    return _PNG_SIGNATURE + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _wrap_png_as_icns(png_bytes: bytes) -> bytes:
    if not png_bytes.startswith(_PNG_SIGNATURE) or len(png_bytes) < 24:
        raise MacOSBundleError("invalid PNG bytes for .icns conversion")
    width, height = struct.unpack(">II", png_bytes[16:24])
    ostype = _PNG_SIZE_TO_OSTYPE.get(width if width == height else 128, b"ic07")
    chunk_len = 8 + len(png_bytes)
    total_len = 8 + chunk_len
    return _ICNS_MAGIC + struct.pack(">I", total_len) + ostype + struct.pack(">I", chunk_len) + png_bytes


def _is_valid_icns_bytes(data: bytes) -> bool:
    if len(data) < 16 or not data.startswith(_ICNS_MAGIC):
        return False
    declared_len = struct.unpack(">I", data[4:8])[0]
    return declared_len == len(data)


def build_minimal_icns_bytes() -> bytes:
    """Generate a minimal, valid macOS ``.icns`` icon payload using stdlib only."""
    return _wrap_png_as_icns(_generate_default_png_bytes(size=128))


def _resolve_safe_icon_path(app_dir: Path, icon_rel_path: str) -> Path:
    if not isinstance(icon_rel_path, str) or not icon_rel_path.strip():
        raise BundlePathEscapeError("icon path must be a non-empty relative path")
    if "\x00" in icon_rel_path:
        raise BundlePathEscapeError("icon path must not contain null bytes")
    if icon_rel_path == "~" or icon_rel_path.startswith(("~/", "~\\")):
        raise BundlePathEscapeError(f"icon path must be relative inside app_dir: {icon_rel_path!r}")
    if (
        icon_rel_path.startswith(("/", "\\"))
        or Path(icon_rel_path).is_absolute()
        or PurePosixPath(icon_rel_path).is_absolute()
        or PureWindowsPath(icon_rel_path).is_absolute()
        or bool(_WINDOWS_DRIVE_RE.match(icon_rel_path))
    ):
        raise BundlePathEscapeError(f"absolute icon path is not allowed: {icon_rel_path!r}")

    segments = [seg for seg in re.split(r"[\\/]+", icon_rel_path) if seg]
    if not segments or ".." in segments or all(seg == "." for seg in segments):
        raise BundlePathEscapeError(f"icon path escapes app_dir: {icon_rel_path!r}")

    resolved_root = app_dir.resolve(strict=True)
    current = resolved_root
    for segment in segments:
        if segment == ".":
            continue
        current = current / segment
        if current.is_symlink():
            target = current.resolve(strict=False)
            if not target.is_relative_to(resolved_root):
                raise BundlePathEscapeError(
                    f"icon symlink escapes app directory: {icon_rel_path!r}"
                )

    candidate = resolved_root.joinpath(*segments)
    resolved_candidate = candidate.resolve(strict=False)
    if not resolved_candidate.is_relative_to(resolved_root) or resolved_candidate == resolved_root:
        raise BundlePathEscapeError(f"icon path escapes app directory: {icon_rel_path!r}")
    return resolved_candidate


def write_app_icon_icns(
    dest_path: str | Path,
    *,
    app_dir: str | Path | None = None,
    icon_rel_path: str | None = None,
) -> Path:
    """Write a valid ``.icns`` file to ``dest_path``.

    Validates ``icon_rel_path`` against path traversal and symlink escapes when
    provided, copies valid ``.icns`` or wraps valid ``.png`` icons, and falls
    back to a valid minimal generated ``.icns`` when no custom icon file exists.
    """
    target = Path(dest_path)
    icon_bytes: bytes | None = None

    if icon_rel_path is not None:
        if app_dir is None:
            # Validate lexical traversal/absolute paths even without app_dir.
            if (
                not isinstance(icon_rel_path, str)
                or "\x00" in icon_rel_path
                or icon_rel_path.startswith(("/", "\\", "~"))
                or ".." in re.split(r"[\\/]+", icon_rel_path)
                or bool(_WINDOWS_DRIVE_RE.match(icon_rel_path))
            ):
                raise BundlePathEscapeError(f"invalid icon path: {icon_rel_path!r}")
        else:
            app_root = Path(app_dir)
            if app_root.is_dir():
                resolved_icon = _resolve_safe_icon_path(app_root, icon_rel_path)
                if resolved_icon.exists():
                    if not resolved_icon.is_file():
                        raise BundlePathEscapeError(
                            f"icon path is not a regular file: {icon_rel_path!r}"
                        )
                    raw = resolved_icon.read_bytes()
                    if _is_valid_icns_bytes(raw):
                        icon_bytes = raw
                    elif raw.startswith(_PNG_SIGNATURE):
                        icon_bytes = _wrap_png_as_icns(raw)
            else:
                # Still enforce lexical validation if app_dir doesn't exist.
                if (
                    not isinstance(icon_rel_path, str)
                    or "\x00" in icon_rel_path
                    or icon_rel_path.startswith(("/", "\\", "~"))
                    or ".." in re.split(r"[\\/]+", icon_rel_path)
                    or bool(_WINDOWS_DRIVE_RE.match(icon_rel_path))
                ):
                    raise BundlePathEscapeError(f"invalid icon path: {icon_rel_path!r}")

    if icon_bytes is None:
        icon_bytes = build_minimal_icns_bytes()

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(icon_bytes)
    return target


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


def _set_bundle_executable_mode(path: Path) -> None:
    # macOS .app LaunchServices convention requires 0o755 (rwxr-xr-x) on Contents/MacOS/<exec>;
    # group/other are never granted write permission (narrow accepted exception for B103).
    os.chmod(path, 0o755)  # nosec B103


def _compile_native_launcher(
    output_path: Path,
    *,
    clang_path: str | Path | None = None,
    source_path: Path = LAUNCHER_SOURCE_PATH,
) -> int:
    if not source_path.is_file():
        raise LauncherBuildError(f"native launcher source not found: {source_path}")

    compiler = str(clang_path) if clang_path is not None else shutil.which("clang")
    if not compiler or not Path(compiler).is_file() or not os.access(compiler, os.X_OK):
        raise LauncherBuildError(f"clang compiler not available: {compiler!r}")

    cmd = [
        compiler,
        "-Os",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-o",
        str(output_path),
        str(source_path),
    ]
    # Fixed argv invocation of validated clang binary with shell=False.
    proc = subprocess.run(  # nosec B603
        cmd,
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise LauncherBuildError(f"clang failed to compile native launcher: {detail}")

    if not output_path.is_file():
        raise LauncherBuildError("clang reported success but did not produce launcher binary")

    size = output_path.stat().st_size
    if size <= 0 or size >= MAX_COMPILED_LAUNCHER_BYTES:
        raise LauncherBuildError(
            f"compiled native launcher size ({size} bytes) must be < {MAX_COMPILED_LAUNCHER_BYTES} bytes"
        )
    _set_bundle_executable_mode(output_path)
    return size


_POSIX_STUB_PY_EXEC = (
    "import json, os, re, stat, sys\n"
    "cfg_path = sys.argv[1]\n"
    "fwd_args = [a for a in sys.argv[2:] if not a.startswith('-psn_')]\n"
    "lst = os.lstat(cfg_path)\n"
    "if not stat.S_ISREG(lst.st_mode) or lst.st_size > 65536:\n"
    "    sys.stderr.write('luvatrix-launcher: invalid launcher config file\\n')\n"
    "    sys.exit(1)\n"
    "with open(cfg_path, 'r', encoding='utf-8') as fh:\n"
    "    cfg = json.load(fh)\n"
    "if not isinstance(cfg, dict):\n"
    "    sys.exit(1)\n"
    "app_id = cfg.get('app_id', '')\n"
    "if not isinstance(app_id, str) or '..' in app_id or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?', app_id):\n"
    "    sys.stderr.write('luvatrix-launcher: invalid app_id\\n')\n"
    "    sys.exit(1)\n"
    "def _valid_abs(p):\n"
    "    if not isinstance(p, str) or not p.startswith('/') or '\\x00' in p:\n"
    "        return False\n"
    "    if any(ord(c) < 32 or ord(c) == 127 for c in p):\n"
    "        return False\n"
    "    return '..' not in [s for s in p.split('/') if s]\n"
    "runtime_exe = cfg.get('runtime_executable', '')\n"
    "if not _valid_abs(runtime_exe):\n"
    "    sys.stderr.write('luvatrix-launcher: invalid runtime_executable\\n')\n"
    "    sys.exit(1)\n"
    "st = os.stat(runtime_exe)\n"
    "if not stat.S_ISREG(st.st_mode) or not os.access(runtime_exe, os.X_OK):\n"
    "    sys.stderr.write('luvatrix-launcher: runtime_executable not executable\\n')\n"
    "    sys.exit(127)\n"
    "install_root = cfg.get('install_root')\n"
    "if install_root:\n"
    "    if not _valid_abs(install_root):\n"
    "        sys.stderr.write('luvatrix-launcher: invalid install_root\\n')\n"
    "        sys.exit(1)\n"
    "    os.environ.setdefault('LUVATRIX_INSTALL_ROOT', install_root)\n"
    "r_args = cfg.get('runtime_args', [])\n"
    "e_args = cfg.get('extra_args', [])\n"
    "if not isinstance(r_args, list) or not all(isinstance(x, str) for x in r_args):\n"
    "    sys.exit(1)\n"
    "if not isinstance(e_args, list) or not all(isinstance(x, str) for x in e_args):\n"
    "    sys.exit(1)\n"
    "argv = [runtime_exe, *r_args, 'run-app', '--installed', app_id, *e_args, *fwd_args]\n"
    "os.execv(runtime_exe, argv)\n"
)


def _write_posix_launcher_stub(output_path: Path) -> int:
    stub = (
        "#!/bin/sh\n"
        "set -eu\n"
        'SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"\n'
        'CONFIG_PATH="$SCRIPT_DIR/../Resources/'
        + MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME
        + '"\n'
        'if [ -L "$CONFIG_PATH" ] || [ ! -f "$CONFIG_PATH" ]; then\n'
        '  echo "luvatrix-launcher: invalid or missing launcher config" >&2\n'
        "  exit 1\n"
        "fi\n"
        'if command -v python3 >/dev/null 2>&1; then\n'
        '  PY_BIN="$(command -v python3)"\n'
        'elif [ -x /usr/bin/python3 ]; then\n'
        '  PY_BIN="/usr/bin/python3"\n'
        "else\n"
        '  echo "luvatrix-launcher: python3 not found for POSIX launcher stub" >&2\n'
        "  exit 127\n"
        "fi\n"
        'exec "$PY_BIN" -c '
        + _posix_single_quote(_POSIX_STUB_PY_EXEC)
        + ' "$CONFIG_PATH" "$@"\n'
    )
    output_path.write_text(stub, encoding="utf-8")
    _set_bundle_executable_mode(output_path)
    return output_path.stat().st_size


def _posix_single_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def _remove_readonly_and_retry(func: Any, path: str, _exc: BaseException) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    func(path)


def _safe_rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_remove_readonly_and_retry)


def _has_render_arg(args: Sequence[str]) -> bool:
    return any(arg == "--render" or arg.startswith("--render=") for arg in args)


def resolve_macos_bundle_extra_args(
    extra_args: Sequence[str] | None = None,
    *,
    default_render: str | None = DEFAULT_MACOS_RENDER,
) -> list[str]:
    """Return bundle ``extra_args``, defaulting to ``--render macos-metal`` unless overridden."""
    resolved = list(extra_args) if extra_args is not None else []
    if default_render and not _has_render_arg(resolved):
        resolved = ["--render", default_render, *resolved]
    return resolved


def generate_macos_app_bundle(
    manifest: Any,
    record: Any = None,
    *,
    applications_dir: str | Path | None = None,
    runtime_executable: str | Path | None = None,
    runtime_args: Sequence[str] = (),
    extra_args: Sequence[str] | None = None,
    install_root: str | Path | None = None,
    app_dir: str | Path | None = None,
    display_name: str | None = None,
    bundle_identifier: str | None = None,
    version: str | None = None,
    executable_name: str = DEFAULT_EXECUTABLE_NAME,
    icon_filename: str = DEFAULT_ICON_FILENAME,
    compile_launcher: bool | None = None,
    clang_path: str | Path | None = None,
    platform_name: str | None = None,
) -> MacOSBundleResult:
    """Atomically stage and install a macOS ``.app`` bundle for a Luvatrix app.

    On macOS with ``clang`` available (or when ``compile_launcher=True``), compiles
    ``launcher.c`` into a tiny native executable (<100 KB). Otherwise emits a safe
    POSIX launcher stub backed by the same ``Contents/Resources/luvatrix-app.json``.
    """
    plist_dict = build_info_plist(
        manifest,
        record,
        display_name=display_name,
        bundle_identifier=bundle_identifier,
        version=version,
        executable_name=executable_name,
        icon_file=icon_filename,
    )
    app_id = str(plist_dict["LuvatrixAppID"])
    resolved_display_name = str(plist_dict["CFBundleDisplayName"])
    resolved_bundle_id = str(plist_dict["CFBundleIdentifier"])
    safe_exec = str(plist_dict["CFBundleExecutable"])
    safe_icon = str(plist_dict["CFBundleIconFile"])

    if runtime_executable is None:
        resolved_runtime_exe, default_runtime_args = _resolve_default_runtime()
        resolved_runtime_args = list(runtime_args) if runtime_args else list(default_runtime_args)
    else:
        resolved_runtime_exe = _validate_abs_path_string(runtime_executable, "runtime_executable")
        resolved_runtime_args = list(runtime_args)

    for idx, arg in enumerate(resolved_runtime_args):
        if not isinstance(arg, str) or "\x00" in arg:
            raise MacOSBundleError(f"runtime_args[{idx}] must be a string without null bytes")

    raw_extra_args = list(extra_args) if extra_args is not None else []
    for idx, arg in enumerate(raw_extra_args):
        if not isinstance(arg, str) or "\x00" in arg:
            raise MacOSBundleError(f"extra_args[{idx}] must be a string without null bytes")
    resolved_extra_args = resolve_macos_bundle_extra_args(raw_extra_args)

    resolved_install_root: str | None = None
    if install_root is not None:
        resolved_install_root = _validate_abs_path_string(
            Path(install_root).resolve(strict=False),
            "install_root",
        )

    effective_app_dir: Path | None = None
    if app_dir is not None:
        effective_app_dir = Path(app_dir)
    elif record is not None:
        rec_dir = getattr(record, "effective_app_dir", None) or getattr(record, "app_dir", None)
        if rec_dir is not None:
            effective_app_dir = Path(rec_dir)

    install_fields = _extract_install_fields(manifest, record)
    icon_rel_path: str | None = (
        str(install_fields["icon"]) if install_fields["icon"] is not None else None
    )

    apps_dir_path = (
        Path(applications_dir)
        if applications_dir is not None
        else default_macos_applications_dir()
    )
    resolved_apps_dir = apps_dir_path.resolve(strict=False)
    bundle_name = f"{resolved_display_name}.app"
    bundle_path = resolved_apps_dir / bundle_name

    if bundle_path.is_symlink():
        raise BundlePathEscapeError(
            f"refusing to overwrite symlink bundle path: {bundle_path}"
        )
    if bundle_path.resolve(strict=False).parent != resolved_apps_dir:
        raise BundlePathEscapeError(
            f"bundle path escapes applications_dir: {bundle_path}"
        )
    if bundle_path.exists() and not bundle_path.is_dir():
        raise MacOSBundleError(f"target bundle path exists and is not a directory: {bundle_path}")

    plat = (platform_name if platform_name is not None else sys.platform).lower()
    should_compile = False
    if compile_launcher is True:
        should_compile = True
    elif compile_launcher is False:
        should_compile = False
    elif plat in ("darwin", "macos"):
        candidate_clang = str(clang_path) if clang_path is not None else shutil.which("clang")
        should_compile = bool(
            candidate_clang and Path(candidate_clang).is_file() and os.access(candidate_clang, os.X_OK)
        )

    # Validate compiler availability up front when explicitly requested so we don't even create apps_dir on failure.
    if should_compile:
        candidate_clang = str(clang_path) if clang_path is not None else shutil.which("clang")
        if not candidate_clang or not Path(candidate_clang).is_file() or not os.access(candidate_clang, os.X_OK):
            raise LauncherBuildError(f"clang compiler not available: {candidate_clang!r}")

    resolved_apps_dir.mkdir(parents=True, exist_ok=True)
    stage_parent = Path(
        tempfile.mkdtemp(prefix=".luvatrix-bundle-", suffix=".tmp", dir=resolved_apps_dir)
    )
    backup_parent: Path | None = None
    try:
        staged_bundle = stage_parent / bundle_name
        contents_dir = staged_bundle / "Contents"
        macos_dir = contents_dir / "MacOS"
        resources_dir = contents_dir / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        resources_dir.mkdir(parents=True, exist_ok=True)

        (contents_dir / "PkgInfo").write_bytes(b"APPL????")
        (contents_dir / "Info.plist").write_bytes(serialize_info_plist(plist_dict))

        launcher_config = {
            "schema_version": MACOS_LAUNCHER_SCHEMA_VERSION,
            "app_id": app_id,
            "bundle_id": resolved_bundle_id,
            "display_name": resolved_display_name,
            "content_hash": getattr(record, "content_hash", None),
            "runtime_executable": resolved_runtime_exe,
            "runtime_args": resolved_runtime_args,
            "extra_args": resolved_extra_args,
            "install_root": resolved_install_root,
        }
        config_path = resources_dir / MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME
        config_path.write_text(
            json.dumps(launcher_config, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        write_app_icon_icns(
            resources_dir / safe_icon,
            app_dir=effective_app_dir,
            icon_rel_path=icon_rel_path,
        )

        staged_exec = macos_dir / safe_exec
        if should_compile:
            launcher_size = _compile_native_launcher(staged_exec, clang_path=clang_path)
            launcher_kind: Literal["native", "posix_stub"] = "native"
        else:
            launcher_size = _write_posix_launcher_stub(staged_exec)
            launcher_kind = "posix_stub"

        if bundle_path.exists():
            backup_parent = Path(
                tempfile.mkdtemp(
                    prefix=".luvatrix-bundle-old-",
                    suffix=".tmp",
                    dir=resolved_apps_dir,
                )
            )
            backup_target = backup_parent / "prev.app"
            os.rename(bundle_path, backup_target)
            try:
                os.rename(staged_bundle, bundle_path)
            except OSError:
                if not bundle_path.exists() and backup_target.exists():
                    os.rename(backup_target, bundle_path)
                raise
            _safe_rmtree(backup_parent)
            backup_parent = None
        else:
            os.rename(staged_bundle, bundle_path)
    finally:
        if stage_parent.exists():
            _safe_rmtree(stage_parent)
        if backup_parent is not None and backup_parent.exists():
            _safe_rmtree(backup_parent)

    return MacOSBundleResult(
        app_id=app_id,
        bundle_id=resolved_bundle_id,
        display_name=resolved_display_name,
        bundle_path=bundle_path,
        info_plist_path=bundle_path / "Contents" / "Info.plist",
        executable_path=bundle_path / "Contents" / "MacOS" / safe_exec,
        launcher_config_path=bundle_path / "Contents" / "Resources" / MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME,
        icon_path=bundle_path / "Contents" / "Resources" / safe_icon,
        pkginfo_path=bundle_path / "Contents" / "PkgInfo",
        launcher_kind=launcher_kind,
        launcher_size_bytes=launcher_size,
    )


def remove_macos_app_bundle(
    bundle_path: str | Path,
    *,
    applications_dir: str | Path | None = None,
    missing_ok: bool = True,
) -> bool:
    """Safely remove a generated macOS ``.app`` bundle without following symlinks."""
    raw_path = Path(bundle_path)
    if ".." in raw_path.parts:
        raise BundlePathEscapeError(f"bundle_path must not contain '..': {bundle_path}")
    if raw_path.suffix != ".app":
        raise BundlePathEscapeError(f"refusing to remove non-.app bundle path: {bundle_path}")
    if raw_path.is_symlink():
        raise BundlePathEscapeError(f"refusing to remove symlink bundle path: {bundle_path}")

    resolved_target = raw_path.resolve(strict=False)
    if applications_dir is not None:
        resolved_apps = Path(applications_dir).resolve(strict=False)
        if not resolved_target.is_relative_to(resolved_apps) or resolved_target == resolved_apps:
            raise BundlePathEscapeError(
                f"refusing to remove bundle outside applications_dir: {bundle_path}"
            )

    if not raw_path.exists():
        if missing_ok:
            return False
        raise FileNotFoundError(f"macOS app bundle not found: {raw_path}")

    if not raw_path.is_dir():
        raise MacOSBundleError(f"bundle path is not a directory: {raw_path}")

    if applications_dir is None and not (raw_path / "Contents" / "Info.plist").is_file():
        raise BundlePathEscapeError(
            f"refusing to remove directory without Contents/Info.plist: {raw_path}"
        )

    _safe_rmtree(raw_path)
    return True


__all__ = [
    "BundlePathEscapeError",
    "DEFAULT_BUNDLE_ID_PREFIX",
    "DEFAULT_EXECUTABLE_NAME",
    "DEFAULT_ICON_FILENAME",
    "DEFAULT_MACOS_RENDER",
    "LAUNCHER_SOURCE_PATH",
    "LauncherBuildError",
    "MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME",
    "MACOS_LAUNCHER_SCHEMA_VERSION",
    "MAX_COMPILED_LAUNCHER_BYTES",
    "MacOSBundleError",
    "MacOSBundleResult",
    "build_info_plist",
    "build_minimal_icns_bytes",
    "default_macos_applications_dir",
    "generate_macos_app_bundle",
    "remove_macos_app_bundle",
    "resolve_macos_bundle_extra_args",
    "sanitize_bundle_identifier",
    "serialize_info_plist",
    "write_app_icon_icns",
]
