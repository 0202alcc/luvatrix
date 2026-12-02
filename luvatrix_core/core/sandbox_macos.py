from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from typing import Callable, Iterable, Mapping, Sequence

from luvatrix_core.core.sandbox import (
    DEFAULT_SANDBOX_REGISTRY,
    PreparedSandboxLaunch,
    SandboxBackendRegistry,
    SandboxPolicy,
    SandboxPolicyError,
    SandboxUnavailableError,
    current_platform,
)

DEFAULT_SANDBOX_EXEC_PATH = Path("/usr/bin/sandbox-exec")
MACOS_SEATBELT_BACKEND_NAME = "macos-seatbelt"
MACOS_SEATBELT_PRIORITY = 100

MACOS_ESSENTIAL_READ_SUBPATHS: tuple[str, ...] = (
    "/Library/Preferences/Logging",
    "/System/Cryptexes/OS",
    "/System/Library",
    "/System/Volumes/Preboot/Cryptexes/OS",
    "/private/var/db/dyld",
    "/private/var/db/timezone",
    "/usr/lib",
    "/usr/share/icu",
    "/usr/share/locale",
    "/usr/share/zoneinfo",
)

MACOS_ESSENTIAL_EXEC_MAP_SUBPATHS: tuple[str, ...] = (
    "/System/Cryptexes/OS",
    "/System/Library",
    "/System/Volumes/Preboot/Cryptexes/OS",
    "/usr/lib",
)

MACOS_ESSENTIAL_READ_LITERALS: tuple[str, ...] = (
    "/dev/null",
    "/dev/random",
    "/dev/urandom",
    "/dev/zero",
    "/private/etc/localtime",
)

MACOS_ESSENTIAL_MACH_SERVICES: tuple[str, ...] = (
    "com.apple.bsd.dirhelper",
    "com.apple.diagnosticd",
    "com.apple.system.logger",
    "com.apple.system.opendirectoryd.libinfo",
)

MACOS_NETWORK_READ_LITERALS: tuple[str, ...] = (
    "/private/etc/hosts",
    "/private/etc/resolv.conf",
    "/private/etc/ssl/cert.pem",
    "/private/var/run/resolv.conf",
)

MACOS_NETWORK_MACH_SERVICES: tuple[str, ...] = (
    "com.apple.SystemConfiguration.configd",
    "com.apple.dnssd.service",
    "com.apple.mDNSResponder",
)

_FORBIDDEN_SBPL_CHARS: frozenset[str] = frozenset({'"', "(", ")"})
_BASE_TRAVERSAL_DIRS: tuple[str, ...] = (
    "/",
    "/etc",
    "/private",
    "/private/etc",
    "/private/var",
    "/var",
)


def _has_forbidden_sbpl_char(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in _FORBIDDEN_SBPL_CHARS for ch in text)


def _normalize_raw_path(path: Path | str) -> str:
    if not isinstance(path, (str, os.PathLike)):
        raise SandboxPolicyError(f"SBPL path must be a path or string, got {type(path).__name__}")
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw:
        raise SandboxPolicyError("SBPL path must be a non-empty string")
    for ch in raw:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in _FORBIDDEN_SBPL_CHARS:
            raise SandboxPolicyError(f"SBPL path contains forbidden character {ch!r}: {raw!r}")
    if not raw.startswith("/"):
        raise SandboxPolicyError(f"SBPL path must be absolute: {raw!r}")
    if raw != "/":
        stripped = raw.rstrip("/")
        raw = stripped if stripped else "/"
    return raw


def escape_sbpl_path(path: Path | str) -> str:
    """Validate and escape an absolute path for safe inclusion in an SBPL string literal.

    Rejects NUL bytes, newlines, carriage returns, ASCII control characters, quotes,
    parentheses, and relative paths with `SandboxPolicyError`, and escapes backslashes.
    """
    normalized = _normalize_raw_path(path)
    return normalized.replace("\\", "\\\\")


def _collect_ancestor_dirs(paths: Iterable[str]) -> tuple[str, ...]:
    ancestors: set[str] = set(_BASE_TRAVERSAL_DIRS)
    for raw in paths:
        current = raw
        while current and current != "/":
            parent = os.path.dirname(current)
            if not parent or parent == current:
                break
            ancestors.add(parent)
            current = parent
    return tuple(sorted(escape_sbpl_path(p) for p in ancestors))


