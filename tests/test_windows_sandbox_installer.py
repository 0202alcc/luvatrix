from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from typing import Any, Sequence

import pytest

from luvatrix_core.core.app_storage import InvalidAppIdError
from luvatrix_core.core.sandbox import (
    DEFAULT_SANDBOX_REGISTRY,
    ProcessSandboxLauncher,
    SandboxBackend,
    SandboxBackendRegistry,
    SandboxPolicy,
    SandboxPolicyError,
    SandboxUnavailableError,
    unregister_sandbox_backend,
)
from luvatrix_core.core.sandbox_windows import (
    APPCONTAINER_NAME_PREFIX,
    DEFAULT_JOB_OBJECT_LIMIT_FLAGS,
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
    JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION,
    JOB_OBJECT_LIMIT_JOB_MEMORY,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOB_OBJECT_LIMIT_PROCESS_MEMORY,
    WIN_CAPABILITY_INTERNET_CLIENT,
    WIN_CAPABILITY_INTERNET_CLIENT_SID,
    WINDOWS_SANDBOX_BACKEND_NAME,
    WINDOWS_SANDBOX_PRIORITY,
    WindowsAppContainerPolicy,
    WindowsDirectoryAclGrant,
    WindowsJobObjectLimits,
    WindowsSandboxAdapter,
    WindowsSandboxBackend,
    compile_windows_sandbox_policy,
    register_windows_sandbox,
    sanitize_appcontainer_name,
)
from luvatrix_core.install.windows_app import (
    CRED_TYPE_GENERIC,
    DEFAULT_AUMID_PREFIX,
    WINDOWS_CREDENTIAL_TARGET_PREFIX,
    WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX,
    WindowsAppInstallError,
    WindowsCredentialAdapter,
    WindowsCredentialError,
    WindowsCredentialManagerBackend,
    WindowsCredentialRecord,
    WindowsCredentialUnavailableError,
    WindowsPathEscapeError,
    WindowsShortcutSpec,
    WindowsStartMenuEntryResult,
    default_windows_start_menu_dir,
    install_windows_start_menu_entry,
    remove_windows_start_menu_entry,
    sanitize_app_user_model_id,
    windows_credential_target_name,
)
from luvatrix_core.platform.macos.keychain import (
    SECRETS_CAPABILITY,
    AppSecretsService,
    SecretsPermissionDeniedError,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class FakeWindowsSandboxAdapter:
    """Deterministic in-memory Windows AppContainer + Job Object adapter for Linux CI."""

    def __init__(
        self,
        *,
        supported: bool = True,
        fail_profile: bool = False,
        fail_acls: bool = False,
        fail_job_create: bool = False,
        fail_job_assign: bool = False,
    ) -> None:
        self.supported = supported
        self.fail_profile = fail_profile
        self.fail_acls = fail_acls
        self.fail_job_create = fail_job_create
        self.fail_job_assign = fail_job_assign
        self.events: list[str] = []
        self.created_profiles: list[WindowsAppContainerPolicy] = []
        self.applied_acls: list[tuple[str, tuple[WindowsDirectoryAclGrant, ...]]] = []
        self.created_jobs: dict[int, WindowsJobObjectLimits] = {}
        self.assigned_pids: dict[int, list[int]] = {}
        self.terminated_jobs: list[tuple[int, int]] = []
        self.closed_jobs: list[int] = []
        self._next_job_handle = 100

    def is_supported(self) -> bool:
        return self.supported

    def ensure_appcontainer_profile(self, compiled: WindowsAppContainerPolicy) -> str:
        self.events.append("ensure_profile")
        if self.fail_profile:
            raise OSError("simulated CreateAppContainerProfile failure")
        self.created_profiles.append(compiled)
        return f"S-1-15-2-999-{len(self.created_profiles)}"

    def apply_directory_acls(
        self,
        appcontainer_sid: str,
        grants: Sequence[WindowsDirectoryAclGrant],
    ) -> None:
        self.events.append("apply_acls")
        if self.fail_acls:
            raise OSError("simulated SetNamedSecurityInfoW failure")
        self.applied_acls.append((appcontainer_sid, tuple(grants)))

    def create_job_object(
        self,
        limits: WindowsJobObjectLimits,
        *,
        name: str | None = None,
    ) -> int:
        _ = name
        self.events.append("create_job")
        if self.fail_job_create:
            raise OSError("simulated CreateJobObjectW failure")
        handle = self._next_job_handle
        self._next_job_handle += 1
        self.created_jobs[handle] = limits
        self.assigned_pids[handle] = []
        return handle

    def assign_process_to_job(
        self,
        job_handle: Any,
        pid: int,
        process_handle: Any | None = None,
    ) -> None:
        _ = process_handle
        self.events.append("assign_job")
        if self.fail_job_assign:
            raise OSError("simulated AssignProcessToJobObject failure")
        self.assigned_pids.setdefault(int(job_handle), []).append(int(pid))

    def terminate_job(self, job_handle: Any, *, exit_code: int = 1) -> None:
        self.events.append("terminate_job")
        self.terminated_jobs.append((int(job_handle), int(exit_code)))

    def close_job_object(self, job_handle: Any) -> None:
        self.events.append("close_job")
        self.closed_jobs.append(int(job_handle))


class FakeWindowsCredentialAdapter:
    """Deterministic in-memory Windows Credential Manager adapter for offline CI."""

    def __init__(self, *, available: bool = True, fail_on_write: str | None = None) -> None:
        self.available = available
        self.fail_on_write = fail_on_write
        self.records: dict[tuple[int, str], WindowsCredentialRecord] = {}
        self.operations: list[tuple[str, str, int]] = []

    def is_available(self) -> bool:
        return self.available

    def read_credential(
        self,
        target_name: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> WindowsCredentialRecord | None:
        self.operations.append(("read", target_name, cred_type))
        return self.records.get((cred_type, target_name))

    def write_credential(
        self,
        target_name: str,
        secret_bytes: bytes,
        *,
        cred_type: int = CRED_TYPE_GENERIC,
        username: str | None = None,
        persist: int = 2,
    ) -> None:
        self.operations.append(("write", target_name, cred_type))
        if self.fail_on_write is not None:
            raise OSError(f"CredWriteW failed: {self.fail_on_write}")
        self.records[(cred_type, target_name)] = WindowsCredentialRecord(
            target_name=target_name,
            cred_type=cred_type,
            secret_bytes=bytes(secret_bytes),
            username=username,
            persist=persist,
        )

    def delete_credential(
        self,
        target_name: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> bool:
        self.operations.append(("delete", target_name, cred_type))
        return self.records.pop((cred_type, target_name), None) is not None

    def enumerate_targets(
        self,
        filter_prefix: str,
        cred_type: int = CRED_TYPE_GENERIC,
    ) -> list[str]:
        self.operations.append(("enumerate", filter_prefix, cred_type))
        return sorted(
            target
            for (ctype, target) in self.records
            if ctype == cred_type and target.startswith(filter_prefix)
        )


class TestWindowsAppContainerPolicyCompilation:
    def test_sanitize_appcontainer_name_is_deterministic_bounded_and_rejects_bad_ids(self) -> None:
        assert sanitize_appcontainer_name("dev.alec.demo") == f"{APPCONTAINER_NAME_PREFIX}.dev.alec.demo"
        assert sanitize_appcontainer_name("dev.alec.my_app-1") == "Luvatrix.AppContainer.dev.alec.my_app-1"

        long_id = "dev.alec." + ("segment." * 20) + "app"
        long_name_1 = sanitize_appcontainer_name(long_id)
        long_name_2 = sanitize_appcontainer_name(long_id)
        assert long_name_1 == long_name_2
        assert long_name_1.startswith("Luvatrix.AppContainer.")
        assert len(long_name_1) <= 64

        for bad in ("", "   ", "../escape", "a/b", "a\\b", "bad\x00id", "bad\nid"):
            with pytest.raises(SandboxPolicyError):
                sanitize_appcontainer_name(bad)

    def test_compile_policy_defaults_no_network_acls_env_and_job_limits(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        ro_a = tmp_path / "ro_a"
        ro_b = tmp_path / "ro_b"
        rt_lib = tmp_path / "runtime_lib"
        tmp_dir = tmp_path / "app_tmp"
        cache_dir = tmp_path / "app_cache"
        rw_data = tmp_path / "rw_data"
        for d in (app_dir, ro_a, ro_b, rt_lib, tmp_dir, cache_dir, rw_data):
            d.mkdir()

        policy_1 = SandboxPolicy(
            app_id="dev.luvatrix.win_strict",
            app_dir=app_dir,
            temp_dir=tmp_dir,
            cache_dir=cache_dir,
            read_only_paths=(ro_b, ro_a),
            read_write_paths=(rw_data,),
            runtime_read_paths=(rt_lib,),
            allow_env=("NO_COLOR",),
        )
        policy_2 = SandboxPolicy(
            app_id="dev.luvatrix.win_strict",
            app_dir=app_dir,
            temp_dir=tmp_dir,
            cache_dir=cache_dir,
            read_only_paths=(ro_a, ro_b),
            read_write_paths=(rw_data,),
            runtime_read_paths=(rt_lib,),
            allow_env=("NO_COLOR",),
        )
        host_env = {
            "PATH": "/usr/bin:/bin",
            "NO_COLOR": "1",
            "AWS_SECRET_ACCESS_KEY": "must-not-leak",
            "OPENAI_API_KEY": "must-not-leak",
            "GITHUB_TOKEN": "must-not-leak",
            "ARBITRARY_HOST_VAR": "must-not-leak",
        }

        compiled_1 = compile_windows_sandbox_policy(policy_1, host_env=host_env)
        compiled_2 = compile_windows_sandbox_policy(policy_2, host_env=host_env)

        assert isinstance(compiled_1, WindowsAppContainerPolicy)
        assert compiled_1 == compiled_2
        assert compiled_1.policy_sha256 == compiled_2.policy_sha256
        assert compiled_1.container_name == "Luvatrix.AppContainer.dev.luvatrix.win_strict"

        # Default: zero capability SIDs (no network access)
        assert compiled_1.allow_network is False
        assert compiled_1.capabilities == ()
        assert compiled_1.capability_sids == ()

        # Explicit ACL grants: read-only vs read-write
        grants_by_path = {g.path: g.access for g in compiled_1.acl_grants}
        for ro in (app_dir, ro_a, ro_b, rt_lib):
            assert grants_by_path[str(ro.resolve())] == "read"
        for rw in (tmp_dir, cache_dir, rw_data):
            assert grants_by_path[str(rw.resolve())] == "read_write"
        assert str(app_dir.resolve()) in {str(p) for p in compiled_1.read_paths}
        assert str(app_dir.resolve()) not in {str(p) for p in compiled_1.write_paths}

        # Scrubbed environment
        env_map = compiled_1.env_dict()
        assert env_map["LUVATRIX_APP_ID"] == "dev.luvatrix.win_strict"
        assert env_map["NO_COLOR"] == "1"
        assert env_map["TMPDIR"] == str(tmp_dir.resolve())
        for forbidden in ("AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN", "ARBITRARY_HOST_VAR"):
            assert forbidden not in env_map

        # Job Object limits default to KILL_ON_JOB_CLOSE | DIE_ON_UNHANDLED_EXCEPTION
        expected_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        assert DEFAULT_JOB_OBJECT_LIMIT_FLAGS == expected_flags
        assert compiled_1.job_object_limits.limit_flags == expected_flags
        assert compiled_1.job_object_limits.job_memory_limit_bytes is None
        assert compiled_1.job_object_limits.process_memory_limit_bytes is None
        assert compiled_1.job_object_limits.active_process_limit is None

    def test_network_capability_sid_added_only_when_allow_network_true(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()

        # Tier 2 host-mediated network.hosts keeps child networkless
        tier2 = SandboxPolicy.from_capabilities(
            app_id="dev.luvatrix.tier2_net",
            app_dir=app_dir,
            granted_capabilities=["window.write", "network.hosts:api.example.com"],
        )
        compiled_tier2 = compile_windows_sandbox_policy(tier2)
        assert compiled_tier2.allow_network is False
        assert compiled_tier2.capabilities == ()
        assert compiled_tier2.capability_sids == ()

        # Tier 3 network.any enables allow_network=True -> adds internetClient SID only
        tier3 = SandboxPolicy.from_capabilities(
            app_id="dev.luvatrix.tier3_net",
            app_dir=app_dir,
            granted_capabilities=["window.write", "network.any"],
        )
        compiled_tier3 = compile_windows_sandbox_policy(tier3)
        assert compiled_tier3.allow_network is True
        assert compiled_tier3.capabilities == (WIN_CAPABILITY_INTERNET_CLIENT,)
        assert compiled_tier3.capability_sids == (WIN_CAPABILITY_INTERNET_CLIENT_SID,)

    def test_optional_job_object_memory_and_process_limits(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        policy = SandboxPolicy(app_id="dev.luvatrix.limits", app_dir=app_dir)

        compiled = compile_windows_sandbox_policy(
            policy,
            job_memory_limit_bytes=256 * 1024 * 1024,
            process_memory_limit_bytes=128 * 1024 * 1024,
            active_process_limit=4,
        )
        limits = compiled.job_object_limits
        assert limits.limit_flags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        assert limits.limit_flags & JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        assert limits.limit_flags & JOB_OBJECT_LIMIT_JOB_MEMORY
        assert limits.limit_flags & JOB_OBJECT_LIMIT_PROCESS_MEMORY
        assert limits.limit_flags & JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        assert limits.job_memory_limit_bytes == 256 * 1024 * 1024
        assert limits.process_memory_limit_bytes == 128 * 1024 * 1024
        assert limits.active_process_limit == 4

        with pytest.raises(SandboxPolicyError):
            compile_windows_sandbox_policy(policy, job_memory_limit_bytes=0)
        with pytest.raises(SandboxPolicyError):
            compile_windows_sandbox_policy(policy, process_memory_limit_bytes=-1)
        with pytest.raises(SandboxPolicyError):
            compile_windows_sandbox_policy(policy, active_process_limit=0)
        with pytest.raises(SandboxPolicyError):
            compile_windows_sandbox_policy(policy, active_process_limit=True)  # type: ignore[arg-type]

        # Compiled policy is immutable and hashable for backend caching
        assert isinstance(hash(compiled), int)

    def test_compile_policy_rejects_control_chars_in_acl_paths(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        policy = SandboxPolicy(
            app_id="dev.luvatrix.bad_acl",
            app_dir=app_dir,
            read_only_paths=(tmp_path / "bad\npath",),
        )
        with pytest.raises(SandboxPolicyError):
            compile_windows_sandbox_policy(policy)


class TestWindowsSandboxBackendFailClosedAndLifecycle:
    def test_protocol_and_identity(self) -> None:
        backend = WindowsSandboxBackend()
        assert isinstance(backend, SandboxBackend)
        assert backend.name == WINDOWS_SANDBOX_BACKEND_NAME
        assert backend.name == "windows-appcontainer"
        assert backend.platforms == ("windows",)

    def test_fail_closed_on_linux_without_mock_adapter(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        policy = SandboxPolicy(app_id="dev.luvatrix.win_closed", app_dir=app_dir, fail_closed=True)

        backend = WindowsSandboxBackend(platform_provider=lambda: "linux")
        assert backend.is_available() is False
        with pytest.raises(SandboxUnavailableError):
            backend.prepare_launch([sys.executable, "-c", "pass"], policy=policy, env={}, cwd=app_dir)

        registry = SandboxBackendRegistry()
        registry.register(backend, priority=WINDOWS_SANDBOX_PRIORITY)
        launcher = ProcessSandboxLauncher(registry=registry, platform="windows")
        marker = app_dir / "must_not_run.txt"
        with pytest.raises(SandboxUnavailableError):
            launcher.launch(
                [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"],
                policy=policy,
            )
        assert not marker.exists()

    @pytest.mark.parametrize(
        "adapter_kwargs",
        [
            {"supported": False},
            {"fail_profile": True},
            {"fail_acls": True},
            {"fail_job_create": True},
        ],
    )
    def test_fail_closed_when_adapter_setup_fails(
        self,
        tmp_path: Path,
        adapter_kwargs: dict[str, bool],
    ) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        policy = SandboxPolicy(app_id="dev.luvatrix.win_err", app_dir=app_dir, fail_closed=True)
        adapter = FakeWindowsSandboxAdapter(**adapter_kwargs)
        assert isinstance(adapter, WindowsSandboxAdapter)
        backend = WindowsSandboxBackend(win32_adapter=adapter)

        with pytest.raises(SandboxUnavailableError):
            backend.prepare_launch([sys.executable, "-c", "pass"], policy=policy, env={}, cwd=app_dir)

    def test_fail_closed_when_job_assign_fails_tears_down_spawned_process_and_closes_job(
        self,
        tmp_path: Path,
    ) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        policy = SandboxPolicy(app_id="dev.luvatrix.job_assign_fail", app_dir=app_dir, fail_closed=True)
        adapter = FakeWindowsSandboxAdapter(fail_job_assign=True)
        backend = WindowsSandboxBackend(win32_adapter=adapter)
        registry = SandboxBackendRegistry()
        register_windows_sandbox(registry=registry, backend=backend)

        launcher = ProcessSandboxLauncher(registry=registry, platform="windows")
        with pytest.raises(SandboxUnavailableError, match="Job Object"):
            launcher.launch([sys.executable, "-c", "import time; time.sleep(30)"], policy=policy)

        assert len(adapter.created_jobs) == 1
        job_handle = next(iter(adapter.created_jobs))
        assert job_handle in adapter.closed_jobs

    def test_mock_win32_spawn_assigns_job_object_and_tears_down_on_close(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        tmp_dir = tmp_path / "tmp"
        app_dir.mkdir()
        tmp_dir.mkdir()

        adapter = FakeWindowsSandboxAdapter()
        backend = WindowsSandboxBackend(
            win32_adapter=adapter,
            job_memory_limit_bytes=64 * 1024 * 1024,
            active_process_limit=2,
        )
        assert backend.is_available() is True

        registry = SandboxBackendRegistry()
        register_windows_sandbox(registry=registry, backend=backend)
        launcher = ProcessSandboxLauncher(registry=registry, platform="windows")

        policy = SandboxPolicy(
            app_id="dev.luvatrix.win_e2e",
            app_dir=app_dir,
            temp_dir=tmp_dir,
            fail_closed=True,
            allow_env=("SAFE_WIN_FLAG",),
        )
        host_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "SAFE_WIN_FLAG": "yes",
            "AWS_SECRET_ACCESS_KEY": "must-not-leak",
            "OPENAI_API_KEY": "must-not-leak",
        }
        code = (
            "import json, os; "
            "print(json.dumps({"
            "'app_id': os.environ.get('LUVATRIX_APP_ID'), "
            "'safe_flag': os.environ.get('SAFE_WIN_FLAG'), "
            "'has_aws': 'AWS_SECRET_ACCESS_KEY' in os.environ, "
            "'pid': os.getpid()"
            "}))"
        )

        with launcher.launch([sys.executable, "-c", code], policy=policy, host_env=host_env) as supervised:
            assert supervised.backend_name == WINDOWS_SANDBOX_BACKEND_NAME
            assert supervised.sandboxed is True
            assert supervised.metadata["container_name"] == "Luvatrix.AppContainer.dev.luvatrix.win_e2e"
            assert supervised.metadata["capability_sids"] == []
            assert supervised.metadata["job_limit_flags"] & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            assert supervised.metadata["job_limit_flags"] & JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            assert supervised.proc.stdout is not None
            child_info = json.loads(supervised.proc.stdout.read().strip())
            assert supervised.wait(timeout=5.0) == 0
            spawned_pid = supervised.pid

        assert child_info["app_id"] == "dev.luvatrix.win_e2e"
        assert child_info["safe_flag"] == "yes"
        assert child_info["has_aws"] is False
        assert child_info["pid"] == spawned_pid

        # Adapter lifecycle ran completely: profile -> ACLs -> job -> assign -> terminate -> close (idempotent)
        assert adapter.events[:4] == ["ensure_profile", "apply_acls", "create_job", "assign_job"]
        assert "terminate_job" in adapter.events
        assert "close_job" in adapter.events
        assert len(adapter.created_jobs) == 1
        job_handle = next(iter(adapter.created_jobs))
        assert adapter.assigned_pids[job_handle] == [spawned_pid]
        assert adapter.closed_jobs == [job_handle]

    def test_direct_prepare_launch_scrubs_secrets_and_idempotent_cleanup(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        adapter = FakeWindowsSandboxAdapter()
        backend = WindowsSandboxBackend(win32_adapter=adapter)
        policy = SandboxPolicy(app_id="dev.luvatrix.direct_prep", app_dir=app_dir)

        prepared = backend.prepare_launch(
            [sys.executable, "-c", "pass"],
            policy=policy,
            env={
                "PATH": "/usr/bin:/bin",
                "AWS_SECRET_ACCESS_KEY": "must-not-pass",
                "GITHUB_TOKEN": "must-not-pass",
                "SAFE_KEY": "keep-me",
            },
            cwd=app_dir,
        )
        assert "AWS_SECRET_ACCESS_KEY" not in prepared.env
        assert "GITHUB_TOKEN" not in prepared.env
        assert prepared.env["SAFE_KEY"] == "keep-me"
        assert prepared.env["LUVATRIX_APP_ID"] == "dev.luvatrix.direct_prep"

        assert prepared.cleanup is not None
        prepared.cleanup()
        prepared.cleanup()
        assert len(adapter.closed_jobs) == 1

    def test_register_windows_sandbox_custom_and_default_registry(self) -> None:
        custom_registry = SandboxBackendRegistry()
        registered = register_windows_sandbox(registry=custom_registry)
        assert isinstance(registered, WindowsSandboxBackend)
        assert custom_registry.get(WINDOWS_SANDBOX_BACKEND_NAME) is registered

        # Default replace=True is idempotent; replace=False rejects duplicates
        replaced = register_windows_sandbox(registry=custom_registry)
        assert custom_registry.get(WINDOWS_SANDBOX_BACKEND_NAME) is replaced
        with pytest.raises(ValueError):
            register_windows_sandbox(registry=custom_registry, replace=False)

        # Registering on DEFAULT_SANDBOX_REGISTRY works cleanly
        previous = DEFAULT_SANDBOX_REGISTRY.get(WINDOWS_SANDBOX_BACKEND_NAME)
        try:
            unregister_sandbox_backend(WINDOWS_SANDBOX_BACKEND_NAME)
            default_registered = register_windows_sandbox()
            assert DEFAULT_SANDBOX_REGISTRY.get(WINDOWS_SANDBOX_BACKEND_NAME) is default_registered
        finally:
            unregister_sandbox_backend(WINDOWS_SANDBOX_BACKEND_NAME)
            if previous is not None:
                DEFAULT_SANDBOX_REGISTRY.register(previous, priority=WINDOWS_SANDBOX_PRIORITY, replace=True)


class TestWindowsAppUserModelIdAndStartMenuInstaller:
    def test_sanitize_app_user_model_id_valid_long_and_invalid(self) -> None:
        assert sanitize_app_user_model_id("dev.alec.json_inspector") == (
            f"{DEFAULT_AUMID_PREFIX}.dev.alec.json_inspector"
        )
        assert sanitize_app_user_model_id("dev.alec.My App!") == "Luvatrix.App.dev.alec.My-App"

        # Bounded to Windows 128-char AUMID ceiling with deterministic hash suffix
        long_id = "dev.alec." + ("component." * 20) + "app"
        aumid_1 = sanitize_app_user_model_id(long_id)
        aumid_2 = sanitize_app_user_model_id(long_id)
        assert aumid_1 == aumid_2
        assert aumid_1.startswith("Luvatrix.App.")
        assert len(aumid_1) <= 128

        for bad in ("", "   ", "../escape", "a/b", "a\\b", "app\x00id", "app\nid", "app\rid", "app\tid"):
            with pytest.raises(WindowsAppInstallError):
                sanitize_app_user_model_id(bad)

    def test_default_windows_start_menu_dir_resolution(self, tmp_path: Path) -> None:
        appdata = tmp_path / "Roaming"
        resolved = default_windows_start_menu_dir(env={"APPDATA": str(appdata)})
        assert resolved == (
            appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Luvatrix Apps"
        )

        fallback_home = tmp_path / "UserHome"
        fallback = default_windows_start_menu_dir(env={}, home=fallback_home)
        assert fallback == (
            fallback_home
            / "AppData"
            / "Roaming"
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Luvatrix Apps"
        )

        override_dir = tmp_path / "CustomStartMenu"
        assert default_windows_start_menu_dir(
            env={"LUVATRIX_WINDOWS_START_MENU_DIR": str(override_dir), "APPDATA": str(appdata)}
        ) == override_dir

    def test_install_and_remove_start_menu_entry_with_lnk_hook(self, tmp_path: Path) -> None:
        start_menu_dir = tmp_path / "StartMenu"
        app_dir = tmp_path / "my_app"
        app_dir.mkdir()
        icon_file = app_dir / "assets" / "icon.ico"
        icon_file.parent.mkdir()
        icon_file.write_bytes(b"\x00\x00\x01\x00")

        lnk_calls: list[tuple[Path, WindowsShortcutSpec]] = []

        class FakeLnkGenerator:
            def write_lnk(self, lnk_path: Path, spec: WindowsShortcutSpec) -> Path:
                lnk_calls.append((lnk_path, spec))
                lnk_path.write_bytes(b"FAKE-LNK:" + spec.app_user_model_id.encode("utf-8"))
                return lnk_path

        result = install_windows_start_menu_entry(
            app_id="dev.alec.json_inspector",
            display_name="JSON Inspector",
            start_menu_dir=start_menu_dir,
            working_directory=app_dir,
            icon_path=icon_file,
            app_dir=app_dir,
            description="Inspect JSON natively",
            lnk_generator=FakeLnkGenerator(),
        )

        assert isinstance(result, WindowsStartMenuEntryResult)
        assert result.app_id == "dev.alec.json_inspector"
        assert result.display_name == "JSON Inspector"
        assert result.app_user_model_id == "Luvatrix.App.dev.alec.json_inspector"
        assert result.descriptor_path == start_menu_dir / f"JSON Inspector{WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX}"
        assert result.descriptor_path.is_file()
        assert result.lnk_path == start_menu_dir / "JSON Inspector.lnk"
        assert result.lnk_path.is_file()
        assert len(lnk_calls) == 1

        payload = json.loads(result.descriptor_path.read_text(encoding="utf-8"))
        assert payload["AppUserModelID"] == "Luvatrix.App.dev.alec.json_inspector"
        assert payload["target"] == "luvatrix"
        assert payload["arguments"] == ["run-app", "--installed", "dev.alec.json_inspector"]
        assert payload["working_directory"] == str(app_dir)
        assert payload["icon_path"] == str(icon_file)
        assert payload["app_id"] == "dev.alec.json_inspector"
        assert payload["display_name"] == "JSON Inspector"
        assert payload["description"] == "Inspect JSON natively"

        # No leftover temp files in start_menu_dir
        assert sorted(p.name for p in start_menu_dir.iterdir()) == [
            "JSON Inspector.lnk",
            "JSON Inspector.luvatrix-shortcut.json",
        ]

        # Removal cleans up both descriptor JSON and .lnk cleanly and is idempotent
        assert remove_windows_start_menu_entry("JSON Inspector", start_menu_dir=start_menu_dir) is True
        assert not result.descriptor_path.exists()
        assert not result.lnk_path.exists()
        assert remove_windows_start_menu_entry("JSON Inspector", start_menu_dir=start_menu_dir) is False
        with pytest.raises(FileNotFoundError):
            remove_windows_start_menu_entry(
                "JSON Inspector",
                start_menu_dir=start_menu_dir,
                missing_ok=False,
            )

    def test_start_menu_callable_lnk_hook_atomic_overwrite_and_remove_by_path(
        self,
        tmp_path: Path,
    ) -> None:
        start_menu_dir = tmp_path / "StartMenu"

        def write_lnk_fn(lnk_path: Path, spec: WindowsShortcutSpec) -> Path:
            lnk_path.write_text(f"target={spec.target};aumid={spec.app_user_model_id}", encoding="utf-8")
            return lnk_path

        first = install_windows_start_menu_entry(
            app_id="dev.alec.notes",
            display_name="Notes",
            start_menu_dir=start_menu_dir,
            extra_args=("--render", "windows"),
            description="v1",
            lnk_generator=write_lnk_fn,
        )
        second = install_windows_start_menu_entry(
            app_id="dev.alec.notes",
            display_name="Notes",
            start_menu_dir=start_menu_dir,
            description="v2",
            lnk_generator=write_lnk_fn,
        )
        assert second.descriptor_path == first.descriptor_path
        payload = json.loads(second.descriptor_path.read_text(encoding="utf-8"))
        assert payload["description"] == "v2"
        assert payload["arguments"] == ["run-app", "--installed", "dev.alec.notes"]
        assert second.lnk_path is not None and second.lnk_path.is_file()

        # Removal by descriptor Path removes both descriptor and sibling .lnk
        assert remove_windows_start_menu_entry(second.descriptor_path, start_menu_dir=start_menu_dir) is True
        assert not second.descriptor_path.exists()
        assert not second.lnk_path.exists()

    def test_start_menu_rejects_traversal_reserved_names_symlinks_and_control_chars(
        self,
        tmp_path: Path,
    ) -> None:
        start_menu_dir = tmp_path / "StartMenu"
        start_menu_dir.mkdir()
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        outside_file = tmp_path / "outside.ico"
        outside_file.write_bytes(b"icon")

        bad_names = (
            "",
            "   ",
            ".",
            "..",
            "../evil",
            "sub/app",
            "sub\\app",
            "bad:name",
            "bad*name",
            "bad?name",
            'bad"name',
            "bad<name>",
            "bad|name",
            "bad\nname",
            "bad\rname",
            "bad\x00name",
            "CON",
            "nul",
            "COM1",
            "LPT9",
            "trailing.",
        )
        for bad_name in bad_names:
            with pytest.raises(WindowsPathEscapeError):
                install_windows_start_menu_entry(
                    app_id="dev.alec.safe",
                    display_name=bad_name,
                    start_menu_dir=start_menu_dir,
                )

        # Traversal & control-char rejection on target, arguments, working_directory, icon_path
        with pytest.raises(WindowsAppInstallError):
            install_windows_start_menu_entry(
                app_id="dev.alec.safe",
                display_name="Safe App",
                start_menu_dir=start_menu_dir,
                target="luvatrix\n--evil",
            )
        with pytest.raises(WindowsAppInstallError):
            install_windows_start_menu_entry(
                app_id="dev.alec.safe",
                display_name="Safe App",
                start_menu_dir=start_menu_dir,
                extra_args=("--flag\r\n",),
            )
        with pytest.raises(WindowsPathEscapeError):
            install_windows_start_menu_entry(
                app_id="dev.alec.safe",
                display_name="Safe App",
                start_menu_dir=start_menu_dir,
                working_directory="../escape",
            )
        with pytest.raises(WindowsPathEscapeError):
            install_windows_start_menu_entry(
                app_id="dev.alec.safe",
                display_name="Safe App",
                start_menu_dir=start_menu_dir,
                app_dir=app_dir,
                icon_path="../outside.ico",
            )

        # Symlink icon escape inside app_dir rejected
        if os.name == "posix":
            symlink_icon = app_dir / "link.ico"
            symlink_icon.symlink_to(outside_file)
            with pytest.raises(WindowsPathEscapeError):
                install_windows_start_menu_entry(
                    app_id="dev.alec.safe",
                    display_name="Safe App",
                    start_menu_dir=start_menu_dir,
                    app_dir=app_dir,
                    icon_path="link.ico",
                )

            # Refuses to overwrite or remove a symlink descriptor
            victim = tmp_path / "victim.json"
            victim.write_text("{}", encoding="utf-8")
            symlink_desc = start_menu_dir / f"SymlinkApp{WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX}"
            symlink_desc.symlink_to(victim)
            with pytest.raises(WindowsPathEscapeError):
                install_windows_start_menu_entry(
                    app_id="dev.alec.safe",
                    display_name="SymlinkApp",
                    start_menu_dir=start_menu_dir,
                )
            with pytest.raises(WindowsPathEscapeError):
                remove_windows_start_menu_entry("SymlinkApp", start_menu_dir=start_menu_dir)
            assert victim.exists()

        # Removal rejects traversal & outside-dir paths
        with pytest.raises(WindowsPathEscapeError):
            remove_windows_start_menu_entry("../escape", start_menu_dir=start_menu_dir)
        outside_desc = tmp_path / f"Outside{WINDOWS_SHORTCUT_DESCRIPTOR_SUFFIX}"
        outside_desc.write_text("{}", encoding="utf-8")
        with pytest.raises(WindowsPathEscapeError):
            remove_windows_start_menu_entry(outside_desc, start_menu_dir=start_menu_dir)
        assert outside_desc.exists()


class TestWindowsCredentialManagerBackend:
    def test_target_name_formatting_and_validation(self) -> None:
        assert (
            windows_credential_target_name("dev.alec.alpha", "oauth/token")
            == f"{WINDOWS_CREDENTIAL_TARGET_PREFIX}:dev.alec.alpha:oauth/token"
        )
        assert (
            windows_credential_target_name("dev.alec.alpha", "provider:api_key")
            == "LuvatrixApp:dev.alec.alpha:provider:api_key"
        )

        for bad_app_id in ("", "../escape", "a:b", "a*b", "CON", "app\x00id"):
            with pytest.raises(InvalidAppIdError):
                windows_credential_target_name(bad_app_id, "key")

        for bad_key in ("", "k\x00bad", "k\nbad", "k\rbad", "k" * 1025):
            with pytest.raises(ValueError):
                windows_credential_target_name("dev.alec.alpha", bad_key)

    def test_fail_closed_unavailable_on_non_windows_without_adapter(self) -> None:
        backend = WindowsCredentialManagerBackend(platform_name="linux")
        with pytest.raises(WindowsCredentialUnavailableError):
            backend.get_secret("dev.alec.alpha", "token")
        with pytest.raises(WindowsCredentialUnavailableError):
            backend.set_secret("dev.alec.alpha", "token", "secret-val")
        with pytest.raises(WindowsCredentialUnavailableError):
            backend.delete_secret("dev.alec.alpha", "token")
        with pytest.raises(WindowsCredentialUnavailableError):
            backend.list_keys("dev.alec.alpha")

        unavailable_adapter = FakeWindowsCredentialAdapter(available=False)
        backend_unavail = WindowsCredentialManagerBackend(adapter=unavailable_adapter)
        with pytest.raises(WindowsCredentialUnavailableError):
            backend_unavail.get_secret("dev.alec.alpha", "token")

    def test_round_trip_crud_cred_type_generic_and_per_app_isolation(self) -> None:
        adapter = FakeWindowsCredentialAdapter()
        assert isinstance(adapter, WindowsCredentialAdapter)
        backend = WindowsCredentialManagerBackend(adapter=adapter)

        assert backend.get_secret("dev.alec.alpha", "api_key") is None
        assert backend.list_keys("dev.alec.alpha") == []
        assert backend.delete_secret("dev.alec.alpha", "api_key") is False

        multiline = "line1\nline2-unicode-\u2603"
        backend.set_secret("dev.alec.alpha", "oauth/google", multiline)
        backend.set_secret("dev.alec.alpha", "oauth/github", "ghp_alpha_secret")
        backend.set_secret("dev.alec.alpha", "empty_val", "")
        backend.set_secret("dev.alec.alpha", "colon:key", "colon-val")

        # Exact target names & CRED_TYPE_GENERIC used
        assert (CRED_TYPE_GENERIC, "LuvatrixApp:dev.alec.alpha:oauth/google") in adapter.records
        assert (CRED_TYPE_GENERIC, "LuvatrixApp:dev.alec.alpha:oauth/github") in adapter.records
        assert (CRED_TYPE_GENERIC, "LuvatrixApp:dev.alec.alpha:colon:key") in adapter.records

        assert backend.get_secret("dev.alec.alpha", "oauth/google") == multiline
        assert backend.get_secret("dev.alec.alpha", "empty_val") == ""
        assert backend.get_secret("dev.alec.alpha", "colon:key") == "colon-val"
        assert backend.list_keys("dev.alec.alpha") == [
            "colon:key",
            "empty_val",
            "oauth/github",
            "oauth/google",
        ]
        assert backend.list_keys("dev.alec.alpha", prefix="oauth/") == [
            "oauth/github",
            "oauth/google",
        ]

        # Strict per-app isolation: beta and prefix-adjacent alpha2 cannot read, list, or delete alpha's secrets
        backend.set_secret("dev.alec.alpha2", "oauth/github", "ghp_alpha2_secret")
        assert backend.get_secret("dev.alec.beta", "oauth/github") is None
        assert backend.list_keys("dev.alec.beta") == []
        assert backend.delete_secret("dev.alec.beta", "oauth/github") is False
        assert backend.list_keys("dev.alec.alpha") == [
            "colon:key",
            "empty_val",
            "oauth/github",
            "oauth/google",
        ]
        assert backend.list_keys("dev.alec.alpha2") == ["oauth/github"]

        backend.set_secret("dev.alec.beta", "oauth/github", "ghp_beta_secret")
        assert backend.get_secret("dev.alec.alpha", "oauth/github") == "ghp_alpha_secret"
        assert backend.get_secret("dev.alec.beta", "oauth/github") == "ghp_beta_secret"

        # Overwrite and delete
        backend.set_secret("dev.alec.alpha", "oauth/github", "ghp_alpha_rotated")
        assert backend.get_secret("dev.alec.alpha", "oauth/github") == "ghp_alpha_rotated"
        assert backend.delete_secret("dev.alec.alpha", "oauth/github") is True
        assert backend.delete_secret("dev.alec.alpha", "oauth/github") is False
        assert backend.get_secret("dev.alec.alpha", "oauth/github") is None
        assert backend.get_secret("dev.alec.beta", "oauth/github") == "ghp_beta_secret"

    def test_error_scrubbing_never_leaks_secret_values(self) -> None:
        secret_value = "super-sensitive-windows-cred-value-999"
        failing_adapter = FakeWindowsCredentialAdapter(fail_on_write=secret_value)
        backend = WindowsCredentialManagerBackend(adapter=failing_adapter)

        with pytest.raises(WindowsCredentialError) as exc_info:
            backend.set_secret("dev.alec.alpha", "api_key", secret_value)
        assert secret_value not in str(exc_info.value)

        # Non-string and NUL-containing values rejected without leaking payload
        with pytest.raises(TypeError) as type_exc:
            backend.set_secret("dev.alec.alpha", "api_key", {"raw": secret_value})  # type: ignore[arg-type]
        assert secret_value not in str(type_exc.value)
        with pytest.raises(ValueError) as nul_exc:
            backend.set_secret("dev.alec.alpha", "api_key", f"{secret_value}\x00tail")
        assert secret_value not in str(nul_exc.value)

    def test_integrates_with_p2_pr2_app_secrets_service(self) -> None:
        adapter = FakeWindowsCredentialAdapter()
        backend = WindowsCredentialManagerBackend(adapter=adapter)
        service = AppSecretsService(
            backend=backend,
            capability_gate=lambda _app_id, cap: cap == SECRETS_CAPABILITY,
        )

        # Works cleanly with P2-PR2 capability gating and case-distinct app isolation
        service.set("com.example.App", "token", "upper-token")
        service.set("com.example.app", "token", "lower-token")

        assert service.get("com.example.App", "token") == "upper-token"
        assert service.get("com.example.app", "token") == "lower-token"
        assert service.list_keys("com.example.App") == ["token"]
        assert service.delete("com.example.App", "token") is True
        assert service.get("com.example.App", "token") is None
        assert service.get("com.example.app", "token") == "lower-token"

        with pytest.raises(SecretsPermissionDeniedError):
            service.get("com.example.app", "token", granted_capabilities=set())


class TestLazyTorchFreeImportIsolation:
    def test_modules_import_without_torch_ctypes_or_platform_backends(self) -> None:
        script = textwrap.dedent(
            """
            import json
            import sys

            import luvatrix_core.core.sandbox_windows as sw
            import luvatrix_core.install.windows_app as wa

            sw.WindowsSandboxBackend()
            wa.WindowsCredentialManagerBackend()

            forbidden = (
                "ctypes",
                "win32api",
                "win32con",
                "win32cred",
                "win32security",
                "pywintypes",
                "torch",
                "numpy",
                "PIL",
                "AppKit",
                "Foundation",
                "Quartz",
                "Metal",
                "objc",
                "Security",
                "luvatrix_core.platform.macos",
                "luvatrix_core.platform.windows",
            )
            loaded = [
                prefix
                for prefix in forbidden
                if any(m == prefix or m.startswith(f"{prefix}.") for m in sys.modules)
            ]
            print(json.dumps(loaded))
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPOSITORY_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        assert json.loads(proc.stdout.strip()) == []
