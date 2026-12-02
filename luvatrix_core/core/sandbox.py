from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable, Literal, Mapping, Protocol, Sequence, runtime_checkable

SandboxProfile = Literal["strict", "standard"]
DEFAULT_SANDBOX_PROFILE: SandboxProfile = "strict"
DEFAULT_IPC_VERSION = "3"
DEFAULT_TERMINATE_TIMEOUT_S = 2.0
DEFAULT_SAFE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"

_VALID_PROFILES: frozenset[str] = frozenset({"strict", "standard"})
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Minimal non-secret ambient environment keys allowed through by default.
DEFAULT_SAFE_LOCALE_ENV_KEYS: tuple[str, ...] = ("LANG", "LC_ALL", "LC_CTYPE", "TZ")
_WINDOWS_BASE_ENV_KEYS: tuple[str, ...] = ("SYSTEMROOT", "COMSPEC", "WINDIR")

# Defense-in-depth denylist for `[runtime.sandbox].allow_env`.
# Even when an app explicitly requests an env var in `allow_env`, secrets,
# dynamic-linker injection knobs, and host-controlled Luvatrix keys are refused.
_BLOCKED_ENV_PREFIXES: tuple[str, ...] = (
    "AWS_",
    "OPENAI_",
    "ANTHROPIC_",
    "SSH_",
    "GITHUB_",
    "GH_",
    "GITLAB_",
    "CURSOR_",
    "GOOGLE_",
    "GCP_",
    "AZURE_",
    "STRIPE_",
    "SLACK_",
    "DISCORD_",
    "TWILIO_",
    "DATADOG_",
    "DD_",
    "SENTRY_",
    "NPM_",
    "PYPI_",
    "DOCKER_",
    "KUBE",
    "VAULT_",
    "HF_",
    "HUGGINGFACE_",
    "REPLICATE_",
    "COHERE_",
    "MISTRAL_",
    "GEMINI_",
    "VERTEX_",
    "RAMP_",
    "LD_",
    "DYLD_",
    "LUVATRIX_",
)

_BLOCKED_ENV_EXACT: frozenset[str] = frozenset(
    {
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "SSH_AUTH_SOCK",
        "SSH_AGENT_PID",
        "DATABASE_URL",
        "REDIS_URL",
        "NETRC",
        "PYTHONSTARTUP",
        "PYTHONPATH",
        "HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
        "PATH",
        "IFS",
        "ENV",
        "BASH_ENV",
        "CDPATH",
    }
)

_BLOCKED_ENV_SUBSTRINGS: tuple[str, ...] = (
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "PASSWD",
    "PRIVATE_KEY",
    "API_KEY",
    "APIKEY",
    "AUTH",
    "CREDENTIAL",
    "BEARER",
    "COOKIE",
    "KEYCHAIN",
)


class SandboxError(RuntimeError):
    """Base error for sandbox configuration, backend selection, or supervision failures."""


class SandboxUnavailableError(SandboxError):
    """Raised when fail-closed sandboxing is requested but no compatible OS backend is available."""


class SandboxPolicyError(SandboxError, ValueError):
    """Raised when a SandboxPolicy contains invalid or disallowed configuration."""