def _format_rule_block(header: str, entries: Sequence[str]) -> str:
    body = "\n".join(f"  {entry}" for entry in entries)
    return f"({header}\n{body})"


def compile_seatbelt_profile(
    policy: SandboxPolicy,
    *,
    executable_paths: Sequence[Path | str] = (),
) -> str:
    """Deterministically compile a `SandboxPolicy` into a macOS Seatbelt (SBPL) profile.

    Produces a `(version 1)` `(deny default)` profile that strictly permits only:
    - declared read-only paths (`app_dir`, `read_only_paths`, `runtime_read_paths`),
    - declared read-write paths (`temp_dir`, `cache_dir`, `read_write_paths`),
    - minimal macOS runtime libraries, dyld/sysctl/Mach basics, and safe `/dev` nodes,
    - `network*` only when `policy.allow_network` is True (explicitly denied otherwise).
    """
    if not isinstance(policy, SandboxPolicy):
        raise SandboxPolicyError(f"expected SandboxPolicy, got {type(policy).__name__}")

    app_dir_raw = _normalize_raw_path(policy.app_dir)
    ro_subpaths_raw = sorted(
        {
            _normalize_raw_path(p)
            for p in (
                *policy.effective_read_only_paths(),
                *policy.allowed_exec_paths,
            )
        }
    )
    rw_subpaths_raw = sorted({_normalize_raw_path(p) for p in policy.effective_read_write_paths()})
    allowed_exec_subpaths_raw = sorted({app_dir_raw, *(_normalize_raw_path(p) for p in policy.allowed_exec_paths)})
    exec_literals_raw = sorted({_normalize_raw_path(p) for p in executable_paths})

    ro_subpaths = [escape_sbpl_path(p) for p in ro_subpaths_raw]
    rw_subpaths = [escape_sbpl_path(p) for p in rw_subpaths_raw]
    allowed_exec_subpaths = [escape_sbpl_path(p) for p in allowed_exec_subpaths_raw]
    exec_literals = [escape_sbpl_path(p) for p in exec_literals_raw]

    all_paths_for_traversal = [
        *MACOS_ESSENTIAL_READ_SUBPATHS,
        *MACOS_ESSENTIAL_READ_LITERALS,
        *ro_subpaths_raw,
        *rw_subpaths_raw,
        *exec_literals_raw,
    ]
    if policy.allow_network:
        all_paths_for_traversal.extend(MACOS_NETWORK_READ_LITERALS)
    ancestor_dirs = _collect_ancestor_dirs(all_paths_for_traversal)

    sections: list[str] = [
        "(version 1)",
        "(deny default)",
        "",
        f";; Luvatrix macOS Seatbelt profile (profile={policy.profile})",
        "(allow process-info* (target self))",
        "(allow signal (target self))",
        "",
        ";; Essential macOS sysctl and minimal Mach basics",
        "(allow sysctl-read)",
        _format_rule_block(
            "allow mach-lookup",
            [f'(global-name "{svc}")' for svc in MACOS_ESSENTIAL_MACH_SERVICES],
        ),
        "",
        ";; Metadata traversal restricted to ancestors of allowed paths",
        _format_rule_block(
            "allow file-read-metadata",
            [f'(literal "{ancestor}")' for ancestor in ancestor_dirs],
        ),
        "",
        ";; Essential macOS runtime libraries, dyld, and safe devices",
        _format_rule_block(
            "allow file-read*",
            [
                *(f'(subpath "{escape_sbpl_path(p)}")' for p in MACOS_ESSENTIAL_READ_SUBPATHS),
                *(f'(literal "{escape_sbpl_path(p)}")' for p in MACOS_ESSENTIAL_READ_LITERALS),
            ],
        ),
        _format_rule_block(
            "allow file-map-executable",
            [f'(subpath "{escape_sbpl_path(p)}")' for p in MACOS_ESSENTIAL_EXEC_MAP_SUBPATHS],
        ),
        _format_rule_block(
            "allow file-write-data",
            ['(literal "/dev/null")', '(literal "/dev/zero")'],
        ),
        _format_rule_block(
            "allow file-ioctl",
            ['(literal "/dev/null")', '(literal "/dev/zero")'],
        ),
        "",
        ";; Declared read-only paths (app root, read_only_paths, runtime_read_paths)",
        _format_rule_block(
            "allow file-read*",
            [
                *(f'(subpath "{p}")' for p in ro_subpaths),
                *(f'(literal "{p}")' for p in exec_literals),
            ],
        ),
        _format_rule_block(
            "allow file-map-executable",
            [
                *(f'(subpath "{p}")' for p in ro_subpaths),
                *(f'(literal "{p}")' for p in exec_literals),
            ],
        ),
    ]

    if rw_subpaths:
        sections.extend(
            [
                "",
                ";; Declared read-write paths (app private TMPDIR, cache_dir, read_write_paths)",
                _format_rule_block(
                    "allow file-read* file-write*",
                    [f'(subpath "{p}")' for p in rw_subpaths],
                ),
            ]
        )

    sections.extend(["", ";; Process execution policy"])
    if policy.allow_subprocess_exec:
        sections.append("(allow process-fork)")
        if policy.allowed_exec_paths:
            sections.append(
                _format_rule_block(
                    "allow process-exec",
                    [
                        *(f'(subpath "{p}")' for p in allowed_exec_subpaths),
                        *(f'(literal "{p}")' for p in exec_literals),
                    ],
                )
            )
        else:
            sections.append("(allow process-exec)")
    else:
        sections.append("(deny process-fork)")
        sections.append(
            _format_rule_block(
                "allow process-exec",
                [
                    *(f'(subpath "{p}")' for p in allowed_exec_subpaths),
                    *(f'(literal "{p}")' for p in exec_literals),
                ],
            )
        )

    sections.extend(["", ";; Network policy"])
    if policy.allow_network:
        sections.append("(allow network*)")
        sections.append(
            _format_rule_block(
                "allow file-read*",
                [f'(literal "{escape_sbpl_path(p)}")' for p in MACOS_NETWORK_READ_LITERALS],
            )
        )
        sections.append(
            _format_rule_block(
                "allow mach-lookup",
                [f'(global-name "{svc}")' for svc in MACOS_NETWORK_MACH_SERVICES],
            )
        )
    else:
        sections.append("(deny network*)")

    return "\n".join(sections) + "\n"


