"""Optional macOS ``codesign`` hook, hardened-runtime entitlements, and clean-env launch verification.

Stdlib-only module with zero eager macOS/PyObjC or ``torch`` imports.
All subprocess invocations use ``shell=False`` with explicit argv sequences.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
# subprocess is invoked strictly with shell=False and explicit argv lists.
import subprocess  # nosec B404
import sys
import tempfile
from typing import Any

from luvatrix_core.install.macos_bundle import MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME
from luvatrix_core.install.package_sync import PackageSyncError, verify_pruned_runtime
from luvatrix_core.install.snapshot import is_valid_sha256_hex, verify_snapshot_integrity

ENTITLEMENT_ALLOW_JIT = "com.apple.security.cs.allow-jit"
ENTITLEMENT_ALLOW_UNSIGNED_MEMORY = "com.apple.security.cs.allow-unsigned-executable-memory"
ENTITLEMENT_ALLOW_DYLD_ENV = "com.apple.security.cs.allow-dyld-environment-variables"
ENTITLEMENT_DISABLE_LIBRARY_VALIDATION = "com.apple.security.cs.disable-library-validation"
ENTITLEMENT_NETWORK_CLIENT = "com.apple.security.network.client"

_ENTITLEMENT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_RENDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_WINDOWS_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_MAX_IDENTITY_LENGTH = 512
_MAX_LAUNCHER_CONFIG_BYTES = 65536
_MINIMAL_POSIX_SYSTEM_DIRS: tuple[Path, ...] = (
    Path("/usr/bin"),
    Path("/bin"),
    Path("/usr/sbin"),
    Path("/sbin"),
)

CodesignRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


class CodesignError(RuntimeError):
    """Raised when macOS bundle code signing, entitlement validation, or verification fails."""


class CleanEnvVerificationError(RuntimeError):
    """Raised when a standalone ``.app`` bundle fails clean-environment launch verification."""


@dataclass(frozen=True)
class CodesignOptions:
    """Configuration options for macOS ``codesign`` execution and verification."""

    identity: str
    hardened_runtime: bool = True
    timestamp: bool = True
    deep: bool = True
    entitlements_xml: bytes | None = None
    verify: bool = True


@dataclass(frozen=True)
class CodesignResult:
    """Structured result returned by ``sign_macos_app_bundle``."""

    bundle_path: Path
    identity: str
    hardened_runtime: bool
    timestamp: bool
    deep: bool
    verified: bool
    entitlements_applied: bool
    sign_command: tuple[str, ...]
    verify_command: tuple[str, ...] | None = None
    sign_stdout: str = ""
    sign_stderr: str = ""
    verify_stdout: str = ""
    verify_stderr: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_path": str(self.bundle_path),
            "identity": self.identity,
            "hardened_runtime": self.hardened_runtime,
            "timestamp": self.timestamp,
            "deep": self.deep,
            "verified": self.verified,
            "entitlements_applied": self.entitlements_applied,
            "sign_command": list(self.sign_command),
            "verify_command": list(self.verify_command) if self.verify_command is not None else None,
        }


@dataclass(frozen=True)
class CleanEnvVerificationResult:
    """Structured result returned by ``verify_clean_env_standalone_launch``."""

    bundle_path: Path
    app_id: str
    executable_path: Path
    snapshot_sha256: str
    standalone: bool
    sandbox_required: bool
    returncode: int
    render: str
    ticks: int
    bundled_runtime_dir: Path
    resolved_runtime_module: Path
    scrubbed_env_keys: tuple[str, ...]
    stdout: str
    stderr: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_path": str(self.bundle_path),
            "app_id": self.app_id,
            "executable_path": str(self.executable_path),
            "snapshot_sha256": self.snapshot_sha256,
            "standalone": self.standalone,
            "sandbox_required": self.sandbox_required,
            "returncode": self.returncode,
            "render": self.render,
            "ticks": self.ticks,
            "bundled_runtime_dir": str(self.bundled_runtime_dir),
            "resolved_runtime_module": str(self.resolved_runtime_module),
            "scrubbed_env_keys": list(self.scrubbed_env_keys),
        }


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise CodesignError(f"{name} must be a bool, got {type(value).__name__}")
    return value


def build_entitlements_plist(
    *,
    allow_jit: bool = False,
    allow_unsigned_memory: bool = False,
    allow_dyld_env: bool = False,
    allow_network_client: bool = False,
    extra_entitlements: Mapping[str, Any] | None = None,
) -> bytes:
    """Build an XML entitlements plist enforcing least-privilege hardened-runtime defaults."""
    entitlements: dict[str, Any] = {
        ENTITLEMENT_ALLOW_JIT: _require_bool(allow_jit, "allow_jit"),
        ENTITLEMENT_ALLOW_UNSIGNED_MEMORY: _require_bool(
            allow_unsigned_memory,
            "allow_unsigned_memory",
        ),
        ENTITLEMENT_ALLOW_DYLD_ENV: _require_bool(allow_dyld_env, "allow_dyld_env"),
        ENTITLEMENT_DISABLE_LIBRARY_VALIDATION: False,
        ENTITLEMENT_NETWORK_CLIENT: _require_bool(allow_network_client, "allow_network_client"),
    }

    if extra_entitlements is not None:
        if not isinstance(extra_entitlements, Mapping):
            raise CodesignError("extra_entitlements must be a mapping")
        for key, value in extra_entitlements.items():
            if not isinstance(key, str) or not _ENTITLEMENT_KEY_RE.fullmatch(key):
                raise CodesignError(f"invalid entitlement key: {key!r}")
            entitlements[key] = value

    try:
        return plistlib.dumps(entitlements, fmt=plistlib.FMT_XML, sort_keys=True)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CodesignError(f"failed to serialize entitlements plist: {exc}") from exc


def validate_codesign_identity(identity: str) -> str:
    """Validate a macOS ``codesign --sign`` identity string against flag/control injection."""
    if not isinstance(identity, str):
        raise CodesignError("codesign identity must be a string")
    if not identity or not identity.strip():
        raise CodesignError("codesign identity must be a non-empty string")
    if identity != identity.strip():
        raise CodesignError("codesign identity must not have leading or trailing whitespace")
    if len(identity) > _MAX_IDENTITY_LENGTH:
        raise CodesignError(f"codesign identity exceeds maximum length ({_MAX_IDENTITY_LENGTH})")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in identity):
        raise CodesignError("codesign identity must not contain null or control characters")
    if identity.startswith("-") and identity != "-":
        raise CodesignError(
            "codesign identity must not start with '-' (only exact '-' is allowed for ad-hoc signing)"
        )
    return identity


def _validate_entitlements_xml(entitlements_xml: bytes) -> bytes:
    if not isinstance(entitlements_xml, bytes) or not entitlements_xml:
        raise CodesignError("entitlements_xml must be non-empty XML plist bytes")
    try:
        parsed = plistlib.loads(entitlements_xml)
    except Exception as exc:
        raise CodesignError(f"entitlements_xml is not a valid plist: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CodesignError("entitlements_xml plist root must be a dict")
    return entitlements_xml


def _default_codesign_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    argv = list(cmd)
    try:
        return subprocess.run(  # nosec B603
            argv,
            capture_output=True,
            text=True,
            check=False,
            shell=False,
            timeout=120.0,
        )
    except FileNotFoundError as exc:
        raise CodesignError(f"codesign binary not found: {argv[0]!r}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise CodesignError(f"codesign invocation failed: {exc}") from exc


def _invoke_runner(
    runner: CodesignRunner,
    cmd: Sequence[str],
    *,
    stage: str,
) -> subprocess.CompletedProcess[str]:
    try:
        proc = runner(cmd)
    except CodesignError:
        raise
    except FileNotFoundError as exc:
        raise CodesignError(f"codesign binary not found during {stage}: {exc}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise CodesignError(f"codesign {stage} execution failed: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        suffix = f": {detail}" if detail else ""
        raise CodesignError(f"codesign {stage} failed (exit {proc.returncode}){suffix}")
    return proc


def sign_macos_app_bundle(
    bundle_path: str | Path,
    options: CodesignOptions,
    *,
    runner: CodesignRunner | None = None,
    platform: str | None = None,
) -> CodesignResult:
    """Code-sign a macOS ``.app`` bundle and optionally verify with ``--verify --deep --strict``.

    Fail-closed: raises ``CodesignError`` on non-darwin platforms (unless an injectable
    ``runner`` is supplied for tests), missing ``codesign`` binary, invalid identity,
    or non-zero exit from signing or verification.
    """
    if not isinstance(options, CodesignOptions):
        raise CodesignError("options must be a CodesignOptions instance")

    identity = validate_codesign_identity(options.identity)
    hardened_runtime = _require_bool(options.hardened_runtime, "hardened_runtime")
    timestamp = _require_bool(options.timestamp, "timestamp")
    deep = _require_bool(options.deep, "deep")
    verify = _require_bool(options.verify, "verify")
    entitlements_bytes = (
        _validate_entitlements_xml(options.entitlements_xml)
        if options.entitlements_xml is not None
        else None
    )

    raw_bundle = Path(bundle_path)
    if raw_bundle.is_symlink():
        raise CodesignError(f"refusing to codesign symlink bundle path: {raw_bundle}")
    if not raw_bundle.exists():
        raise CodesignError(f"bundle path does not exist: {raw_bundle}")
    if not raw_bundle.is_dir():
        raise CodesignError(f"bundle path is not a directory: {raw_bundle}")
    resolved_bundle = raw_bundle.resolve(strict=True)

    effective_platform = sys.platform if platform is None else platform
    if runner is None:
        if effective_platform != "darwin":
            raise CodesignError(
                f"macOS codesign requires darwin platform (current: {effective_platform!r})"
            )
        codesign_bin = shutil.which("codesign")
        if not codesign_bin:
            raise CodesignError("codesign binary not found in PATH")
        active_runner: CodesignRunner = _default_codesign_runner
    else:
        codesign_bin = "codesign"
        active_runner = runner

    with tempfile.TemporaryDirectory(prefix="luvatrix-codesign-") as tmp_dir:
        entitlements_path: Path | None = None
        if entitlements_bytes is not None:
            entitlements_path = Path(tmp_dir) / "entitlements.plist"
            entitlements_path.write_bytes(entitlements_bytes)
            if os.name == "posix":
                os.chmod(entitlements_path, 0o600)

        sign_cmd: list[str] = [codesign_bin, "--force"]
        if deep:
            sign_cmd.append("--deep")
        if hardened_runtime:
            sign_cmd.extend(["--options", "runtime"])
        if timestamp:
            sign_cmd.append("--timestamp")
        sign_cmd.extend(["--sign", identity])
        if entitlements_path is not None:
            sign_cmd.extend(["--entitlements", str(entitlements_path)])
        sign_cmd.append(str(resolved_bundle))

        sign_proc = _invoke_runner(active_runner, sign_cmd, stage="sign")

    verify_cmd: tuple[str, ...] | None = None
    verify_stdout = ""
    verify_stderr = ""
    if verify:
        verify_list = [codesign_bin, "--verify", "--deep", "--strict", str(resolved_bundle)]
        verify_proc = _invoke_runner(active_runner, verify_list, stage="verify")
        verify_cmd = tuple(verify_list)
        verify_stdout = verify_proc.stdout or ""
        verify_stderr = verify_proc.stderr or ""

    return CodesignResult(
        bundle_path=resolved_bundle,
        identity=identity,
        hardened_runtime=hardened_runtime,
        timestamp=timestamp,
        deep=deep,
        verified=verify,
        entitlements_applied=entitlements_bytes is not None,
        sign_command=tuple(sign_cmd),
        verify_command=verify_cmd,
        sign_stdout=sign_proc.stdout or "",
        sign_stderr=sign_proc.stderr or "",
        verify_stdout=verify_stdout,
        verify_stderr=verify_stderr,
    )


def build_codesign_hook(
    options: CodesignOptions,
    *,
    runner: CodesignRunner | None = None,
    platform: str | None = None,
) -> Callable[[Path, dict[str, Any]], CodesignResult]:
    """Build a pre-promotion ``codesign_hook`` compatible with ``export_standalone_app``."""
    if not isinstance(options, CodesignOptions):
        raise CodesignError("options must be a CodesignOptions instance")
    validate_codesign_identity(options.identity)

    def _hook(staged_bundle: Path, _metadata: dict[str, Any]) -> CodesignResult:
        return sign_macos_app_bundle(
            staged_bundle,
            options,
            runner=runner,
            platform=platform,
        )

    return _hook


def _detect_forbidden_host_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    candidate_repo = Path(__file__).resolve().parents[2]
    if (candidate_repo / "pyproject.toml").is_file() and (candidate_repo / "luvatrix_core").is_dir():
        roots.append(candidate_repo)
    try:
        cwd = Path.cwd().resolve(strict=False)
    except OSError:
        cwd = None
    if cwd is not None and (cwd / "luvatrix_core").is_dir() and cwd not in roots:
        roots.append(cwd)
    return tuple(roots)


def _is_inside_any(path: Path, roots: Sequence[Path]) -> bool:
    for root in roots:
        if path == root or path.is_relative_to(root):
            return True
    return False


def _find_host_absolute_path_in_value(
    value: Any,
    *,
    path_label: str,
    forbidden_roots: Sequence[Path],
) -> str | None:
    if isinstance(value, str):
        if (
            value.startswith("/")
            or value == "~"
            or value.startswith("~/")
            or bool(_WINDOWS_ABS_PATH_RE.match(value))
            or "file://" in value
        ):
            return f"{path_label} contains host absolute path: {value!r}"
        for root in forbidden_roots:
            root_str = str(root)
            if root_str and root_str in value:
                return f"{path_label} contains host repository path: {value!r}"
        return None
    if isinstance(value, dict):
        for k, v in value.items():
            key_issue = _find_host_absolute_path_in_value(
                k,
                path_label=f"{path_label}.<key>",
                forbidden_roots=forbidden_roots,
            )
            if key_issue is not None:
                return key_issue
            val_issue = _find_host_absolute_path_in_value(
                v,
                path_label=f"{path_label}.{k}",
                forbidden_roots=forbidden_roots,
            )
            if val_issue is not None:
                return val_issue
        return None
    if isinstance(value, list):
        for idx, item in enumerate(value):
            item_issue = _find_host_absolute_path_in_value(
                item,
                path_label=f"{path_label}[{idx}]",
                forbidden_roots=forbidden_roots,
            )
            if item_issue is not None:
                return item_issue
    return None


def _resolve_bundle_relpath(resources_dir: Path, relpath: Any, label: str) -> Path:
    if not isinstance(relpath, str) or not relpath:
        raise CleanEnvVerificationError(f"luvatrix-app.json missing valid {label}")
    if relpath.startswith("/") or "\\" in relpath or "\x00" in relpath:
        raise CleanEnvVerificationError(f"luvatrix-app.json {label} must be a relative POSIX path")
    parts = relpath.split("/")
    if any(not p or p in (".", "..") for p in parts):
        raise CleanEnvVerificationError(f"luvatrix-app.json {label} contains unsafe traversal: {relpath!r}")
    candidate = resources_dir.joinpath(*parts)
    if candidate.is_symlink() or not candidate.is_dir():
        raise CleanEnvVerificationError(f"bundled {label} directory missing or invalid: {candidate}")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(resources_dir):
        raise CleanEnvVerificationError(f"bundled {label} escapes Contents/Resources: {resolved}")
    return resolved


def _resolve_clean_python_executable(forbidden_roots: Sequence[Path]) -> Path:
    candidates: list[Path] = []
    resolved_current = Path(sys.executable).resolve(strict=False)
    candidates.append(resolved_current)

    base_bin = Path(sys.base_prefix).resolve(strict=False) / "bin"
    for name in ("python3.14", "python3.14t", "python3", "python"):
        candidates.append(base_bin / name)

    for candidate in candidates:
        if (
            candidate.is_file()
            and os.access(candidate, os.X_OK)
            and not _is_inside_any(candidate.resolve(strict=False), forbidden_roots)
        ):
            return candidate.resolve(strict=True)

    # Fallback only if Python itself is installed inside the repo tree.
    if resolved_current.is_file() and os.access(resolved_current, os.X_OK):
        return resolved_current
    raise CleanEnvVerificationError("could not locate an executable Python 3 interpreter for clean-env launch")


def _build_scrubbed_launch_env(
    *,
    isolated_home: Path,
    isolated_tmp: Path,
    python_bin: Path,
    forbidden_roots: Sequence[Path],
) -> dict[str, str]:
    path_dirs: list[str] = []

    python_dir = python_bin.parent.resolve(strict=False)
    node_which = shutil.which("node")
    node_dir = Path(node_which).parent.resolve(strict=False) if node_which else None

    for candidate in (python_dir, node_dir, *_MINIMAL_POSIX_SYSTEM_DIRS):
        if candidate is None:
            continue
        if not candidate.is_absolute():
            continue
        if _is_inside_any(candidate, forbidden_roots):
            continue
        cand_str = str(candidate)
        if cand_str not in path_dirs:
            path_dirs.append(cand_str)

    env: dict[str, str] = {
        "PATH": os.pathsep.join(path_dirs),
        "HOME": str(isolated_home),
        "TMPDIR": str(isolated_tmp),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }

    # Prefer PATH discovery (python3.14 / python3); only set LUVATRIX_PYTHON if neither exists in python_dir.
    if not (python_dir / "python3.14").is_file() and not (python_dir / "python3").is_file():
        if not _is_inside_any(python_bin, forbidden_roots):
            env["LUVATRIX_PYTHON"] = str(python_bin)

    return env


def verify_clean_env_standalone_launch(
    bundle_path: str | Path,
    *,
    render: str = "headless",
    ticks: int = 1,
    timeout_s: float = 30.0,
) -> CleanEnvVerificationResult:
    """Verify a standalone ``.app`` bundle by launching it inside a strictly scrubbed environment.

    Validates ``Contents/Resources/luvatrix-app.json`` (``standalone=True``,
    ``sandbox_required=True``, valid ``snapshot_sha256`` matching ``Contents/Resources/app``,
    zero host absolute paths), verifies the pruned runtime tree, launches
    ``Contents/MacOS/<Executable>`` with isolated ``HOME``/``TMPDIR``/``cwd`` and zero
    inherited ``PYTHONPATH``/``VIRTUAL_ENV``/``UV_*``/repo paths, and confirms the
    bundled ``Contents/Resources/runtime`` is used rather than the host repo checkout.
    """
    if not isinstance(render, str) or not _SAFE_RENDER_RE.fullmatch(render):
        raise CleanEnvVerificationError(f"invalid render target: {render!r}")
    if isinstance(ticks, bool) or not isinstance(ticks, int) or ticks < 1:
        raise CleanEnvVerificationError(f"ticks must be a positive integer, got {ticks!r}")
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
    ):
        raise CleanEnvVerificationError(f"timeout_s must be a positive finite number, got {timeout_s!r}")

    raw_bundle = Path(bundle_path)
    if raw_bundle.is_symlink() or not raw_bundle.is_dir():
        raise CleanEnvVerificationError(f"bundle_path must be an existing .app directory: {raw_bundle}")
    resolved_bundle = raw_bundle.resolve(strict=True)

    contents_dir = resolved_bundle / "Contents"
    info_plist_path = contents_dir / "Info.plist"
    if info_plist_path.is_symlink() or not info_plist_path.is_file():
        raise CleanEnvVerificationError(f"missing Contents/Info.plist: {info_plist_path}")
    try:
        plist_data = plistlib.loads(info_plist_path.read_bytes())
    except Exception as exc:
        raise CleanEnvVerificationError(f"invalid Contents/Info.plist: {exc}") from exc
    if not isinstance(plist_data, dict):
        raise CleanEnvVerificationError("Contents/Info.plist root must be a dict")

    exec_name = plist_data.get("CFBundleExecutable")
    if not isinstance(exec_name, str) or not _SAFE_FILENAME_RE.fullmatch(exec_name):
        raise CleanEnvVerificationError(f"invalid CFBundleExecutable in Info.plist: {exec_name!r}")

    executable_path = contents_dir / "MacOS" / exec_name
    if executable_path.is_symlink() or not executable_path.is_file():
        raise CleanEnvVerificationError(f"missing bundle executable: {executable_path}")
    if os.name == "posix" and not os.access(executable_path, os.X_OK):
        raise CleanEnvVerificationError(f"bundle executable is not executable: {executable_path}")

    resources_dir = contents_dir / "Resources"
    if resources_dir.is_symlink() or not resources_dir.is_dir():
        raise CleanEnvVerificationError(f"missing Contents/Resources directory: {resources_dir}")
    resolved_resources = resources_dir.resolve(strict=True)

    config_path = resolved_resources / MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME
    try:
        cfg_stat = os.lstat(config_path)
    except OSError as exc:
        raise CleanEnvVerificationError(f"missing {MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME}: {config_path}") from exc
    if not stat.S_ISREG(cfg_stat.st_mode) or cfg_stat.st_size > _MAX_LAUNCHER_CONFIG_BYTES:
        raise CleanEnvVerificationError(f"invalid {MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME}: {config_path}")

    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CleanEnvVerificationError(f"corrupt {MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME}: {exc}") from exc
    if not isinstance(cfg, dict):
        raise CleanEnvVerificationError(f"{MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME} root must be a JSON object")

    if cfg.get("standalone") is not True:
        raise CleanEnvVerificationError(
            f"{MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME} must declare standalone=true"
        )
    if cfg.get("sandbox_required") is not True:
        raise CleanEnvVerificationError(
            f"{MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME} must declare sandbox_required=true"
        )

    app_id = cfg.get("app_id")
    if not isinstance(app_id, str) or not app_id.strip():
        raise CleanEnvVerificationError(f"{MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME} missing valid app_id")

    forbidden_roots = _detect_forbidden_host_roots()
    abs_path_issue = _find_host_absolute_path_in_value(
        cfg,
        path_label=MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME,
        forbidden_roots=forbidden_roots,
    )
    if abs_path_issue is not None:
        raise CleanEnvVerificationError(abs_path_issue)

    snapshot_sha256 = cfg.get("snapshot_sha256")
    if not is_valid_sha256_hex(snapshot_sha256):
        raise CleanEnvVerificationError(
            f"{MACOS_BUNDLE_LAUNCHER_CONFIG_FILENAME} has invalid snapshot_sha256: {snapshot_sha256!r}"
        )

    bundled_app_dir = _resolve_bundle_relpath(resolved_resources, cfg.get("app_relpath"), "app_relpath")
    bundled_runtime_dir = _resolve_bundle_relpath(
        resolved_resources,
        cfg.get("runtime_relpath"),
        "runtime_relpath",
    )

    snap_check = verify_snapshot_integrity(
        bundled_app_dir,
        snapshot_sha256,
        require_provenance=False,
    )
    if not snap_check.ok:
        raise CleanEnvVerificationError(
            f"bundled app snapshot integrity check failed: {snap_check.reason}"
        )

    try:
        verify_pruned_runtime(
            bundled_runtime_dir,
            write_manifest=False,
            require_core_files=True,
        )
    except PackageSyncError as exc:
        raise CleanEnvVerificationError(f"bundled runtime verification failed: {exc}") from exc

    clean_python = _resolve_clean_python_executable(forbidden_roots)

    with tempfile.TemporaryDirectory(prefix="luvatrix-clean-env-") as tmp_root_str:
        tmp_root = Path(tmp_root_str).resolve(strict=True)
        isolated_home = tmp_root / "home"
        isolated_tmp = tmp_root / "tmp"
        isolated_cwd = tmp_root / "cwd"
        for directory in (isolated_home, isolated_tmp, isolated_cwd):
            directory.mkdir(mode=0o700)

        clean_env = _build_scrubbed_launch_env(
            isolated_home=isolated_home,
            isolated_tmp=isolated_tmp,
            python_bin=clean_python,
            forbidden_roots=forbidden_roots,
        )

        # Verify runtime resolution under the exact launcher PYTHONPATH inside the scrubbed env.
        probe_env = dict(clean_env)
        probe_env["PYTHONPATH"] = str(bundled_runtime_dir)
        probe_cmd = [
            str(clean_python),
            "-c",
            "import pathlib, luvatrix_core; print(pathlib.Path(luvatrix_core.__file__).resolve())",
        ]
        try:
            probe_proc = subprocess.run(  # nosec B603
                probe_cmd,
                cwd=str(isolated_cwd),
                env=probe_env,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                timeout=float(timeout_s),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise CleanEnvVerificationError(f"bundled runtime probe failed: {exc}") from exc

        if probe_proc.returncode != 0:
            raise CleanEnvVerificationError(
                f"bundled runtime import probe failed (exit {probe_proc.returncode}): "
                f"{(probe_proc.stderr or probe_proc.stdout).strip()}"
            )
        resolved_module_str = probe_proc.stdout.strip().splitlines()[-1] if probe_proc.stdout.strip() else ""
        if not resolved_module_str:
            raise CleanEnvVerificationError("bundled runtime probe produced empty module path")
        resolved_runtime_module = Path(resolved_module_str).resolve(strict=False)
        if not resolved_runtime_module.is_relative_to(bundled_runtime_dir):
            raise CleanEnvVerificationError(
                f"luvatrix_core resolved outside bundled runtime: {resolved_runtime_module} "
                f"(expected inside {bundled_runtime_dir})"
            )
        if _is_inside_any(resolved_runtime_module, forbidden_roots):
            raise CleanEnvVerificationError(
                f"luvatrix_core resolved inside host repo checkout: {resolved_runtime_module}"
            )

        # Launch the real standalone .app executable in the strictly scrubbed env.
        launch_cmd = [
            str(executable_path),
            "--render",
            render,
            "--ticks",
            str(ticks),
            "--energy-safety",
            "off",
        ]
        try:
            proc = subprocess.run(  # nosec B603
                launch_cmd,
                cwd=str(isolated_cwd),
                env=clean_env,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                timeout=float(timeout_s),
            )
        except subprocess.TimeoutExpired as exc:
            raise CleanEnvVerificationError(
                f"standalone bundle launch timed out after {timeout_s}s: {executable_path}"
            ) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise CleanEnvVerificationError(f"standalone bundle launch failed: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise CleanEnvVerificationError(
            f"standalone bundle exited non-zero (exit {proc.returncode}): {detail}"
        )

    return CleanEnvVerificationResult(
        bundle_path=resolved_bundle,
        app_id=app_id.strip(),
        executable_path=executable_path,
        snapshot_sha256=snapshot_sha256,
        standalone=True,
        sandbox_required=True,
        returncode=proc.returncode,
        render=render,
        ticks=ticks,
        bundled_runtime_dir=bundled_runtime_dir,
        resolved_runtime_module=resolved_runtime_module,
        scrubbed_env_keys=tuple(sorted(clean_env.keys())),
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
    )


__all__ = [
    "CleanEnvVerificationError",
    "CleanEnvVerificationResult",
    "CodesignError",
    "CodesignOptions",
    "CodesignResult",
    "CodesignRunner",
    "ENTITLEMENT_ALLOW_DYLD_ENV",
    "ENTITLEMENT_ALLOW_JIT",
    "ENTITLEMENT_ALLOW_UNSIGNED_MEMORY",
    "ENTITLEMENT_DISABLE_LIBRARY_VALIDATION",
    "ENTITLEMENT_NETWORK_CLIENT",
    "build_codesign_hook",
    "build_entitlements_plist",
    "sign_macos_app_bundle",
    "validate_codesign_identity",
    "verify_clean_env_standalone_launch",
]