def current_platform() -> str:
    """Return normalized platform identifier ('macos', 'linux', 'windows', or raw sys.platform)."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform in ("win32", "cygwin"):
        return "windows"
    return sys.platform


def _validate_env_name(name: str) -> str:
    if not isinstance(name, str) or not _ENV_NAME_RE.match(name):
        raise SandboxPolicyError(f"invalid environment variable name: {name!r}")
    return name


def _validate_env_value(name: str, value: str) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise SandboxPolicyError(f"invalid environment variable value for {name!r}")
    return value


def is_blocked_secret_env_var(name: str) -> bool:
    """Return True if an env var name is a blocked secret, linker knob, or host-owned key."""
    if not isinstance(name, str) or not name:
        return True
    upper = name.upper()
    if upper in _BLOCKED_ENV_EXACT:
        return True
    if any(upper.startswith(prefix) for prefix in _BLOCKED_ENV_PREFIXES):
        return True
    if any(sub in upper for sub in _BLOCKED_ENV_SUBSTRINGS):
        return True
    return False


def _normalize_paths(paths: Iterable[Path | str]) -> tuple[Path, ...]:
    seen: set[Path] = set()
    normalized: list[Path] = []
    for raw in paths:
        resolved = Path(raw).resolve()
        if resolved not in seen:
            seen.add(resolved)
            normalized.append(resolved)
    return tuple(normalized)


def _normalize_strings(values: Iterable[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in values:
        item = str(raw).strip()
        if item and item not in seen:
            seen.add(item)
            normalized.append(item)
    return tuple(normalized)


def _normalize_extra_env(
    extra: Mapping[str, str] | Iterable[tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    items = extra.items() if isinstance(extra, Mapping) else extra
    normalized: list[tuple[str, str]] = []
    for key, val in items:
        k = _validate_env_name(key)
        v = _validate_env_value(k, val)
        normalized.append((k, v))
    return tuple(normalized)


def _sanitize_path_value(raw_path: str | None) -> str:
    if not raw_path:
        return DEFAULT_SAFE_PATH if os.name == "posix" else os.defpath
    seen: set[str] = set()
    safe_entries: list[str] = []
    for entry in raw_path.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned or "\x00" in cleaned:
            continue
        if not os.path.isabs(cleaned):
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            safe_entries.append(cleaned)
    if not safe_entries:
        return DEFAULT_SAFE_PATH if os.name == "posix" else os.defpath
    return os.pathsep.join(safe_entries)


@dataclass(frozen=True)
class SandboxPolicy:
    """Cross-platform declarative sandbox policy compiled by OS backends.

    Immutable and hashable so OS backends (macOS Seatbelt, Linux bwrap/Landlock,
    Windows AppContainer) can cache compiled profiles cleanly.
    """

    app_id: str
    app_dir: Path
    profile: SandboxProfile = DEFAULT_SANDBOX_PROFILE
    fail_closed: bool = True
    temp_dir: Path | None = None
    cache_dir: Path | None = None
    read_only_paths: tuple[Path, ...] = ()
    read_write_paths: tuple[Path, ...] = ()
    runtime_read_paths: tuple[Path, ...] = ()
    allow_network: bool = False
    allowed_network_hosts: tuple[str, ...] = ()
    allow_subprocess_exec: bool = False
    allowed_exec_paths: tuple[Path, ...] = ()
    allow_env: tuple[str, ...] = ()
    extra_env: tuple[tuple[str, str], ...] = ()
    ipc_version: str = DEFAULT_IPC_VERSION
    granted_capabilities: tuple[str, ...] = ()
    preferred_backend: str | None = None
    terminate_timeout_s: float = DEFAULT_TERMINATE_TIMEOUT_S

    def __post_init__(self) -> None:
        app_id = self.app_id.strip() if isinstance(self.app_id, str) else ""
        if not app_id:
            raise SandboxPolicyError("app_id must be a non-empty string")
        object.__setattr__(self, "app_id", app_id)

        if self.profile not in _VALID_PROFILES:
            raise SandboxPolicyError(f"unsupported sandbox profile: {self.profile!r}")

        if (
            not isinstance(self.terminate_timeout_s, (int, float))
            or math.isnan(self.terminate_timeout_s)
            or math.isinf(self.terminate_timeout_s)
            or self.terminate_timeout_s < 0.0
        ):
            raise SandboxPolicyError("terminate_timeout_s must be a finite non-negative number")
        object.__setattr__(self, "terminate_timeout_s", float(self.terminate_timeout_s))

        object.__setattr__(self, "app_dir", Path(self.app_dir).resolve())
        if self.temp_dir is not None:
            object.__setattr__(self, "temp_dir", Path(self.temp_dir).resolve())
        if self.cache_dir is not None:
            object.__setattr__(self, "cache_dir", Path(self.cache_dir).resolve())

        object.__setattr__(self, "read_only_paths", _normalize_paths(self.read_only_paths))
        object.__setattr__(self, "read_write_paths", _normalize_paths(self.read_write_paths))
        object.__setattr__(self, "runtime_read_paths", _normalize_paths(self.runtime_read_paths))
        object.__setattr__(self, "allowed_exec_paths", _normalize_paths(self.allowed_exec_paths))

        object.__setattr__(self, "allowed_network_hosts", _normalize_strings(self.allowed_network_hosts))
        object.__setattr__(self, "granted_capabilities", _normalize_strings(self.granted_capabilities))

        cleaned_allow_env: list[str] = []
        seen_env: set[str] = set()
        for raw_name in self.allow_env:
            name = _validate_env_name(raw_name)
            if is_blocked_secret_env_var(name):
                raise SandboxPolicyError(f"allow_env cannot include blocked secret or host variable: {name!r}")
            if name not in seen_env:
                seen_env.add(name)
                cleaned_allow_env.append(name)
        object.__setattr__(self, "allow_env", tuple(cleaned_allow_env))

        object.__setattr__(self, "extra_env", _normalize_extra_env(self.extra_env))

        ipc_version = str(self.ipc_version).strip()
        if not ipc_version:
            raise SandboxPolicyError("ipc_version must be non-empty")
        object.__setattr__(self, "ipc_version", ipc_version)

        if self.preferred_backend is not None:
            pref = self.preferred_backend.strip()
            object.__setattr__(self, "preferred_backend", pref or None)

    def effective_read_only_paths(self) -> tuple[Path, ...]:
        """Return deduplicated resolved read-only paths including app_dir and runtime paths."""
        return _normalize_paths((self.app_dir, *self.read_only_paths, *self.runtime_read_paths))

    def effective_read_write_paths(self) -> tuple[Path, ...]:
        """Return deduplicated resolved read-write paths including temp_dir and cache_dir."""
        candidates: list[Path] = []
        if self.temp_dir is not None:
            candidates.append(self.temp_dir)
        if self.cache_dir is not None:
            candidates.append(self.cache_dir)
        candidates.extend(self.read_write_paths)
        return _normalize_paths(candidates)

    def extra_env_dict(self) -> dict[str, str]:
        return dict(self.extra_env)

    @classmethod
    def from_capabilities(
        cls,
        *,
        app_id: str,
        app_dir: Path,
        granted_capabilities: Iterable[str],
        profile: SandboxProfile = DEFAULT_SANDBOX_PROFILE,
        fail_closed: bool = True,
        temp_dir: Path | None = None,
        cache_dir: Path | None = None,
        allow_env: Iterable[str] = (),
        read_only_paths: Iterable[Path | str] = (),
        read_write_paths: Iterable[Path | str] = (),
        runtime_read_paths: Iterable[Path | str] = (),
        allowed_exec_paths: Iterable[Path | str] = (),
        allow_subprocess_exec: bool = False,
        ipc_version: str = DEFAULT_IPC_VERSION,
        preferred_backend: str | None = None,
        terminate_timeout_s: float = DEFAULT_TERMINATE_TIMEOUT_S,
    ) -> SandboxPolicy:
        """Build a SandboxPolicy from granted capabilities following the 4-tier spec.

        Tier 2 `network.hosts:<domain>` stays host-mediated (child remains networkless).
        Only Tier 3 `network.any` enables direct child network sockets (`allow_network=True`).
        """
        caps = _normalize_strings(granted_capabilities)
        allow_network = "network.any" in caps
        hosts: list[str] = []
        for cap in caps:
            if cap.startswith("network.hosts:"):
                host = cap.split(":", 1)[1].strip()
                if host:
                    hosts.append(host)
        return cls(
            app_id=app_id,
            app_dir=app_dir,
            profile=profile,
            fail_closed=fail_closed,
            temp_dir=temp_dir,
            cache_dir=cache_dir,
            read_only_paths=tuple(Path(p) for p in read_only_paths),
            read_write_paths=tuple(Path(p) for p in read_write_paths),
            runtime_read_paths=tuple(Path(p) for p in runtime_read_paths),
            allow_network=allow_network,
            allowed_network_hosts=tuple(hosts),
            allow_subprocess_exec=allow_subprocess_exec,
            allowed_exec_paths=tuple(Path(p) for p in allowed_exec_paths),
            allow_env=tuple(allow_env),
            ipc_version=ipc_version,
            granted_capabilities=caps,
            preferred_backend=preferred_backend,
            terminate_timeout_s=terminate_timeout_s,
        )


def build_sanitized_env(
    policy: SandboxPolicy,
    *,
    host_env: Mapping[str, str] | None = None,
    tmp_dir: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    python_paths: Sequence[Path | str] | None = None,
) -> dict[str, str]:
    """Construct a strict minimal environment for a sandboxed child process.

    Starts from an empty mapping so ambient host secrets (`AWS_*`, `OPENAI_*`,
    `ANTHROPIC_*`, `SSH_*`, `GITHUB_TOKEN`, arbitrary user variables, `HOME`,
    `PYTHONPATH`, linker injection variables, etc.) never reach the child.
    """
    source: Mapping[str, str] = os.environ if host_env is None else host_env
    sanitized: dict[str, str] = {}

    sanitized["PATH"] = _sanitize_path_value(source.get("PATH"))

    for key in DEFAULT_SAFE_LOCALE_ENV_KEYS:
        val = source.get(key)
        if isinstance(val, str) and val and "\x00" not in val:
            sanitized[key] = val
    if "LANG" not in sanitized and "LC_ALL" not in sanitized:
        sanitized["LANG"] = "C.UTF-8"

    if sys.platform == "win32":
        for key in _WINDOWS_BASE_ENV_KEYS:
            val = source.get(key)
            if isinstance(val, str) and val and "\x00" not in val:
                sanitized[key] = val

    effective_tmp = tmp_dir if tmp_dir is not None else policy.temp_dir
    if effective_tmp is not None:
        resolved_tmp = str(Path(effective_tmp).resolve())
        sanitized["TMPDIR"] = resolved_tmp
        if sys.platform == "win32":
            sanitized["TEMP"] = resolved_tmp
            sanitized["TMP"] = resolved_tmp

    # Explicitly allowlisted non-secret env vars from [runtime.sandbox].allow_env.
    for key in policy.allow_env:
        _validate_env_name(key)
        if is_blocked_secret_env_var(key):
            raise SandboxPolicyError(f"allow_env cannot include blocked secret or host variable: {key!r}")
        val = source.get(key)
        if isinstance(val, str) and "\x00" not in val:
            sanitized[key] = val

    # Host-provided extra_env (policy first, then call-site overrides).
    for key, val in policy.extra_env:
        sanitized[key] = val
    if extra_env is not None:
        for key, val in extra_env.items():
            k = _validate_env_name(key)
            v = _validate_env_value(k, val)
            sanitized[k] = v

    if python_paths is not None:
        resolved_py_paths = [str(Path(p).resolve()) for p in python_paths]
        if resolved_py_paths:
            sanitized["PYTHONPATH"] = os.pathsep.join(resolved_py_paths)

    # Host-authoritative Luvatrix app variables (cannot be overridden by allow_env).
    sanitized["LUVATRIX_APP_ID"] = policy.app_id
    sanitized["LUVATRIX_IPC_VERSION"] = policy.ipc_version
    sanitized["LUVATRIX_SANDBOX_PROFILE"] = policy.profile
    sanitized["LUVATRIX_APP_DIR"] = str(policy.app_dir)
    sanitized.setdefault("PYTHONUNBUFFERED", "1")
    sanitized.setdefault("PYTHONIOENCODING", "utf-8")

    return sanitized


@dataclass(frozen=True)
class PreparedSandboxLaunch:
    """Backend-prepared launch plan consumed by process-group supervision."""

    backend_name: str
    command: tuple[str, ...]
    env: Mapping[str, str]
    cwd: Path
    sandboxed: bool = True
    popen_kwargs: Mapping[str, Any] = field(default_factory=dict)
    post_spawn: Callable[[subprocess.Popen[Any]], None] | None = None
    on_terminate: Callable[[], None] | None = None
    cleanup: Callable[[], None] | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TeardownResult:
    """Outcome of tearing down a supervised process group."""

    pid: int
    pgid: int | None
    returncode: int | None
    sent_sigterm: bool
    sent_sigkill: bool
    already_exited: bool
    group_cleared: bool


@runtime_checkable
class SandboxBackend(Protocol):
    """OS-specific sandbox enforcement backend.

    Plug-in point for:
    - P1-PR8b: macOS Seatbelt (`sandbox-exec` SBPL compiler)
    - P5-PR2: Linux Landlock / bubblewrap (`bwrap`)
    - P5-PR4: Windows AppContainer + Job Object
    """

    @property
    def name(self) -> str:
        """Unique backend identifier (e.g. 'macos-seatbelt', 'linux-bwrap', 'windows-appcontainer')."""
        ...

    @property
    def platforms(self) -> tuple[str, ...]:
        """Normalized platforms supported by this backend ('macos', 'linux', 'windows')."""
        ...

    def is_available(self) -> bool:
        """Return True when this backend can enforce sandboxing on the current host."""
        ...

    def prepare_launch(
        self,
        command: Sequence[str],
        *,
        policy: SandboxPolicy,
        env: Mapping[str, str],
        cwd: Path,
    ) -> PreparedSandboxLaunch:
        """Validate policy and return the sandbox-wrapped launch specification."""
        ...


@runtime_checkable
class SandboxLauncher(Protocol):
    """Host launcher protocol for spawning and supervising sandboxed app processes."""

    def launch(
        self,
        command: Sequence[str],
        *,
        policy: SandboxPolicy,
        cwd: Path | None = None,
        host_env: Mapping[str, str] | None = None,
        extra_env: Mapping[str, str] | None = None,
        python_paths: Sequence[Path | str] | None = None,
        stdin: Any = subprocess.PIPE,
        stdout: Any = subprocess.PIPE,
        stderr: Any = subprocess.PIPE,
        text: bool = True,
        bufsize: int = 1,
    ) -> SupervisedProcess:
        ...


@dataclass(frozen=True)
class _RegisteredBackend:
    backend: SandboxBackend
    priority: int
    order: int


class SandboxBackendRegistry:
    """Thread-safe registry for OS sandbox backends with priority and platform resolution."""

    def __init__(
        self,
        *,
        lazy_loader: Callable[[SandboxBackendRegistry, str], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, _RegisteredBackend] = {}
        self._next_order = 0
        self._lazy_loader = lazy_loader
        self._lazy_loaded_platforms: set[str] = set()

    def register(self, backend: SandboxBackend, *, priority: int = 0, replace: bool = False) -> None:
        name = backend.name.strip()
        if not name:
            raise ValueError("sandbox backend name must be non-empty")
        if not backend.platforms:
            raise ValueError(f"sandbox backend {name!r} must declare at least one platform")
        with self._lock:
            if name in self._entries and not replace:
                raise ValueError(f"sandbox backend {name!r} is already registered")
            order = self._next_order
            self._next_order += 1
            self._entries[name] = _RegisteredBackend(backend=backend, priority=int(priority), order=order)

    def unregister(self, name: str) -> SandboxBackend | None:
        with self._lock:
            entry = self._entries.pop(name, None)
            return entry.backend if entry is not None else None

    def get(self, name: str) -> SandboxBackend | None:
        with self._lock:
            entry = self._entries.get(name)
            return entry.backend if entry is not None else None

    def list_backends(
        self,
        *,
        platform: str | None = None,
        available_only: bool = False,
    ) -> tuple[SandboxBackend, ...]:
        with self._lock:
            entries = sorted(self._entries.values(), key=lambda e: (-e.priority, e.order))
        result: list[SandboxBackend] = []
        for entry in entries:
            backend = entry.backend
            if platform is not None and platform not in backend.platforms:
                continue
            if available_only and not backend.is_available():
                continue
            result.append(backend)
        return tuple(result)

    def resolve(
        self,
        *,
        platform: str | None = None,
        preferred: str | None = None,
        fail_closed: bool = True,
    ) -> SandboxBackend | None:
        target_platform = current_platform() if platform is None else platform
        if self._lazy_loader is not None:
            should_load = False
            with self._lock:
                if target_platform not in self._lazy_loaded_platforms:
                    self._lazy_loaded_platforms.add(target_platform)
                    should_load = True
            if should_load:
                self._lazy_loader(self, target_platform)
        if preferred is not None:
            backend = self.get(preferred)
            if backend is not None and target_platform in backend.platforms and backend.is_available():
                return backend
            if fail_closed:
                raise SandboxUnavailableError(
                    f"requested sandbox backend {preferred!r} is unavailable on platform {target_platform!r}"
                )
            return None

        candidates = self.list_backends(platform=target_platform, available_only=True)
        if candidates:
            return candidates[0]
        if fail_closed:
            registered_names = [b.name for b in self.list_backends(platform=target_platform, available_only=False)]
            detail = (
                f"registered for {target_platform!r}: {registered_names}"
                if registered_names
                else f"no sandbox backends registered for {target_platform!r}"
            )
            raise SandboxUnavailableError(
                f"fail-closed sandboxing required, but no available OS sandbox backend found ({detail})"
            )
        return None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def copy(self) -> SandboxBackendRegistry:
        clone = SandboxBackendRegistry()
        with self._lock:
            for name, entry in self._entries.items():
                clone._entries[name] = entry
            clone._next_order = self._next_order
        return clone


def _lazy_register_builtin_backend(registry: SandboxBackendRegistry, target_platform: str) -> None:
    if target_platform == "macos" and current_platform() == "macos":
        if registry.get("macos-seatbelt") is None:
            from luvatrix_core.core.sandbox_macos import register_macos_seatbelt_backend

            register_macos_seatbelt_backend(registry=registry, replace=False)


# Global registry where OS backend modules (P1-PR8b, P5-PR2, P5-PR4) plug in.
# Starts empty until explicitly registered or lazily resolved for the active OS.
DEFAULT_SANDBOX_REGISTRY = SandboxBackendRegistry(lazy_loader=_lazy_register_builtin_backend)


def register_sandbox_backend(backend: SandboxBackend, *, priority: int = 0, replace: bool = False) -> None:
    DEFAULT_SANDBOX_REGISTRY.register(backend, priority=priority, replace=replace)


def unregister_sandbox_backend(name: str) -> SandboxBackend | None:
    return DEFAULT_SANDBOX_REGISTRY.unregister(name)


def get_sandbox_backend(name: str) -> SandboxBackend | None:
    return DEFAULT_SANDBOX_REGISTRY.get(name)


def list_sandbox_backends(
    *,
    platform: str | None = None,
    available_only: bool = False,
) -> tuple[SandboxBackend, ...]:
    return DEFAULT_SANDBOX_REGISTRY.list_backends(platform=platform, available_only=available_only)


def resolve_sandbox_backend(
    *,
    platform: str | None = None,
    preferred: str | None = None,
    fail_closed: bool = True,
) -> SandboxBackend | None:
    return DEFAULT_SANDBOX_REGISTRY.resolve(platform=platform, preferred=preferred, fail_closed=fail_closed)


def _is_posix_group_alive(pgid: int | None) -> bool:
    if os.name != "posix" or pgid is None or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _safe_killpg(pgid: int, sig: int) -> bool:
    """Send signal to a child process group, never targeting the host's own group."""
    if os.name != "posix" or pgid <= 0 or pgid == os.getpgrp():
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False