def _resolve_initial_executable_paths(executable: str, *, env: Mapping[str, str]) -> tuple[str, ...]:
    candidates: list[str] = []
    if "/" in executable or os.path.isabs(executable):
        # Preserve raw string if it contains forbidden chars so compile_seatbelt_profile rejects it.
        if _has_forbidden_sbpl_char(executable):
            return (executable,)
        abs_path = os.path.abspath(executable)
        candidates.append(abs_path)
        try:
            resolved = str(Path(abs_path).resolve())
            if resolved != abs_path:
                candidates.append(resolved)
        except OSError:
            pass
    else:
        located = shutil.which(executable, path=env.get("PATH"))
        if located is not None:
            abs_located = os.path.abspath(located)
            candidates.append(abs_located)
            try:
                resolved = str(Path(abs_located).resolve())
                if resolved != abs_located:
                    candidates.append(resolved)
            except OSError:
                pass
    return tuple(dict.fromkeys(candidates))


class MacOSSeatbeltBackend:
    """Fail-closed macOS Seatbelt (`sandbox-exec`) `SandboxBackend` implementation."""

    def __init__(
        self,
        *,
        sandbox_exec_path: Path | str | None = None,
        profile_dir: Path | str | None = None,
        platform_provider: Callable[[], str] | None = None,
    ) -> None:
        self._sandbox_exec_path = Path(
            DEFAULT_SANDBOX_EXEC_PATH if sandbox_exec_path is None else sandbox_exec_path
        )
        self._profile_dir = None if profile_dir is None else Path(profile_dir).resolve()
        self._platform_provider = platform_provider

    @property
    def name(self) -> str:
        return MACOS_SEATBELT_BACKEND_NAME

    @property
    def platforms(self) -> tuple[str, ...]:
        return ("macos",)

    @property
    def sandbox_exec_path(self) -> Path:
        return self._sandbox_exec_path

    def _current_platform(self) -> str:
        return current_platform() if self._platform_provider is None else self._platform_provider()

    def is_available(self) -> bool:
        if self._current_platform() != "macos":
            return False
        return self._sandbox_exec_path.is_file() and os.access(self._sandbox_exec_path, os.X_OK)

    def prepare_launch(
        self,
        command: Sequence[str],
        *,
        policy: SandboxPolicy,
        env: Mapping[str, str],
        cwd: Path,
    ) -> PreparedSandboxLaunch:
        platform = self._current_platform()
        if platform != "macos":
            raise SandboxUnavailableError(
                f"macOS Seatbelt sandbox backend is unavailable on platform {platform!r}"
            )
        if not (self._sandbox_exec_path.is_file() and os.access(self._sandbox_exec_path, os.X_OK)):
            raise SandboxUnavailableError(
                f"macOS Seatbelt binary is missing or not executable: {self._sandbox_exec_path}"
            )

        cmd_tuple = tuple(str(arg) for arg in command)
        if not cmd_tuple:
            raise ValueError("sandbox launch command must not be empty")

        exec_paths = _resolve_initial_executable_paths(cmd_tuple[0], env=env)
        profile_text = compile_seatbelt_profile(policy, executable_paths=exec_paths)
        profile_sha256 = hashlib.sha256(profile_text.encode("utf-8")).hexdigest()

        if self._profile_dir is not None:
            self._profile_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix="luvatrix-seatbelt-",
            suffix=".sb",
            dir=None if self._profile_dir is None else str(self._profile_dir),
        )
        profile_path = Path(tmp_name).resolve()
        fd_owned = True
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fd_owned = False
                fh.write(profile_text)
            if os.name == "posix":
                os.chmod(profile_path, 0o600)
        except Exception:
            if fd_owned:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                profile_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        def _cleanup() -> None:
            try:
                profile_path.unlink(missing_ok=True)
            except OSError:
                pass

        wrapped_command = (str(self._sandbox_exec_path), "-f", str(profile_path), "--", *cmd_tuple)
        return PreparedSandboxLaunch(
            backend_name=self.name,
            command=wrapped_command,
            env=dict(env),
            cwd=Path(cwd).resolve(),
            sandboxed=True,
            cleanup=_cleanup,
            metadata={
                "profile_path": str(profile_path),
                "profile_sha256": profile_sha256,
                "sandbox_exec": str(self._sandbox_exec_path),
                "sandbox_profile": policy.profile,
                "allow_network": policy.allow_network,
            },
        )


