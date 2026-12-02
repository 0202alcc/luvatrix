"""Fail-closed Windows AppContainer & Job Object sandbox backend.

Stdlib-only module with zero eager ``ctypes``, Win32, or ``torch`` imports.
Compiles a cross-platform ``SandboxPolicy`` into a deterministic
``WindowsAppContainerPolicy`` (AppContainer profile name, Windows capability
SIDs, explicit directory ACL grants, scrubbed environment, and Job Object
limits including ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``) and enforces
fail-closed execution with an injectable ``WindowsSandboxAdapter`` for offline
Linux/macOS CI testing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
from typing import Any, Literal, Protocol, runtime_checkable

from luvatrix_core.core.sandbox import (
    DEFAULT_SANDBOX_REGISTRY,
    PreparedSandboxLaunch,
    SandboxBackendRegistry,
    SandboxPolicy,
    SandboxPolicyError,
    SandboxProfile,
    SandboxUnavailableError,
    build_sanitized_env,
    current_platform,
    is_blocked_secret_env_var,
)

WINDOWS_SANDBOX_BACKEND_NAME = "windows-appcontainer"
WINDOWS_SANDBOX_PRIORITY = 100
APPCONTAINER_NAME_PREFIX = "Luvatrix.AppContainer"
_MAX_APPCONTAINER_NAME_LEN = 64

# Well-known Windows AppContainer capability names and SIDs.
WIN_CAPABILITY_INTERNET_CLIENT = "internetClient"
WIN_CAPABILITY_INTERNET_CLIENT_SID = "S-1-15-3-1"
WINDOWS_CAPABILITY_SIDS: Mapping[str, str] = {
    WIN_CAPABILITY_INTERNET_CLIENT: WIN_CAPABILITY_INTERNET_CLIENT_SID,
}

# Win32 Job Object extended limit flags (winnt.h).
JOB_OBJECT_LIMIT_WORKINGSET = 0x00000001
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
DEFAULT_JOB_OBJECT_LIMIT_FLAGS = (
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
)

_FORBIDDEN_CONTAINER_CHARS: frozenset[str] = frozenset({'/', '\\', ':', '*', '?', '"', '<', '>', '|'})
_LAUNCHER_OWNED_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "TMPDIR",
        "TEMP",
        "TMP",
        "PYTHONPATH",
        "PYTHONUNBUFFERED",
        "PYTHONIOENCODING",
    }
)

AclAccessMode = Literal["read", "read_write"]


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _validate_positive_int_limit(value: int | None, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise SandboxPolicyError(f"{field_name} must be a positive integer, got {value!r}")
    return int(value)


def _validate_acl_path(path: Path | str) -> Path:
    if not isinstance(path, (str, os.PathLike)):
        raise SandboxPolicyError(f"ACL path must be a path or string, got {type(path).__name__}")
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw:
        raise SandboxPolicyError("ACL path must be a non-empty string")
    if _has_control_chars(raw):
        raise SandboxPolicyError(f"ACL path contains forbidden control characters: {raw!r}")
    return Path(raw).resolve()


def sanitize_appcontainer_name(app_id: str) -> str:
    """Return a deterministic Windows AppContainer profile name for ``app_id``.

    Produces ``Luvatrix.AppContainer.<sanitized_app_id>`` bounded to Windows'
    64-character ``CreateAppContainerProfile`` moniker ceiling.
    """
    if not isinstance(app_id, str):
        raise SandboxPolicyError("app_id must be a string")
    if _has_control_chars(app_id):
        raise SandboxPolicyError(f"app_id contains forbidden control characters: {app_id!r}")
    stripped = app_id.strip()
    if not stripped:
        raise SandboxPolicyError("app_id must be a non-empty string")
    if ".." in stripped or any(ch in _FORBIDDEN_CONTAINER_CHARS for ch in stripped):
        raise SandboxPolicyError(f"app_id contains forbidden path or moniker characters: {app_id!r}")

    raw_segments = stripped.split(".")
    cleaned_segments: list[str] = []
    for part in raw_segments:
        cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", part)
        cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
        if cleaned:
            cleaned_segments.append(cleaned)
    if not cleaned_segments:
        raise SandboxPolicyError(f"app_id produces an empty AppContainer name: {app_id!r}")

    suffix = ".".join(cleaned_segments)
    candidate = f"{APPCONTAINER_NAME_PREFIX}.{suffix}"
    if len(candidate) > _MAX_APPCONTAINER_NAME_LEN:
        digest = hashlib.sha256(stripped.encode("utf-8")).hexdigest()[:10]
        max_suffix_len = _MAX_APPCONTAINER_NAME_LEN - len(APPCONTAINER_NAME_PREFIX) - 1 - 1 - len(digest)
        trimmed = suffix[: max(1, max_suffix_len)].rstrip(".-_")
        if not trimmed:
            trimmed = "app"
        candidate = f"{APPCONTAINER_NAME_PREFIX}.{trimmed}-{digest}"
    return candidate


@dataclass(frozen=True)
class WindowsDirectoryAclGrant:
    """Explicit directory ACL grant for a Windows AppContainer SID."""

    path: str
    access: AclAccessMode
    inherit: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path or _has_control_chars(self.path):
            raise SandboxPolicyError(f"invalid ACL grant path: {self.path!r}")
        if self.access not in ("read", "read_write"):
            raise SandboxPolicyError(f"unsupported ACL access mode: {self.access!r}")


@dataclass(frozen=True)
class WindowsJobObjectLimits:
    """Win32 Job Object extended limits attached to every sandboxed child process."""

    limit_flags: int = DEFAULT_JOB_OBJECT_LIMIT_FLAGS
    job_memory_limit_bytes: int | None = None
    process_memory_limit_bytes: int | None = None
    active_process_limit: int | None = None

    def __post_init__(self) -> None:
        job_mem = _validate_positive_int_limit(self.job_memory_limit_bytes, "job_memory_limit_bytes")
        proc_mem = _validate_positive_int_limit(self.process_memory_limit_bytes, "process_memory_limit_bytes")
        proc_limit = _validate_positive_int_limit(self.active_process_limit, "active_process_limit")
        if isinstance(self.limit_flags, bool) or not isinstance(self.limit_flags, int) or self.limit_flags < 0:
            raise SandboxPolicyError(f"limit_flags must be a non-negative int, got {self.limit_flags!r}")

        flags = int(self.limit_flags) | DEFAULT_JOB_OBJECT_LIMIT_FLAGS
        if job_mem is not None:
            flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
        if proc_mem is not None:
            flags |= JOB_OBJECT_LIMIT_PROCESS_MEMORY
        if proc_limit is not None:
            flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS

        object.__setattr__(self, "limit_flags", flags)
        object.__setattr__(self, "job_memory_limit_bytes", job_mem)
        object.__setattr__(self, "process_memory_limit_bytes", proc_mem)
        object.__setattr__(self, "active_process_limit", proc_limit)


@dataclass(frozen=True)
class WindowsAppContainerPolicy:
    """Compiled, immutable Windows AppContainer + Job Object sandbox policy."""

    app_id: str
    container_name: str
    display_name: str
    profile: SandboxProfile
    capabilities: tuple[str, ...]
    capability_sids: tuple[str, ...]
    read_paths: tuple[Path, ...]
    write_paths: tuple[Path, ...]
    acl_grants: tuple[WindowsDirectoryAclGrant, ...]
    env: tuple[tuple[str, str], ...]
    job_object_limits: WindowsJobObjectLimits
    allow_network: bool
    allow_subprocess_exec: bool
    policy_sha256: str

    def env_dict(self) -> dict[str, str]:
        return dict(self.env)


def compile_windows_sandbox_policy(
    profile: SandboxPolicy,
    *,
    host_env: Mapping[str, str] | None = None,
    tmp_dir: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    python_paths: Sequence[Path | str] | None = None,
    job_memory_limit_bytes: int | None = None,
    process_memory_limit_bytes: int | None = None,
    active_process_limit: int | None = None,
) -> WindowsAppContainerPolicy:
    """Deterministically compile a ``SandboxPolicy`` into a ``WindowsAppContainerPolicy``.

    - Maps ``app_id`` to deterministic ``Luvatrix.AppContainer.<sanitized_app_id>``.
    - Leaves Windows capability SIDs empty by default; grants ``internetClient``
      (``S-1-15-3-1``) ONLY when ``profile.allow_network`` is ``True``.
    - Grants explicit directory ACLs: read-only for ``read_paths`` (including
      ``app_dir``, ``read_only_paths``, ``runtime_read_paths``, and
      ``allowed_exec_paths``) and read-write for ``write_paths`` (``temp_dir``,
      ``cache_dir``, ``read_write_paths``).
    - Scrubs environment variables via ``build_sanitized_env()``.
    - Enforces ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION``
      plus optional memory and active-process limits.
    """
    if not isinstance(profile, SandboxPolicy):
        raise SandboxPolicyError(f"expected SandboxPolicy, got {type(profile).__name__}")

    container_name = sanitize_appcontainer_name(profile.app_id)
    display_name = f"Luvatrix App ({profile.app_id})"

    if profile.allow_network:
        capabilities: tuple[str, ...] = (WIN_CAPABILITY_INTERNET_CLIENT,)
        capability_sids: tuple[str, ...] = (WIN_CAPABILITY_INTERNET_CLIENT_SID,)
    else:
        capabilities = ()
        capability_sids = ()

    rw_paths_set = {_validate_acl_path(p) for p in profile.effective_read_write_paths()}
    ro_candidates = (*profile.effective_read_only_paths(), *profile.allowed_exec_paths)
    ro_paths_set = {_validate_acl_path(p) for p in ro_candidates} - rw_paths_set

    read_paths = tuple(sorted(ro_paths_set, key=lambda p: str(p)))
    write_paths = tuple(sorted(rw_paths_set, key=lambda p: str(p)))

    acl_grants = tuple(
        [
            *(WindowsDirectoryAclGrant(path=str(p), access="read", inherit=True) for p in read_paths),
            *(WindowsDirectoryAclGrant(path=str(p), access="read_write", inherit=True) for p in write_paths),
        ]
    )

    sanitized_env = build_sanitized_env(
        profile,
        host_env=host_env,
        tmp_dir=tmp_dir,
        extra_env=extra_env,
        python_paths=python_paths,
    )
    env_items = tuple(sorted(sanitized_env.items()))

    limits = WindowsJobObjectLimits(
        limit_flags=DEFAULT_JOB_OBJECT_LIMIT_FLAGS,
        job_memory_limit_bytes=job_memory_limit_bytes,
        process_memory_limit_bytes=process_memory_limit_bytes,
        active_process_limit=active_process_limit,
    )

    canonical_payload = {
        "app_id": profile.app_id,
        "container_name": container_name,
        "profile": profile.profile,
        "allow_network": profile.allow_network,
        "allow_subprocess_exec": profile.allow_subprocess_exec,
        "capabilities": list(capabilities),
        "capability_sids": list(capability_sids),
        "acl_grants": [
            {"path": g.path, "access": g.access, "inherit": g.inherit} for g in acl_grants
        ],
        "job_object_limits": {
            "limit_flags": limits.limit_flags,
            "job_memory_limit_bytes": limits.job_memory_limit_bytes,
            "process_memory_limit_bytes": limits.process_memory_limit_bytes,
            "active_process_limit": limits.active_process_limit,
        },
    }
    policy_sha256 = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return WindowsAppContainerPolicy(
        app_id=profile.app_id,
        container_name=container_name,
        display_name=display_name,
        profile=profile.profile,
        capabilities=capabilities,
        capability_sids=capability_sids,
        read_paths=read_paths,
        write_paths=write_paths,
        acl_grants=acl_grants,
        env=env_items,
        job_object_limits=limits,
        allow_network=profile.allow_network,
        allow_subprocess_exec=profile.allow_subprocess_exec,
        policy_sha256=policy_sha256,
    )


@runtime_checkable
class WindowsSandboxAdapter(Protocol):
    """Injectable Win32 AppContainer & Job Object adapter protocol."""

    def is_supported(self) -> bool: ...

    def ensure_appcontainer_profile(self, compiled: WindowsAppContainerPolicy) -> str: ...

    def apply_directory_acls(
        self,
        appcontainer_sid: str,
        grants: Sequence[WindowsDirectoryAclGrant],
    ) -> None: ...

    def create_job_object(
        self,
        limits: WindowsJobObjectLimits,
        *,
        name: str | None = None,
    ) -> Any: ...

    def assign_process_to_job(
        self,
        job_handle: Any,
        pid: int,
        process_handle: Any | None = None,
    ) -> None: ...

    def terminate_job(self, job_handle: Any, *, exit_code: int = 1) -> None: ...

    def close_job_object(self, job_handle: Any) -> None: ...


class Win32NativeSandboxAdapter:
    """Lazy Win32/ctypes AppContainer + Job Object adapter for native Windows hosts.

    Defers all ``ctypes`` and Win32 DLL loading until methods are invoked on Windows.
    Fails closed with ``SandboxUnavailableError`` on non-Windows platforms.
    """

    def __init__(self, *, platform_provider: Callable[[], str] | None = None) -> None:
        self._platform_provider = platform_provider

    def _platform(self) -> str:
        return current_platform() if self._platform_provider is None else self._platform_provider()

    def _load_win32_dlls(self) -> tuple[Any, Any, Any, Any]:
        if self._platform() != "windows" or sys.platform != "win32":
            raise SandboxUnavailableError(
                "Windows AppContainer/Job Object native adapter is only available on Windows"
            )
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            raise SandboxUnavailableError("ctypes.windll is unavailable in this Python runtime")
        try:
            kernel32 = windll.kernel32
            advapi32 = windll.advapi32
            userenv = windll.userenv
        except (AttributeError, OSError) as exc:
            raise SandboxUnavailableError(
                "failed to load required Windows sandbox DLLs (kernel32, advapi32, userenv)"
            ) from exc
        return ctypes, kernel32, advapi32, userenv

    def is_supported(self) -> bool:
        if self._platform() != "windows" or sys.platform != "win32":
            return False
        try:
            _, kernel32, advapi32, userenv = self._load_win32_dlls()
        except SandboxUnavailableError:
            return False
        return (
            hasattr(userenv, "CreateAppContainerProfile")
            and hasattr(userenv, "DeriveAppContainerSidFromAppContainerName")
            and hasattr(kernel32, "CreateJobObjectW")
            and hasattr(kernel32, "SetInformationJobObject")
            and hasattr(kernel32, "AssignProcessToJobObject")
            and hasattr(advapi32, "ConvertSidToStringSidW")
        )

    def ensure_appcontainer_profile(self, compiled: WindowsAppContainerPolicy) -> str:
        ctypes, kernel32, advapi32, userenv = self._load_win32_dlls()
        from ctypes import wintypes

        # HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS) == 0x800700B7 (signed -2147024713)
        hresult_already_exists = -2147024713
        sid_ptr = ctypes.c_void_p()
        hr = int(
            userenv.CreateAppContainerProfile(
                wintypes.LPCWSTR(compiled.container_name),
                wintypes.LPCWSTR(compiled.display_name),
                wintypes.LPCWSTR(f"Luvatrix sandbox container for {compiled.app_id}"),
                None,
                0,
                ctypes.byref(sid_ptr),
            )
        )
        if hr == hresult_already_exists:
            hr = int(
                userenv.DeriveAppContainerSidFromAppContainerName(
                    wintypes.LPCWSTR(compiled.container_name),
                    ctypes.byref(sid_ptr),
                )
            )
        if hr != 0 or not sid_ptr.value:
            raise SandboxUnavailableError(
                f"CreateAppContainerProfile failed for {compiled.container_name!r} (HRESULT={hr:#x})"
            )
        try:
            str_sid = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_sid)):
                raise SandboxUnavailableError("ConvertSidToStringSidW failed for AppContainer SID")
            try:
                sid_value = str(str_sid.value or "")
                if not sid_value:
                    raise SandboxUnavailableError("ConvertSidToStringSidW returned empty SID")
                return sid_value
            finally:
                kernel32.LocalFree(str_sid)
        finally:
            advapi32.FreeSid(sid_ptr)

    def apply_directory_acls(
        self,
        appcontainer_sid: str,
        grants: Sequence[WindowsDirectoryAclGrant],
    ) -> None:
        ctypes, kernel32, advapi32, _ = self._load_win32_dlls()
        from ctypes import wintypes

        if not grants:
            return

        se_file_object = 1
        dacl_security_information = 0x00000004
        grant_access = 1
        trustee_is_sid = 0
        trustee_is_well_known_group = 5
        sub_containers_and_objects_inherit = 0x3
        no_inheritance = 0x0
        file_generic_read_exec = 0x001200A9
        file_generic_rw_exec = 0x001301BF

        class _TRUSTEE_W(ctypes.Structure):
            _fields_ = [
                ("pMultipleTrustee", ctypes.c_void_p),
                ("MultipleTrusteeOperation", ctypes.c_uint32),
                ("TrusteeForm", ctypes.c_uint32),
                ("TrusteeType", ctypes.c_uint32),
                ("ptstrName", ctypes.c_void_p),
            ]

        class _EXPLICIT_ACCESS_W(ctypes.Structure):
            _fields_ = [
                ("grfAccessPermissions", wintypes.DWORD),
                ("grfAccessMode", ctypes.c_uint32),
                ("grfInheritance", wintypes.DWORD),
                ("Trustee", _TRUSTEE_W),
            ]

        sid_ptr = ctypes.c_void_p()
        if not advapi32.ConvertStringSidToSidW(wintypes.LPCWSTR(appcontainer_sid), ctypes.byref(sid_ptr)):
            raise SandboxUnavailableError(f"ConvertStringSidToSidW failed for {appcontainer_sid!r}")
        try:
            for grant in grants:
                old_dacl = ctypes.c_void_p()
                sec_desc = ctypes.c_void_p()
                err = int(
                    advapi32.GetNamedSecurityInfoW(
                        wintypes.LPCWSTR(grant.path),
                        se_file_object,
                        dacl_security_information,
                        None,
                        None,
                        ctypes.byref(old_dacl),
                        None,
                        ctypes.byref(sec_desc),
                    )
                )
                if err != 0:
                    raise SandboxUnavailableError(
                        f"GetNamedSecurityInfoW failed for {grant.path!r} (code={err})"
                    )
                try:
                    ea = _EXPLICIT_ACCESS_W()
                    ea.grfAccessPermissions = (
                        file_generic_rw_exec if grant.access == "read_write" else file_generic_read_exec
                    )
                    ea.grfAccessMode = grant_access
                    ea.grfInheritance = (
                        sub_containers_and_objects_inherit if grant.inherit else no_inheritance
                    )
                    ea.Trustee.TrusteeForm = trustee_is_sid
                    ea.Trustee.TrusteeType = trustee_is_well_known_group
                    ea.Trustee.ptstrName = sid_ptr

                    new_dacl = ctypes.c_void_p()
                    set_err = int(advapi32.SetEntriesInAclW(1, ctypes.byref(ea), old_dacl, ctypes.byref(new_dacl)))
                    if set_err != 0:
                        raise SandboxUnavailableError(
                            f"SetEntriesInAclW failed for {grant.path!r} (code={set_err})"
                        )
                    try:
                        apply_err = int(
                            advapi32.SetNamedSecurityInfoW(
                                wintypes.LPCWSTR(grant.path),
                                se_file_object,
                                dacl_security_information,
                                None,
                                None,
                                new_dacl,
                                None,
                            )
                        )
                        if apply_err != 0:
                            raise SandboxUnavailableError(
                                f"SetNamedSecurityInfoW failed for {grant.path!r} (code={apply_err})"
                            )
                    finally:
                        if new_dacl.value:
                            kernel32.LocalFree(new_dacl)
                finally:
                    if sec_desc.value:
                        kernel32.LocalFree(sec_desc)
        finally:
            if sid_ptr.value:
                kernel32.LocalFree(sid_ptr)

    def create_job_object(
        self,
        limits: WindowsJobObjectLimits,
        *,
        name: str | None = None,
    ) -> Any:
        ctypes, kernel32, _, _ = self._load_win32_dlls()
        from ctypes import wintypes

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job_handle = kernel32.CreateJobObjectW(None, wintypes.LPCWSTR(name) if name else None)
        if not job_handle:
            raise SandboxUnavailableError("CreateJobObjectW returned NULL handle")

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = int(limits.limit_flags)
        if limits.active_process_limit is not None:
            info.BasicLimitInformation.ActiveProcessLimit = int(limits.active_process_limit)
        if limits.process_memory_limit_bytes is not None:
            info.ProcessMemoryLimit = int(limits.process_memory_limit_bytes)
        if limits.job_memory_limit_bytes is not None:
            info.JobMemoryLimit = int(limits.job_memory_limit_bytes)

        job_object_extended_limit_info = 9
        ok = kernel32.SetInformationJobObject(
            job_handle,
            job_object_extended_limit_info,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job_handle)
            raise SandboxUnavailableError("SetInformationJobObject failed to apply Job Object limits")
        return job_handle

    def assign_process_to_job(
        self,
        job_handle: Any,
        pid: int,
        process_handle: Any | None = None,
    ) -> None:
        _, kernel32, _, _ = self._load_win32_dlls()
        process_set_quota = 0x0100
        process_terminate = 0x0001
        owned_handle = None
        target_handle = process_handle
        if target_handle is None:
            owned_handle = kernel32.OpenProcess(process_set_quota | process_terminate, False, int(pid))
            if not owned_handle:
                raise SandboxUnavailableError(f"OpenProcess failed for pid {pid}")
            target_handle = owned_handle
        try:
            if not kernel32.AssignProcessToJobObject(job_handle, target_handle):
                raise SandboxUnavailableError(f"AssignProcessToJobObject failed for pid {pid}")
        finally:
            if owned_handle is not None:
                kernel32.CloseHandle(owned_handle)

    def terminate_job(self, job_handle: Any, *, exit_code: int = 1) -> None:
        _, kernel32, _, _ = self._load_win32_dlls()
        kernel32.TerminateJobObject(job_handle, int(exit_code))

    def close_job_object(self, job_handle: Any) -> None:
        _, kernel32, _, _ = self._load_win32_dlls()
        kernel32.CloseHandle(job_handle)


def _scrub_launch_env(
    env: Mapping[str, str],
    compiled: WindowsAppContainerPolicy,
) -> dict[str, str]:
    if not env:
        return compiled.env_dict()
    cleaned: dict[str, str] = {}
    for key, val in env.items():
        if key in _LAUNCHER_OWNED_ENV_KEYS or key.startswith("LUVATRIX_"):
            cleaned[key] = str(val)
        elif not is_blocked_secret_env_var(key):
            cleaned[key] = str(val)
    for key, val in compiled.env:
        if key.startswith("LUVATRIX_"):
            cleaned[key] = val
    return cleaned


class WindowsSandboxBackend:
    """Fail-closed Windows AppContainer & Job Object ``SandboxBackend`` implementation."""

    def __init__(
        self,
        *,
        win32_adapter: WindowsSandboxAdapter | None = None,
        platform_provider: Callable[[], str] | None = None,
        job_memory_limit_bytes: int | None = None,
        process_memory_limit_bytes: int | None = None,
        active_process_limit: int | None = None,
    ) -> None:
        self._win32_adapter = win32_adapter
        self._platform_provider = platform_provider
        self._job_memory_limit_bytes = _validate_positive_int_limit(
            job_memory_limit_bytes, "job_memory_limit_bytes"
        )
        self._process_memory_limit_bytes = _validate_positive_int_limit(
            process_memory_limit_bytes, "process_memory_limit_bytes"
        )
        self._active_process_limit = _validate_positive_int_limit(
            active_process_limit, "active_process_limit"
        )

    @property
    def name(self) -> str:
        return WINDOWS_SANDBOX_BACKEND_NAME

    @property
    def platforms(self) -> tuple[str, ...]:
        return ("windows",)

    def _current_platform(self) -> str:
        return current_platform() if self._platform_provider is None else self._platform_provider()

    def _resolve_adapter(self) -> WindowsSandboxAdapter:
        if self._win32_adapter is not None:
            return self._win32_adapter
        platform = self._current_platform()
        if platform != "windows":
            raise SandboxUnavailableError(
                f"Windows AppContainer sandbox backend is unavailable on platform {platform!r}"
            )
        return Win32NativeSandboxAdapter(platform_provider=self._platform_provider)

    def is_available(self) -> bool:
        if self._win32_adapter is not None:
            return bool(self._win32_adapter.is_supported())
        if self._current_platform() != "windows":
            return False
        return Win32NativeSandboxAdapter(platform_provider=self._platform_provider).is_supported()

    def prepare_launch(
        self,
        command: Sequence[str],
        *,
        policy: SandboxPolicy,
        env: Mapping[str, str],
        cwd: Path,
    ) -> PreparedSandboxLaunch:
        adapter = self._resolve_adapter()
        if not adapter.is_supported():
            raise SandboxUnavailableError(
                "Windows AppContainer/Job Object sandboxing is not supported on this host"
            )

        cmd_tuple = tuple(str(arg) for arg in command)
        if not cmd_tuple:
            raise ValueError("sandbox launch command must not be empty")

        compiled = compile_windows_sandbox_policy(
            policy,
            host_env=env if env else None,
            job_memory_limit_bytes=self._job_memory_limit_bytes,
            process_memory_limit_bytes=self._process_memory_limit_bytes,
            active_process_limit=self._active_process_limit,
        )

        try:
            appcontainer_sid = adapter.ensure_appcontainer_profile(compiled)
        except SandboxUnavailableError:
            raise
        except Exception as exc:
            raise SandboxUnavailableError(
                f"failed to provision Windows AppContainer profile {compiled.container_name!r}: {exc}"
            ) from exc

        try:
            adapter.apply_directory_acls(appcontainer_sid, compiled.acl_grants)
        except SandboxUnavailableError:
            raise
        except Exception as exc:
            raise SandboxUnavailableError(
                f"failed to apply Windows AppContainer directory ACLs: {exc}"
            ) from exc

        try:
            job_handle = adapter.create_job_object(compiled.job_object_limits)
        except SandboxUnavailableError:
            raise
        except Exception as exc:
            raise SandboxUnavailableError(
                f"failed to create Windows Job Object for {compiled.container_name!r}: {exc}"
            ) from exc

        state_lock = threading.Lock()
        job_closed = False

        def _close_job_once() -> None:
            nonlocal job_closed
            with state_lock:
                if job_closed:
                    return
                job_closed = True
            adapter.close_job_object(job_handle)

        def _post_spawn(proc: Any) -> None:
            try:
                adapter.assign_process_to_job(job_handle, proc.pid, getattr(proc, "_handle", None))
            except SandboxUnavailableError:
                _close_job_once()
                raise
            except Exception as exc:
                _close_job_once()
                raise SandboxUnavailableError(
                    f"failed to assign process {proc.pid} to Windows Job Object: {exc}"
                ) from exc

        def _on_terminate() -> None:
            with state_lock:
                already_closed = job_closed
            if not already_closed:
                try:
                    adapter.terminate_job(job_handle, exit_code=1)
                finally:
                    _close_job_once()

        def _cleanup() -> None:
            _close_job_once()

        launch_env = _scrub_launch_env(env, compiled)

        return PreparedSandboxLaunch(
            backend_name=self.name,
            command=cmd_tuple,
            env=launch_env,
            cwd=Path(cwd).resolve(),
            sandboxed=True,
            post_spawn=_post_spawn,
            on_terminate=_on_terminate,
            cleanup=_cleanup,
            metadata={
                "container_name": compiled.container_name,
                "appcontainer_sid": appcontainer_sid,
                "capabilities": list(compiled.capabilities),
                "capability_sids": list(compiled.capability_sids),
                "acl_grants": [
                    {"path": g.path, "access": g.access, "inherit": g.inherit}
                    for g in compiled.acl_grants
                ],
                "job_limit_flags": compiled.job_object_limits.limit_flags,
                "job_memory_limit_bytes": compiled.job_object_limits.job_memory_limit_bytes,
                "process_memory_limit_bytes": compiled.job_object_limits.process_memory_limit_bytes,
                "active_process_limit": compiled.job_object_limits.active_process_limit,
                "policy_sha256": compiled.policy_sha256,
                "sandbox_profile": policy.profile,
                "allow_network": policy.allow_network,
                "job_handle": job_handle,
            },
        )


def register_windows_sandbox(
    registry: SandboxBackendRegistry | None = None,
    *,
    backend: WindowsSandboxBackend | None = None,
    priority: int = WINDOWS_SANDBOX_PRIORITY,
    replace: bool = True,
) -> WindowsSandboxBackend:
    """Register ``WindowsSandboxBackend`` with ``registry`` (defaulting to ``DEFAULT_SANDBOX_REGISTRY``)."""
    target = DEFAULT_SANDBOX_REGISTRY if registry is None else registry
    instance = WindowsSandboxBackend() if backend is None else backend
    target.register(instance, priority=priority, replace=replace)
    return instance


__all__ = [
    "APPCONTAINER_NAME_PREFIX",
    "AclAccessMode",
    "DEFAULT_JOB_OBJECT_LIMIT_FLAGS",
    "JOB_OBJECT_LIMIT_ACTIVE_PROCESS",
    "JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION",
    "JOB_OBJECT_LIMIT_JOB_MEMORY",
    "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE",
    "JOB_OBJECT_LIMIT_PROCESS_MEMORY",
    "JOB_OBJECT_LIMIT_WORKINGSET",
    "WINDOWS_CAPABILITY_SIDS",
    "WINDOWS_SANDBOX_BACKEND_NAME",
    "WINDOWS_SANDBOX_PRIORITY",
    "WIN_CAPABILITY_INTERNET_CLIENT",
    "WIN_CAPABILITY_INTERNET_CLIENT_SID",
    "Win32NativeSandboxAdapter",
    "WindowsAppContainerPolicy",
    "WindowsDirectoryAclGrant",
    "WindowsJobObjectLimits",
    "WindowsSandboxAdapter",
    "WindowsSandboxBackend",
    "compile_windows_sandbox_policy",
    "register_windows_sandbox",
    "sanitize_appcontainer_name",
]