def _close_stream(stream: Any) -> None:
    if stream is None:
        return
    try:
        stream.close()
    except (OSError, ValueError):
        pass


class SupervisedProcess:
    """Handle for a spawned subprocess isolated in its own session / process group.

    Guarantees deterministic SIGTERM -> SIGKILL process-group teardown so neither
    direct children nor spawned grandchildren survive `stop()` or crash exits.
    """

    def __init__(
        self,
        proc: subprocess.Popen[Any],
        *,
        pgid: int | None,
        policy: SandboxPolicy,
        backend_name: str,
        sandboxed: bool,
        on_terminate: Callable[[], None] | None = None,
        cleanup: Callable[[], None] | None = None,
        on_stopped: Callable[[SupervisedProcess], None] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self._proc = proc
        self._pid = int(proc.pid)
        self._pgid = pgid
        self._policy = policy
        self._backend_name = backend_name
        self._sandboxed = sandboxed
        self._on_terminate = on_terminate
        self._cleanup = cleanup
        self._on_stopped = on_stopped
        self._metadata = dict(metadata) if metadata is not None else {}
        self._lock = threading.Lock()
        self._cleaned_up = False
        self._last_teardown: TeardownResult | None = None

    @property
    def proc(self) -> subprocess.Popen[Any]:
        return self._proc

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def pgid(self) -> int | None:
        return self._pgid

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    @property
    def backend_name(self) -> str:
        return self._backend_name

    @property
    def sandboxed(self) -> bool:
        return self._sandboxed

    @property
    def metadata(self) -> Mapping[str, Any]:
        return dict(self._metadata)

    def poll(self) -> int | None:
        return self._proc.poll()

    def wait(self, timeout: float | None = None) -> int:
        return self._proc.wait(timeout=timeout)

    def is_running(self) -> bool:
        return self._proc.poll() is None

    def is_group_alive(self) -> bool:
        # Reap the direct child first so a zombie leader does not report the group as alive.
        direct_alive = self._proc.poll() is None
        if os.name == "posix" and self._pgid is not None:
            return direct_alive or _is_posix_group_alive(self._pgid)
        return direct_alive

    def stop(self, *, timeout_s: float | None = None) -> TeardownResult:
        """Terminate the entire process group (SIGTERM -> wait -> SIGKILL) and clean up."""
        grace_s = self._policy.terminate_timeout_s if timeout_s is None else max(0.0, float(timeout_s))
        with self._lock:
            if self._cleaned_up and self._last_teardown is not None and not self.is_group_alive():
                return self._last_teardown

            direct_done = self._proc.poll() is not None
            group_alive = self.is_group_alive()
            already_exited = direct_done and not group_alive
            sent_sigterm = False
            sent_sigkill = False

            try:
                if self._on_terminate is not None and not self._cleaned_up:
                    try:
                        self._on_terminate()
                    except Exception:
                        pass

                if not already_exited:
                    if os.name == "posix" and self._pgid is not None and self._pgid != os.getpgrp():
                        sent_sigterm = _safe_killpg(self._pgid, signal.SIGTERM)
                        if not sent_sigterm and self._proc.poll() is None:
                            try:
                                self._proc.terminate()
                                sent_sigterm = True
                            except OSError:
                                pass
                    else:
                        if self._proc.poll() is None:
                            try:
                                self._proc.terminate()
                                sent_sigterm = True
                            except OSError:
                                pass

                    deadline = time.monotonic() + grace_s
                    while self.is_group_alive() and time.monotonic() < deadline:
                        time.sleep(0.01)

                    if self.is_group_alive():
                        if os.name == "posix" and self._pgid is not None and self._pgid != os.getpgrp():
                            killed_pg = _safe_killpg(self._pgid, signal.SIGKILL)
                            sent_sigkill = killed_pg or sent_sigkill
                        if self._proc.poll() is None:
                            try:
                                self._proc.kill()
                                sent_sigkill = True
                            except OSError:
                                pass

                        kill_deadline = time.monotonic() + 2.0
                        while self.is_group_alive() and time.monotonic() < kill_deadline:
                            time.sleep(0.01)

                if self._proc.poll() is None:
                    try:
                        self._proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        pass

                group_cleared = not self.is_group_alive()
                result = TeardownResult(
                    pid=self._pid,
                    pgid=self._pgid,
                    returncode=self._proc.poll(),
                    sent_sigterm=sent_sigterm,
                    sent_sigkill=sent_sigkill,
                    already_exited=already_exited,
                    group_cleared=group_cleared,
                )
                self._last_teardown = result
                return result
            finally:
                _close_stream(self._proc.stdin)
                _close_stream(self._proc.stdout)
                _close_stream(self._proc.stderr)
                if not self._cleaned_up:
                    self._cleaned_up = True
                    if self._cleanup is not None:
                        try:
                            self._cleanup()
                        except Exception:
                            pass
                    if self._on_stopped is not None:
                        try:
                            self._on_stopped(self)
                        except Exception:
                            pass

    def terminate(self, *, timeout_s: float | None = None) -> TeardownResult:
        """Alias for `stop(timeout_s=...)`."""
        return self.stop(timeout_s=timeout_s)

    def __enter__(self) -> SupervisedProcess:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Literal[False]:
        _ = (exc_type, exc, tb)
        self.stop()
        return False


_RESERVED_POPEN_KWARGS: frozenset[str] = frozenset(
    {
        "args",
        "cwd",
        "env",
        "stdin",
        "stdout",
        "stderr",
        "text",
        "bufsize",
        "shell",
        "start_new_session",
    }
)


class ProcessGroupSupervisor:
    """Tracks and supervises isolated process groups for apps and audited host execs.

    Reusable by `ProcessSandboxLauncher` (P1-PR8a/b) and Tier 3 `host.process.exec` /
    `host.pty` capability revocation teardown (P2-PR6).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active: dict[int, SupervisedProcess] = {}

    @property
    def active_processes(self) -> tuple[SupervisedProcess, ...]:
        with self._lock:
            return tuple(self._active.values())

    @property
    def active_pgids(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(p.pgid for p in self._active.values() if p.pgid is not None)

    def _untrack(self, supervised: SupervisedProcess) -> None:
        with self._lock:
            self._active.pop(supervised.pid, None)

    def spawn(
        self,
        prepared: PreparedSandboxLaunch,
        *,
        policy: SandboxPolicy,
        stdin: Any = subprocess.PIPE,
        stdout: Any = subprocess.PIPE,
        stderr: Any = subprocess.PIPE,
        text: bool = True,
        bufsize: int = 1,
    ) -> SupervisedProcess:
        if not prepared.command:
            if prepared.cleanup is not None:
                prepared.cleanup()
            raise ValueError("sandbox launch command must not be empty")

        bad_keys = sorted(k for k in prepared.popen_kwargs if k in _RESERVED_POPEN_KWARGS)
        if bad_keys:
            if prepared.cleanup is not None:
                try:
                    prepared.cleanup()
                except Exception:
                    pass
            raise SandboxPolicyError(f"backend popen_kwargs cannot override reserved keys: {bad_keys}")

        popen_kwargs: dict[str, Any] = dict(prepared.popen_kwargs)
        popen_kwargs["shell"] = False
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            existing_flags = int(popen_kwargs.get("creationflags", 0))
            popen_kwargs["creationflags"] = existing_flags | subprocess.CREATE_NEW_PROCESS_GROUP

        try:
            proc = subprocess.Popen(
                list(prepared.command),
                cwd=str(prepared.cwd),
                env=dict(prepared.env),
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                text=text,
                bufsize=bufsize,
                **popen_kwargs,
            )
        except Exception:
            if prepared.cleanup is not None:
                try:
                    prepared.cleanup()
                except Exception:
                    pass
            raise

        pgid: int | None = None
        if os.name == "posix":
            try:
                pgid = os.getpgid(proc.pid)
            except ProcessLookupError:
                pgid = proc.pid

        supervised = SupervisedProcess(
            proc,
            pgid=pgid,
            policy=policy,
            backend_name=prepared.backend_name,
            sandboxed=prepared.sandboxed,
            on_terminate=prepared.on_terminate,
            cleanup=prepared.cleanup,
            on_stopped=self._untrack,
            metadata=prepared.metadata,
        )

        with self._lock:
            self._active[supervised.pid] = supervised

        if prepared.post_spawn is not None:
            try:
                prepared.post_spawn(proc)
            except Exception:
                supervised.stop(timeout_s=0.2)
                raise

        return supervised

    def stop_all(self, *, timeout_s: float | None = None) -> tuple[TeardownResult, ...]:
        with self._lock:
            snapshot = list(self._active.values())
        results: list[TeardownResult] = []
        for supervised in snapshot:
            results.append(supervised.stop(timeout_s=timeout_s))
        return tuple(results)


class ProcessSandboxLauncher:
    """Default `SandboxLauncher` implementation combining env scrubbing, backend registry, and pgid supervision."""

    def __init__(
        self,
        *,
        registry: SandboxBackendRegistry | None = None,
        supervisor: ProcessGroupSupervisor | None = None,
        platform: str | None = None,
    ) -> None:
        self._registry = DEFAULT_SANDBOX_REGISTRY if registry is None else registry
        self._supervisor = ProcessGroupSupervisor() if supervisor is None else supervisor
        self._platform = platform

    @property
    def registry(self) -> SandboxBackendRegistry:
        return self._registry

    @property
    def supervisor(self) -> ProcessGroupSupervisor:
        return self._supervisor

    def launch(
        self,
        command: Sequence[str],
        *,
        policy: SandboxPolicy,
        cwd: Path | None = None,
        host_env: Mapping[str, str] | None = None,
        extra_env: Mapping[str, str] | None = None,
        python_paths: Sequence[Path | str] | None = None,
        stdin: Any = subprocess.PIPE,
        stdout: Any = subprocess.PIPE,
        stderr: Any = subprocess.PIPE,
        text: bool = True,
        bufsize: int = 1,
    ) -> SupervisedProcess:
        cmd_tuple = tuple(str(arg) for arg in command)
        if not cmd_tuple:
            raise ValueError("launch command must not be empty")

        resolved_cwd = policy.app_dir if cwd is None else Path(cwd).resolve()

        if policy.temp_dir is not None:
            policy.temp_dir.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                try:
                    os.chmod(policy.temp_dir, 0o700)
                except OSError:
                    pass

        sanitized_env = build_sanitized_env(
            policy,
            host_env=host_env,
            extra_env=extra_env,
            python_paths=python_paths,
        )

        backend = self._registry.resolve(
            platform=self._platform,
            preferred=policy.preferred_backend,
            fail_closed=policy.fail_closed,
        )

        if backend is None:
            # Reachable only when policy.fail_closed is explicitly False.
            prepared = PreparedSandboxLaunch(
                backend_name="unsandboxed-pgid",
                command=cmd_tuple,
                env=sanitized_env,
                cwd=resolved_cwd,
                sandboxed=False,
            )
        else:
            prepared = backend.prepare_launch(
                cmd_tuple,
                policy=policy,
                env=sanitized_env,
                cwd=resolved_cwd,
            )
            if policy.fail_closed and not prepared.sandboxed:
                if prepared.cleanup is not None:
                    try:
                        prepared.cleanup()
                    except Exception:
                        pass
                raise SandboxUnavailableError(
                    f"sandbox backend {backend.name!r} returned an unsandboxed launch while fail_closed=True"
                )

        return self._supervisor.spawn(
            prepared,
            policy=policy,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            text=text,
            bufsize=bufsize,
        )


__all__ = [
    "DEFAULT_IPC_VERSION",
    "DEFAULT_SAFE_LOCALE_ENV_KEYS",
    "DEFAULT_SAFE_PATH",
    "DEFAULT_SANDBOX_PROFILE",
    "DEFAULT_SANDBOX_REGISTRY",
    "DEFAULT_TERMINATE_TIMEOUT_S",
    "PreparedSandboxLaunch",
    "ProcessGroupSupervisor",
    "ProcessSandboxLauncher",
    "SandboxBackend",
    "SandboxBackendRegistry",
    "SandboxError",
    "SandboxLauncher",
    "SandboxPolicy",
    "SandboxPolicyError",
    "SandboxProfile",
    "SandboxUnavailableError",
    "SupervisedProcess",
    "TeardownResult",
    "build_sanitized_env",
    "current_platform",
    "get_sandbox_backend",
    "is_blocked_secret_env_var",
    "list_sandbox_backends",
    "register_sandbox_backend",
    "resolve_sandbox_backend",
    "unregister_sandbox_backend",
]