def register_macos_seatbelt_backend(
    registry: SandboxBackendRegistry | None = None,
    *,
    backend: MacOSSeatbeltBackend | None = None,
    priority: int = MACOS_SEATBELT_PRIORITY,
    replace: bool = True,
) -> MacOSSeatbeltBackend:
    """Register `MacOSSeatbeltBackend` with `registry` (defaulting to `DEFAULT_SANDBOX_REGISTRY`)."""
    target = DEFAULT_SANDBOX_REGISTRY if registry is None else registry
    instance = MacOSSeatbeltBackend() if backend is None else backend
    target.register(instance, priority=priority, replace=replace)
    return instance


__all__ = [
    "DEFAULT_SANDBOX_EXEC_PATH",
    "MACOS_ESSENTIAL_EXEC_MAP_SUBPATHS",
    "MACOS_ESSENTIAL_MACH_SERVICES",
    "MACOS_ESSENTIAL_READ_LITERALS",
    "MACOS_ESSENTIAL_READ_SUBPATHS",
    "MACOS_NETWORK_MACH_SERVICES",
    "MACOS_NETWORK_READ_LITERALS",
    "MACOS_SEATBELT_BACKEND_NAME",
    "MACOS_SEATBELT_PRIORITY",
    "MacOSSeatbeltBackend",
    "compile_seatbelt_profile",
    "escape_sbpl_path",
    "register_macos_seatbelt_backend",
]
