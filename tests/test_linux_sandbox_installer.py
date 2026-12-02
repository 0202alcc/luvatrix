from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import time

import pytest

from luvatrix_core.core.sandbox import (
    DEFAULT_SANDBOX_REGISTRY,
    ProcessGroupSupervisor,
    ProcessSandboxLauncher,
    SandboxBackend,
    SandboxBackendRegistry,
    SandboxPolicy,
    SandboxPolicyError,
    SandboxUnavailableError,
    unregister_sandbox_backend,
)
from luvatrix_core.core.sandbox_linux import (
    DEFAULT_BWRAP_PATH,
    LINUX_SANDBOX_BACKEND_NAME,
    LINUX_SANDBOX_PRIORITY,
    LandlockPolicy,
    LinuxSandboxBackend,
    compile_bwrap_args,
    register_linux_sandbox,
)
from luvatrix_core.install.linux_desktop import (
    CAPABILITY_DESKTOP_NOTIFICATIONS,
    CAPABILITY_DESKTOP_TRAY,
    DBUS_NOTIFICATIONS_BUS,
    DBUS_NOTIFICATIONS_INTERFACE,
    DBUS_SNI_WATCHER_BUS,
    DBUS_SNI_WATCHER_INTERFACE,
    DBusCallRequest,
    DBusCallResponse,
    LibsecretError,
    LibsecretUnavailableError,
    LinuxDesktopError,
    LinuxDesktopHooks,
    LinuxDesktopInstallResult,
    LinuxLibsecretBackend,
    build_desktop_entry,
    default_linux_applications_dir,
    default_linux_icons_dir,
    escape_desktop_exec_arg,
    install_linux_desktop_entry,
    linux_secret_service_name,
    remove_linux_desktop_entry,
    sanitize_desktop_id,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _create_fake_bwrap(
    directory: Path,
    *,
    record_path: Path | None = None,
    executable: bool = True,
) -> Path:
    """Create a tiny POSIX wrapper mimicking `bwrap <flags...> -- <cmd...>`."""
    script_path = directory / "fake-bwrap"
    recorder = ""
    if record_path is not None:
        recorder = (
            f"record_path = {str(record_path)!r}\n"
            "import json\n"
            "with open(record_path, 'w', encoding='utf-8') as fh:\n"
            "    json.dump({'bwrap_args': bwrap_flags, 'cmd': cmd, 'env': env}, fh)\n"
        )
    script_body = (
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if '--' not in args:\n"
        "    sys.stderr.write(f'missing -- separator in fake-bwrap args: {args!r}\\n')\n"
        "    sys.exit(2)\n"
        "sep = args.index('--')\n"
        "bwrap_flags = args[:sep]\n"
        "cmd = args[sep + 1:]\n"
        "if not cmd:\n"
        "    sys.stderr.write('empty command after --\\n')\n"
        "    sys.exit(2)\n"
        "env = dict(os.environ)\n"
        "idx = 0\n"
        "chdir_target = None\n"
        "while idx < len(bwrap_flags):\n"
        "    flag = bwrap_flags[idx]\n"
        "    if flag == '--clearenv':\n"
        "        env = {}\n"
        "        idx += 1\n"
        "    elif flag == '--setenv':\n"
        "        env[bwrap_flags[idx + 1]] = bwrap_flags[idx + 2]\n"
        "        idx += 3\n"
        "    elif flag == '--chdir':\n"
        "        chdir_target = bwrap_flags[idx + 1]\n"
        "        idx += 2\n"
        "    elif flag in ('--ro-bind', '--ro-bind-try', '--bind', '--bind-try'):\n"
        "        idx += 3\n"
        "    elif flag in ('--proc', '--dev', '--tmpfs'):\n"
        "        idx += 2\n"
        "    else:\n"
        "        idx += 1\n"
        f"{recorder}"
        "if chdir_target:\n"
        "    os.chdir(chdir_target)\n"
        "os.execve(cmd[0], cmd, env)\n"
    )
    script_path.write_text(script_body, encoding="utf-8")
    os.chmod(script_path, 0o700 if executable else 0o644)
    return script_path


def _extract_flag_pairs(args: tuple[str, ...], flag: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    idx = 0
    while idx < len(args):
        if args[idx] == "--":
            break
        if args[idx] == flag and idx + 2 < len(args):
            pairs.append((args[idx + 1], args[idx + 2]))
            idx += 3
        else:
            idx += 1
    return pairs


def _extract_setenv_map(args: tuple[str, ...]) -> dict[str, str]:
    return dict(_extract_flag_pairs(args, "--setenv"))


class TestCompileBwrapArgsAndLandlockPolicy:
    def test_compile_bwrap_args_is_deterministic_with_strict_isolation_and_binds(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        ro_a = tmp_path / "ro_a"
        ro_b = tmp_path / "ro_b"
        rt_lib = tmp_path / "runtime_lib"
        tmp_dir = tmp_path / "app_tmp"
        cache_dir = tmp_path / "app_cache"
        rw_data = tmp_path / "rw_data"
        for d in (app_dir, ro_a, ro_b, rt_lib, tmp_dir, cache_dir, rw_data):
            d.mkdir()

        host_env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/home/victim",
            "AWS_SECRET_ACCESS_KEY": "super-secret-aws",
            "OPENAI_API_KEY": "sk-secret-openai",
            "GITHUB_TOKEN": "ghp_secret_token",
            "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
            "LANG": "en_US.UTF-8",
            "SAFE_FLAG": "enabled",
        }

        policy_1 = SandboxPolicy(
            app_id="dev.luvatrix.linux_test",
            app_dir=app_dir,
            temp_dir=tmp_dir,
            cache_dir=cache_dir,
            read_only_paths=(ro_b, ro_a),
            read_write_paths=(rw_data,),
            runtime_read_paths=(rt_lib,),
            allow_env=("SAFE_FLAG",),
        )
        policy_2 = SandboxPolicy(
            app_id="dev.luvatrix.linux_test",
            app_dir=app_dir,
            temp_dir=tmp_dir,
            cache_dir=cache_dir,
            read_only_paths=(ro_a, ro_b),
            read_write_paths=(rw_data,),
            runtime_read_paths=(rt_lib,),
            allow_env=("SAFE_FLAG",),
        )

        argv = [sys.executable, "-c", "print('ok')"]
        args_1 = compile_bwrap_args(policy_1, argv, bwrap_path="/usr/bin/bwrap", host_env=host_env)
        args_2 = compile_bwrap_args(policy_2, argv, bwrap_path="/usr/bin/bwrap", host_env=host_env)

        assert args_1 == args_2
        assert args_1[0] == "/usr/bin/bwrap"
        sep = args_1.index("--")
        flags = args_1[:sep]
        assert args_1[sep + 1 :] == tuple(argv)

        # Mandatory strict isolation flags
        for required_flag in (
            "--die-with-parent",
            "--new-session",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
            "--unshare-net",
            "--clearenv",
        ):
            assert required_flag in flags

        # Read-only binds vs read-write binds
        ro_binds = _extract_flag_pairs(args_1, "--ro-bind")
        rw_binds = _extract_flag_pairs(args_1, "--bind")
        for ro_path in (app_dir, ro_a, ro_b, rt_lib):
            resolved = str(ro_path.resolve())
            assert (resolved, resolved) in ro_binds
            assert (resolved, resolved) not in rw_binds
        for rw_path in (tmp_dir, cache_dir, rw_data):
            resolved = str(rw_path.resolve())
            assert (resolved, resolved) in rw_binds
            assert (resolved, resolved) not in ro_binds

        # Host $HOME and secrets must NEVER be mounted or exported
        assert "/home/victim" not in flags
        setenv_map = _extract_setenv_map(args_1)
        assert setenv_map["LUVATRIX_APP_ID"] == "dev.luvatrix.linux_test"
        assert setenv_map["TMPDIR"] == str(tmp_dir.resolve())
        assert setenv_map["SAFE_FLAG"] == "enabled"
        for forbidden in ("HOME", "AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN", "SSH_AUTH_SOCK"):
            assert forbidden not in setenv_map
        joined = "\n".join(flags)
        assert "super-secret-aws" not in joined
        assert "sk-secret-openai" not in joined
        assert "ghp_secret_token" not in joined

    def test_network_unshared_by_default_and_allowed_only_for_allow_network_true(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()

        tier2_policy = SandboxPolicy.from_capabilities(
            app_id="dev.luvatrix.tier2_net",
            app_dir=app_dir,
            granted_capabilities=["window.write", "network.hosts:api.example.com"],
        )
        tier2_args = compile_bwrap_args(tier2_policy, ["/usr/bin/true"])
        assert "--unshare-net" in tier2_args[: tier2_args.index("--")]

        tier3_policy = SandboxPolicy.from_capabilities(
            app_id="dev.luvatrix.tier3_net",
            app_dir=app_dir,
            granted_capabilities=["window.write", "network.any"],
        )
        tier3_args = compile_bwrap_args(tier3_policy, ["/usr/bin/true"])
        assert "--unshare-net" not in tier3_args[: tier3_args.index("--")]

    def test_landlock_policy_conversion_and_compilation(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        tmp_dir = tmp_path / "tmp"
        app_dir.mkdir()
        tmp_dir.mkdir()

        policy = SandboxPolicy(
            app_id="dev.luvatrix.landlock_demo",
            app_dir=app_dir,
            temp_dir=tmp_dir,
            allow_network=False,
        )
        ll = LandlockPolicy.from_sandbox_policy(policy)
        assert ll.app_id == "dev.luvatrix.landlock_demo"
        assert app_dir.resolve() in ll.read_paths
        assert tmp_dir.resolve() in ll.write_paths
        assert ll.allow_network is False
        serialized = ll.to_dict()
        assert serialized["app_id"] == "dev.luvatrix.landlock_demo"
        assert str(app_dir.resolve()) in serialized["read_paths"]
        assert str(tmp_dir.resolve()) in serialized["write_paths"]

        args_from_ll = compile_bwrap_args(ll, ["/usr/bin/true"], bwrap_path="/usr/bin/bwrap")
        assert "--unshare-net" in args_from_ll
        assert (str(app_dir.resolve()), str(app_dir.resolve())) in _extract_flag_pairs(args_from_ll, "--ro-bind")
        assert (str(tmp_dir.resolve()), str(tmp_dir.resolve())) in _extract_flag_pairs(args_from_ll, "--bind")

    def test_compile_bwrap_args_rejects_empty_argv_and_invalid_paths(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        policy = SandboxPolicy(app_id="dev.luvatrix.invalid", app_dir=app_dir)

        with pytest.raises(ValueError):
            compile_bwrap_args(policy, [])

        with pytest.raises(SandboxPolicyError):
            compile_bwrap_args(policy, ["/usr/bin/true"], bwrap_path="/usr/bin/bwrap\x00evil")

        with pytest.raises(SandboxPolicyError):
            compile_bwrap_args(policy, ["/usr/bin/true", "bad\x00arg"])

        bad_policy = SandboxPolicy(
            app_id="dev.luvatrix.badpath",
            app_dir=app_dir,
            read_only_paths=(app_dir / "bad\nnewline",),
        )
        with pytest.raises(SandboxPolicyError):
            compile_bwrap_args(bad_policy, ["/usr/bin/true"])


class TestLinuxSandboxBackendAndRegistration:
    def test_backend_protocol_and_fail_closed_when_bwrap_missing_or_non_linux(self, tmp_path: Path) -> None:
        backend = LinuxSandboxBackend()
        assert isinstance(backend, SandboxBackend)
        assert backend.name == LINUX_SANDBOX_BACKEND_NAME == "linux-bwrap"
        assert backend.platforms == ("linux",)
        assert DEFAULT_BWRAP_PATH == Path("/usr/bin/bwrap")

        app_dir = tmp_path / "app"
        app_dir.mkdir()
        policy = SandboxPolicy(app_id="dev.luvatrix.closed", app_dir=app_dir, fail_closed=True)

        # Missing bwrap binary -> fail closed across prepare_launch, prepare_command, spawn, launcher
        missing_backend = LinuxSandboxBackend(
            bwrap_path=tmp_path / "no-such-bwrap",
            platform_provider=lambda: "linux",
        )
        assert missing_backend.is_available() is False
        with pytest.raises(SandboxUnavailableError):
            missing_backend.prepare_launch([sys.executable, "-c", "pass"], policy=policy, env={}, cwd=app_dir)
        with pytest.raises(SandboxUnavailableError):
            missing_backend.prepare_command(policy, [sys.executable, "-c", "pass"])
        marker = app_dir / "must_not_run.txt"
        cmd = [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"]
        with pytest.raises(SandboxUnavailableError):
            missing_backend.spawn(cmd, policy=policy)
        assert not marker.exists()

        # Through ProcessSandboxLauncher, never silently falls back to unsandboxed
        registry = SandboxBackendRegistry()
        registry.register(missing_backend, priority=LINUX_SANDBOX_PRIORITY)
        launcher = ProcessSandboxLauncher(registry=registry, platform="linux")
        with pytest.raises(SandboxUnavailableError):
            launcher.launch(cmd, policy=policy)
        assert not marker.exists()

        # Non-executable bwrap -> fail closed
        non_exec_dir = tmp_path / "nonexec"
        non_exec_dir.mkdir()
        non_exec = _create_fake_bwrap(non_exec_dir, executable=False)
        non_exec_backend = LinuxSandboxBackend(bwrap_path=non_exec, platform_provider=lambda: "linux")
        assert non_exec_backend.is_available() is False
        with pytest.raises(SandboxUnavailableError):
            non_exec_backend.prepare_command(policy, [sys.executable, "-c", "pass"])

        # Non-linux platform -> fail closed even if bwrap exists
        fake_bwrap = _create_fake_bwrap(tmp_path, executable=True)
        darwin_backend = LinuxSandboxBackend(bwrap_path=fake_bwrap, platform_provider=lambda: "macos")
        assert darwin_backend.is_available() is False
        with pytest.raises(SandboxUnavailableError):
            darwin_backend.prepare_command(policy, [sys.executable, "-c", "pass"])

        # require_landlock=True without Landlock ABI -> fail closed
        no_ll_backend = LinuxSandboxBackend(
            bwrap_path=fake_bwrap,
            platform_provider=lambda: "linux",
            require_landlock=True,
            landlock_abi_provider=lambda: None,
        )
        assert no_ll_backend.is_available() is False
        with pytest.raises(SandboxUnavailableError):
            no_ll_backend.prepare_command(policy, [sys.executable, "-c", "pass"])

    @pytest.mark.skipif(os.name != "posix", reason="POSIX fake bwrap & pgid supervision checks")
    def test_spawn_and_launcher_integrate_with_pgid_supervisor_and_scrub_env(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        tmp_dir = tmp_path / "app_tmp"
        app_dir.mkdir()
        tmp_dir.mkdir()
        record_path = tmp_path / "bwrap_record.json"

        fake_bwrap = _create_fake_bwrap(tmp_path, record_path=record_path, executable=True)
        supervisor = ProcessGroupSupervisor()
        backend = LinuxSandboxBackend(
            bwrap_path=fake_bwrap,
            platform_provider=lambda: "linux",
            supervisor=supervisor,
        )
        assert backend.is_available() is True

        policy = SandboxPolicy(
            app_id="dev.luvatrix.spawn_e2e",
            app_dir=app_dir,
            temp_dir=tmp_dir,
            fail_closed=True,
        )
        host_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": "/home/secret-user",
            "AWS_SECRET_ACCESS_KEY": "must-not-leak",
            "OPENAI_API_KEY": "must-not-leak",
        }
        code = (
            "import json, os; "
            "print(json.dumps({"
            "'app_id': os.environ.get('LUVATRIX_APP_ID'), "
            "'has_home': 'HOME' in os.environ, "
            "'has_aws': 'AWS_SECRET_ACCESS_KEY' in os.environ, "
            "'tmpdir': os.environ.get('TMPDIR'), "
            "'pgid': os.getpgrp()"
            "}))"
        )

        with backend.spawn([sys.executable, "-c", code], policy=policy, host_env=host_env) as supervised:
            assert supervised.sandboxed is True
            assert supervised.backend_name == LINUX_SANDBOX_BACKEND_NAME
            assert supervised.pgid is not None and supervised.pgid != os.getpgrp()
            assert supervised.proc.stdout is not None
            output = supervised.proc.stdout.read().strip()
            assert supervised.wait(timeout=5.0) == 0

        assert supervisor.active_processes == ()
        child_data = json.loads(output)
        assert child_data["app_id"] == "dev.luvatrix.spawn_e2e"
        assert child_data["has_home"] is False
        assert child_data["has_aws"] is False
        assert child_data["tmpdir"] == str(tmp_dir.resolve())
        assert child_data["pgid"] != os.getpgrp()

        recorded = json.loads(record_path.read_text(encoding="utf-8"))
        assert "--die-with-parent" in recorded["bwrap_args"]
        assert "--unshare-net" in recorded["bwrap_args"]
        assert "--clearenv" in recorded["bwrap_args"]
        assert "HOME" not in recorded["env"]
        assert "AWS_SECRET_ACCESS_KEY" not in recorded["env"]

        # Verify ProcessGroupSupervisor tears down spawned grandchild cleanly
        grandchild_pid_file = tmp_dir / "grandchild.pid"
        grandchild_code = (
            "import subprocess, sys, time; "
            "from pathlib import Path; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"Path({str(grandchild_pid_file)!r}).write_text(str(p.pid), encoding='utf-8'); "
            "print('ready', flush=True); "
            "time.sleep(60)"
        )
        registry = SandboxBackendRegistry()
        register_linux_sandbox(registry=registry, backend=backend)
        launcher = ProcessSandboxLauncher(registry=registry, supervisor=supervisor, platform="linux")
        supervised_gc = launcher.launch([sys.executable, "-c", grandchild_code], policy=policy, host_env=host_env)
        try:
            assert supervised_gc.proc.stdout is not None
            assert supervised_gc.proc.stdout.readline().strip() == "ready"
            gc_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
            teardown = supervised_gc.stop(timeout_s=0.3)
            assert teardown.group_cleared is True
            deadline = time.monotonic() + 2.0
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(gc_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.02)
            assert alive is False
        finally:
            supervised_gc.stop(timeout_s=0.1)

    def test_register_linux_sandbox_custom_and_default_registry(self) -> None:
        custom_registry = SandboxBackendRegistry()
        registered = register_linux_sandbox(registry=custom_registry)
        assert isinstance(registered, LinuxSandboxBackend)
        assert custom_registry.get(LINUX_SANDBOX_BACKEND_NAME) is registered

        # Default replace=True is idempotent; replace=False raises ValueError on duplicate
        replaced = register_linux_sandbox(registry=custom_registry)
        assert custom_registry.get(LINUX_SANDBOX_BACKEND_NAME) is replaced
        with pytest.raises(ValueError):
            register_linux_sandbox(registry=custom_registry, replace=False)

        # Registering on DEFAULT_SANDBOX_REGISTRY (restoring prior state afterward)
        previous = DEFAULT_SANDBOX_REGISTRY.get(LINUX_SANDBOX_BACKEND_NAME)
        try:
            unregister_sandbox_backend(LINUX_SANDBOX_BACKEND_NAME)
            default_registered = register_linux_sandbox()
            assert DEFAULT_SANDBOX_REGISTRY.get(LINUX_SANDBOX_BACKEND_NAME) is default_registered
        finally:
            unregister_sandbox_backend(LINUX_SANDBOX_BACKEND_NAME)
            if previous is not None:
                DEFAULT_SANDBOX_REGISTRY.register(previous, priority=LINUX_SANDBOX_PRIORITY, replace=True)


class TestXDGDesktopInstaller:
    def test_default_xdg_directories_respect_xdg_data_home_and_fallback(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        xdg_dir = tmp_path / "xdg-data"

        assert default_linux_applications_dir(env={"XDG_DATA_HOME": str(xdg_dir)}, home=home) == xdg_dir / "applications"
        assert default_linux_icons_dir(env={"XDG_DATA_HOME": str(xdg_dir)}, home=home) == xdg_dir / "icons"

        # Unset or relative XDG_DATA_HOME falls back to ~/.local/share per XDG spec
        assert default_linux_applications_dir(env={}, home=home) == home / ".local" / "share" / "applications"
        assert default_linux_icons_dir(env={}, home=home) == home / ".local" / "share" / "icons"
        assert default_linux_applications_dir(env={"XDG_DATA_HOME": "relative/path"}, home=home) == (
            home / ".local" / "share" / "applications"
        )
        assert default_linux_icons_dir(env={"XDG_DATA_HOME": "relative/path"}, home=home) == (
            home / ".local" / "share" / "icons"
        )

    def test_sanitize_desktop_id_and_injection_rejection(self) -> None:
        assert sanitize_desktop_id("dev.alec.My_App-1") == "dev.alec.my_app-1"
        long_id = "com.example." + "a" * 200
        sanitized_long = sanitize_desktop_id(long_id)
        assert len(sanitized_long) <= 128
        assert sanitized_long == sanitize_desktop_id(long_id)

        for bad_id in (
            "",
            "   ",
            "../etc/passwd",
            "app/nested",
            "app\\nested",
            "app..escape",
            "app\nid",
            "app\rid",
            "app\x00id",
            "app\x1bid",
            "...",
        ):
            with pytest.raises(LinuxDesktopError):
                sanitize_desktop_id(bad_id)

    def test_escape_desktop_exec_arg_quotes_reserved_and_rejects_control_chars(self) -> None:
        assert escape_desktop_exec_arg("/usr/bin/luvatrix") == "/usr/bin/luvatrix"
        assert escape_desktop_exec_arg("--installed") == "--installed"
        assert escape_desktop_exec_arg("100%safe") == "100%%safe"

        quoted = escape_desktop_exec_arg('/opt/My Apps/$HOME "test" `id` \\path')
        assert quoted.startswith('"') and quoted.endswith('"')
        assert "\\\\$HOME" in quoted or "\\$" in quoted
        assert '\\"' in quoted
        assert "\\`" in quoted

        for bad_arg in (
            "ok\nExec=/bin/evil",
            "ok\rExec=/bin/evil",
            "ok\x00arg",
            "ok\x07bell",
        ):
            with pytest.raises(LinuxDesktopError):
                escape_desktop_exec_arg(bad_arg)

    def test_build_desktop_entry_formats_safely_and_rejects_header_or_key_injection(self) -> None:
        entry = build_desktop_entry(
            app_id="dev.alec.json-inspector",
            display_name="JSON Inspector",
            runtime_executable="/usr/local/bin/luvatrix",
            categories=("Development", "Utility"),
            comment="Inspect JSON payloads",
            icon="/home/user/.local/share/icons/luvatrix-dev.alec.json-inspector.png",
            url_schemes=("lvx-json",),
        )
        lines = entry.splitlines()
        assert lines[0] == "[Desktop Entry]"
        assert "Version=1.0" in lines
        assert "Type=Application" in lines
        assert "Name=JSON Inspector" in lines
        assert "Exec=/usr/local/bin/luvatrix run-app --installed dev.alec.json-inspector" in lines
        assert "Terminal=false" in lines
        assert "StartupWMClass=luvatrix-dev.alec.json-inspector" in lines
        assert "Categories=Development;Utility;" in lines
        assert "Comment=Inspect JSON payloads" in lines
        assert "MimeType=x-scheme-handler/lvx-json;" in lines

        # Reject newline / control-char injection in every desktop entry field
        with pytest.raises(LinuxDesktopError):
            build_desktop_entry(
                app_id="dev.alec.inject",
                display_name="Good Name\nExec=/bin/pwned",
                runtime_executable="/usr/bin/luvatrix",
            )
        with pytest.raises(LinuxDesktopError):
            build_desktop_entry(
                app_id="dev.alec.inject",
                display_name="Good Name",
                runtime_executable="/usr/bin/luvatrix",
                comment="ok\r\nType=Link",
            )
        with pytest.raises(LinuxDesktopError):
            build_desktop_entry(
                app_id="dev.alec.inject",
                display_name="Good Name",
                runtime_executable="/usr/bin/luvatrix",
                categories=("Utility\nExec=/bin/pwned",),
            )
        with pytest.raises(LinuxDesktopError):
            build_desktop_entry(
                app_id="dev.alec.inject",
                display_name="Good Name",
                runtime_executable="/usr/bin/luvatrix",
                startup_wm_class="bad\nclass",
            )

    def test_install_and_remove_linux_desktop_entry_atomically_with_icon_security(self, tmp_path: Path) -> None:
        apps_dir = tmp_path / "applications"
        icons_dir = tmp_path / "icons"
        app_dir = tmp_path / "my_app"
        assets_dir = app_dir / "assets"
        assets_dir.mkdir(parents=True)
        icon_src = assets_dir / "icon.png"
        icon_src.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")

        result = install_linux_desktop_entry(
            app_id="dev.alec.DemoApp",
            display_name="Demo App",
            runtime_executable="/opt/Luvatrix Runtime/bin/luvatrix",
            applications_dir=apps_dir,
            icons_dir=icons_dir,
            app_dir=app_dir,
            icon_rel_path="assets/icon.png",
            categories=("Utility",),
        )
        assert isinstance(result, LinuxDesktopInstallResult)
        assert result.desktop_id == "luvatrix-dev.alec.demoapp"
        assert result.desktop_file_path == apps_dir.resolve() / "luvatrix-dev.alec.demoapp.desktop"
        assert result.desktop_file_path.is_file()
        assert result.icon_path is not None and result.icon_path.is_file()
        assert result.icon_path.read_bytes() == b"\x89PNG\r\n\x1a\nfake-png-bytes"

        # No leftover atomic temp files
        assert [p.name for p in apps_dir.iterdir()] == ["luvatrix-dev.alec.demoapp.desktop"]

        content = result.desktop_file_path.read_text(encoding="utf-8")
        assert 'Exec="/opt/Luvatrix Runtime/bin/luvatrix" run-app --installed dev.alec.DemoApp' in content
        assert f"Icon={result.icon_path}" in content
        assert "StartupWMClass=luvatrix-dev.alec.demoapp" in content

        # Reject icon path traversal and symlink escape outside app_dir
        outside_icon = tmp_path / "secret.png"
        outside_icon.write_bytes(b"secret")
        escape_link = assets_dir / "escape.png"
        escape_link.symlink_to(outside_icon)

        with pytest.raises(LinuxDesktopError):
            install_linux_desktop_entry(
                app_id="dev.alec.DemoApp",
                display_name="Demo App",
                runtime_executable="/usr/bin/luvatrix",
                applications_dir=apps_dir,
                icons_dir=icons_dir,
                app_dir=app_dir,
                icon_rel_path="../secret.png",
            )
        with pytest.raises(LinuxDesktopError):
            install_linux_desktop_entry(
                app_id="dev.alec.DemoApp",
                display_name="Demo App",
                runtime_executable="/usr/bin/luvatrix",
                applications_dir=apps_dir,
                icons_dir=icons_dir,
                app_dir=app_dir,
                icon_rel_path="assets/escape.png",
            )

        # Removal cleans up desktop file and owned icon, idempotent on second call
        assert remove_linux_desktop_entry("dev.alec.DemoApp", applications_dir=apps_dir, icons_dir=icons_dir) is True
        assert not result.desktop_file_path.exists()
        assert not result.icon_path.exists()
        assert remove_linux_desktop_entry("dev.alec.DemoApp", applications_dir=apps_dir, icons_dir=icons_dir) is False
        with pytest.raises(FileNotFoundError):
            remove_linux_desktop_entry(
                "dev.alec.DemoApp",
                applications_dir=apps_dir,
                icons_dir=icons_dir,
                missing_ok=False,
            )

        # Refuse to overwrite or remove a symlink desktop entry
        target_outside = tmp_path / "do_not_delete.desktop"
        target_outside.write_text("precious", encoding="utf-8")
        symlink_entry = apps_dir / "luvatrix-dev.alec.symlinked.desktop"
        symlink_entry.symlink_to(target_outside)
        with pytest.raises(LinuxDesktopError):
            install_linux_desktop_entry(
                app_id="dev.alec.symlinked",
                display_name="Symlinked",
                runtime_executable="/usr/bin/luvatrix",
                applications_dir=apps_dir,
            )
        with pytest.raises(LinuxDesktopError):
            remove_linux_desktop_entry("dev.alec.symlinked", applications_dir=apps_dir)
        assert target_outside.exists()


class TestLinuxDesktopHooks:
    def test_dbus_notification_and_tray_dispatch_via_injectable_transport(self) -> None:
        calls: list[DBusCallRequest] = []
        audit_events: list[dict[str, object]] = []

        def fake_transport(req: DBusCallRequest) -> DBusCallResponse:
            calls.append(req)
            if req.method == "Notify":
                return DBusCallResponse(ok=True, returncode=0, stdout="(uint32 42,)\n", value=42)
            return DBusCallResponse(ok=True, returncode=0, stdout="", value=None)

        hooks = LinuxDesktopHooks(
            app_id="dev.alec.notifier",
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS, CAPABILITY_DESKTOP_TRAY},
            transport=fake_transport,
            audit_logger=audit_events.append,
            platform_name="linux",
        )
        assert hooks.is_available() is True

        notif_res = hooks.send_notification("Build Done", "All checks passed", urgency="normal")
        assert notif_res.status == "OK"
        assert notif_res.ok is True
        assert notif_res.data["dbus_id"] == 42

        close_res = hooks.close_notification(42)
        assert close_res.status == "OK"

        tray_res = hooks.set_tray(
            title="Luvatrix Demo",
            tooltip="Running in background",
            icon_name="luvatrix-dev.alec.notifier",
            menu_items=[{"item_id": "open", "title": "Open"}],
            background_mode=True,
        )
        assert tray_res.status == "OK"
        assert hooks.tray_state is not None
        assert hooks.tray_state["title"] == "Luvatrix Demo"
        assert hooks.tray_state["background_mode"] is True

        assert len(calls) == 3
        assert calls[0].bus_name == DBUS_NOTIFICATIONS_BUS
        assert calls[0].interface == DBUS_NOTIFICATIONS_INTERFACE
        assert calls[0].method == "Notify"
        assert calls[1].method == "CloseNotification"
        assert calls[2].bus_name == DBUS_SNI_WATCHER_BUS
        assert calls[2].interface == DBUS_SNI_WATCHER_INTERFACE
        assert calls[2].method == "RegisterStatusNotifierItem"

        hooks.emit_event("tray.click", {"item_id": "open"})
        events = hooks.drain_events()
        assert len(events) == 1
        assert events[0].event_type == "tray.click"
        assert hooks.drain_events() == []

        remove_res = hooks.remove_tray()
        assert remove_res.status == "OK"
        assert hooks.tray_state is None
        assert len(audit_events) >= 3

    def test_hooks_fail_closed_when_capability_denied_and_degrade_to_unavailable_without_dbus(self) -> None:
        calls: list[DBusCallRequest] = []
        denied_hooks = LinuxDesktopHooks(
            app_id="dev.alec.denied",
            capability_checker=set(),
            transport=lambda req: (calls.append(req), DBusCallResponse(ok=True))[1],
            platform_name="linux",
        )
        assert denied_hooks.send_notification("Hello").status == "DENIED"
        assert denied_hooks.set_tray(title="Hidden").status == "DENIED"
        assert calls == []

        # Missing DBUS_SESSION_BUS_ADDRESS and missing gdbus/dbus-send -> clean UNAVAILABLE
        unavail_hooks = LinuxDesktopHooks(
            app_id="dev.alec.headless",
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS, CAPABILITY_DESKTOP_TRAY},
            env={},
            which=lambda _bin: None,
            platform_name="linux",
        )
        assert unavail_hooks.is_available() is False
        n_res = unavail_hooks.send_notification("Hello", "World")
        t_res = unavail_hooks.set_tray(title="Tray")
        assert n_res.status == "UNAVAILABLE"
        assert t_res.status == "UNAVAILABLE"
        assert n_res.reason is not None
        assert t_res.reason is not None

        # Non-linux without custom transport -> clean UNAVAILABLE
        non_linux = LinuxDesktopHooks(
            app_id="dev.alec.darwin",
            capability_checker={CAPABILITY_DESKTOP_NOTIFICATIONS, CAPABILITY_DESKTOP_TRAY},
            env={"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"},
            which=lambda _bin: "/usr/bin/gdbus",
            platform_name="darwin",
        )
        assert non_linux.is_available() is False
        assert non_linux.send_notification("Hello").status == "UNAVAILABLE"


class TestLinuxLibsecretBackend:
    def test_libsecret_crud_per_app_isolation_and_stdin_only_secret_passing(self) -> None:
        invocations: list[tuple[list[str], str | None]] = []
        store: dict[tuple[str, str], str] = {}

        def fake_transport(
            argv: list[str],
            *,
            input: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            invocations.append((list(argv), input))
            assert argv[0].endswith("secret-tool")
            op = argv[1]
            if op == "store":
                # Parse service / account pairs from argv; secret MUST come via stdin only!
                svc_idx = argv.index("service")
                acct_idx = argv.index("account")
                svc = argv[svc_idx + 1]
                acct = argv[acct_idx + 1]
                assert input is not None
                store[(svc, acct)] = input
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if op == "lookup":
                svc = argv[argv.index("service") + 1]
                acct = argv[argv.index("account") + 1]
                val = store.get((svc, acct))
                if val is None:
                    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout=f"{val}\n", stderr="")
            if op == "clear":
                svc = argv[argv.index("service") + 1]
                acct = argv[argv.index("account") + 1]
                store.pop((svc, acct), None)
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if op == "search":
                svc = argv[argv.index("service") + 1]
                blocks: list[str] = []
                for idx, ((s, a), v) in enumerate(sorted(store.items()), start=1):
                    if s == svc:
                        blocks.append(
                            f"[/org/freedesktop/secrets/collection/login/{idx}]\n"
                            f"label = luvatrix:{s}:{a}\n"
                            f"secret = {v}\n"
                            f"schema = org.freedesktop.Secret.Generic\n"
                            f"attribute.service = {s}\n"
                            f"attribute.account = {a}\n"
                        )
                if not blocks:
                    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout="\n".join(blocks), stderr="")
            return subprocess.CompletedProcess(argv, 2, stdout="", stderr="unknown op")

        backend = LinuxLibsecretBackend(transport=fake_transport, platform_name="linux")

        svc_alpha = linux_secret_service_name("com.example.Alpha")
        svc_alpha_lower = linux_secret_service_name("com.example.alpha")
        svc_beta = linux_secret_service_name("com.example.Beta")
        assert svc_alpha.startswith("com.luvatrix.app.")
        assert svc_alpha != svc_alpha_lower
        assert svc_alpha != svc_beta

        secret_value = "libsecret-super-secret-token-xyz-999!"
        backend.set_secret(svc_alpha, "oauth/token", secret_value)
        backend.set_secret(svc_alpha, "api_key", "other-secret")
        backend.set_secret(svc_beta, "oauth/token", "beta-secret")

        # Strict isolation between apps
        assert backend.get_secret(svc_alpha, "oauth/token") == secret_value
        assert backend.get_secret(svc_alpha_lower, "oauth/token") is None
        assert backend.get_secret(svc_beta, "oauth/token") == "beta-secret"

        # list_keys returns ONLY key names, never secret values
        keys_alpha = backend.list_keys(svc_alpha)
        assert keys_alpha == ["api_key", "oauth/token"]
        assert all(secret_value not in k and "other-secret" not in k for k in keys_alpha)
        assert backend.list_keys(svc_alpha, prefix="oauth/") == ["oauth/token"]
        assert backend.list_keys(svc_beta) == ["oauth/token"]

        assert backend.delete_secret(svc_alpha, "oauth/token") is True
        assert backend.delete_secret(svc_alpha, "oauth/token") is False
        assert backend.get_secret(svc_alpha, "oauth/token") is None

        # Secret MUST NEVER appear in ANY subprocess argv across all invocations
        assert len(invocations) > 0
        for argv, _stdin_data in invocations:
            assert all(secret_value not in arg for arg in argv)
        # First invocation (`store`) MUST pass secret via stdin pipe
        store_argv, store_stdin = invocations[0]
        assert store_argv[1] == "store"
        assert store_stdin == secret_value

        # Service namespace outside com.luvatrix.app. MUST be rejected
        with pytest.raises(ValueError):
            backend.set_secret("org.other.app", "key", "val")
        with pytest.raises(ValueError):
            backend.get_secret("com.luvatrix.app.", "key")

    def test_libsecret_fail_closed_unavailable_and_scrubs_errors(self) -> None:
        # Missing secret-tool binary -> LibsecretUnavailableError
        missing_tool = LinuxLibsecretBackend(
            env={"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"},
            which=lambda _bin: None,
            platform_name="linux",
        )
        svc = linux_secret_service_name("dev.alec.unavail")
        with pytest.raises(LibsecretUnavailableError):
            missing_tool.get_secret(svc, "token")

        # Missing DBus session bus -> LibsecretUnavailableError
        no_bus = LinuxLibsecretBackend(
            env={},
            which=lambda _bin: "/usr/bin/secret-tool",
            platform_name="linux",
        )
        with pytest.raises(LibsecretUnavailableError):
            no_bus.set_secret(svc, "token", "secret")

        # Non-linux without custom transport -> LibsecretUnavailableError
        non_linux = LinuxLibsecretBackend(
            env={"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"},
            which=lambda _bin: "/usr/bin/secret-tool",
            platform_name="darwin",
        )
        with pytest.raises(LibsecretUnavailableError):
            non_linux.get_secret(svc, "token")

        # Backend failure MUST never echo secret value, stdout, or stderr
        secret_value = "do-not-leak-in-error-message-888"

        def failing_transport(
            argv: list[str],
            *,
            input: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                argv,
                5,
                stdout=f"raw stdout {secret_value}",
                stderr=f"raw stderr {secret_value}",
            )

        err_backend = LinuxLibsecretBackend(transport=failing_transport, platform_name="linux")
        with pytest.raises(LibsecretError) as exc_info:
            err_backend.set_secret(svc, "k", secret_value)
        assert secret_value not in str(exc_info.value)
        assert "raw stdout" not in str(exc_info.value)
        assert "raw stderr" not in str(exc_info.value)

    def test_libsecret_plugs_into_app_secrets_service(self) -> None:
        from luvatrix_core.platform.macos.keychain import AppSecretsService, SECRETS_CAPABILITY

        store: dict[tuple[str, str], str] = {}

        def fake_transport(
            argv: list[str],
            *,
            input: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            op = argv[1]
            if op == "store":
                store[(argv[argv.index("service") + 1], argv[argv.index("account") + 1])] = input or ""
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if op == "lookup":
                val = store.get((argv[argv.index("service") + 1], argv[argv.index("account") + 1]))
                if val is None:
                    return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
                return subprocess.CompletedProcess(argv, 0, stdout=f"{val}\n", stderr="")
            if op == "clear":
                store.pop((argv[argv.index("service") + 1], argv[argv.index("account") + 1]), None)
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if op == "search":
                svc = argv[argv.index("service") + 1]
                blocks = [
                    f"[/item/{i}]\nattribute.service = {s}\nattribute.account = {a}\n"
                    for i, (s, a) in enumerate(sorted(store))
                    if s == svc
                ]
                return subprocess.CompletedProcess(argv, 0 if blocks else 1, stdout="\n".join(blocks), stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

        service = AppSecretsService(
            backend=LinuxLibsecretBackend(transport=fake_transport, platform_name="linux"),
            capability_gate=lambda _app, cap: cap == SECRETS_CAPABILITY,
        )
        service.set("dev.alec.app_a", "tok", "secret-a")
        assert service.get("dev.alec.app_a", "tok") == "secret-a"
        assert service.get("dev.alec.app_b", "tok") is None
        assert service.list_keys("dev.alec.app_a") == ["tok"]
        assert service.delete("dev.alec.app_a", "tok") is True


class TestLazyAndTorchFreeImportIsolation:
    def test_modules_load_zero_torch_dbus_gtk_or_macos_dependencies(self) -> None:
        probe = textwrap.dedent(
            """
            import json
            import sys
            import luvatrix_core.core.sandbox_linux
            import luvatrix_core.install.linux_desktop
            print(json.dumps(sorted(sys.modules)))
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=REPOSITORY_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        loaded_modules = json.loads(proc.stdout)
        forbidden = (
            "torch",
            "numpy",
            "PIL",
            "dbus",
            "gi",
            "Gtk",
            "keyring",
            "secretstorage",
            "AppKit",
            "Foundation",
            "Quartz",
            "Metal",
            "objc",
            "luvatrix_core.platform.macos",
        )
        found = [
            prefix
            for prefix in forbidden
            if any(m == prefix or m.startswith(f"{prefix}.") for m in loaded_modules)
        ]
        assert found == [], f"unexpected eager imports: {found}"
