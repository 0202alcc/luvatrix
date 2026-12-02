from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any, Mapping, Sequence

from luvatrix_core.core.sandbox import (
    DEFAULT_SANDBOX_REGISTRY,
    PreparedSandboxLaunch,
    ProcessGroupSupervisor,
    ProcessSandboxLauncher,
    SandboxBackend,
    SandboxBackendRegistry,
    SandboxLauncher,
    SandboxPolicy,
    SandboxPolicyError,
    SandboxUnavailableError,
    SupervisedProcess,
    TeardownResult,
    build_sanitized_env,
    current_platform,
    is_blocked_secret_env_var,
)


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # On Linux, a zombie process still answers kill(pid, 0); check /proc state if present.
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            text = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = text.rfind(")")
            if rparen != -1:
                fields = text[rparen + 2 :].split()
                if fields and fields[0] == "Z":
                    return False
        except OSError:
            return False
    return True


def _wait_pid_dead(pid: int, timeout_s: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _pid_is_alive(pid):
            return True
        time.sleep(0.02)
    return not _pid_is_alive(pid)


class _StubSandboxBackend:
    """In-memory SandboxBackend stub for testing registry, hooks, and launcher flow."""

    def __init__(
        self,
        name: str,
        *,
        platforms: tuple[str, ...] | None = None,
        available: bool = True,
        sandboxed: bool = True,
        post_spawn_exc: Exception | None = None,
    ) -> None:
        self._name = name
        self._platforms = platforms if platforms is not None else (current_platform(),)
        self._available = available
        self._sandboxed = sandboxed
        self._post_spawn_exc = post_spawn_exc
        self.events: list[str] = []
        self.spawned_pids: list[int] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def platforms(self) -> tuple[str, ...]:
        return self._platforms

    def is_available(self) -> bool:
        return self._available

    def prepare_launch(
        self,
        command: Sequence[str],
        *,
        policy: SandboxPolicy,
        env: Mapping[str, str],
        cwd: Path,
    ) -> PreparedSandboxLaunch:
        _ = policy
        self.events.append("prepare")

        def _post_spawn(proc: subprocess.Popen[Any]) -> None:
            self.events.append("post_spawn")
            self.spawned_pids.append(proc.pid)
            if self._post_spawn_exc is not None:
                raise self._post_spawn_exc

        def _on_terminate() -> None:
            self.events.append("on_terminate")

        def _cleanup() -> None:
            self.events.append("cleanup")

        return PreparedSandboxLaunch(
            backend_name=self._name,
            command=tuple(command),
            env=dict(env),
            cwd=cwd,
            sandboxed=self._sandboxed,
            post_spawn=_post_spawn,
            on_terminate=_on_terminate,
            cleanup=_cleanup,
            metadata={"stub": True},
        )


class SandboxPolicyTests(unittest.TestCase):
    def test_defaults_and_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            tmp_dir = Path(td) / "tmp"
            cache_dir = Path(td) / "cache"
            app_dir.mkdir()
            policy = SandboxPolicy(
                app_id="dev.luvatrix.test",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                cache_dir=cache_dir,
            )
            self.assertEqual(policy.profile, "strict")
            self.assertTrue(policy.fail_closed)
            self.assertFalse(policy.allow_network)
            self.assertFalse(policy.allow_subprocess_exec)
            self.assertEqual(policy.ipc_version, "3")
            self.assertEqual(policy.effective_read_only_paths(), (app_dir.resolve(),))
            self.assertEqual(
                policy.effective_read_write_paths(),
                (tmp_dir.resolve(), cache_dir.resolve()),
            )
            # Hashable so OS backends can cache compiled profiles by policy.
            self.assertIsInstance(hash(policy), int)

    def test_rejects_invalid_policy_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            with self.assertRaises(SandboxPolicyError):
                SandboxPolicy(app_id="   ", app_dir=app_dir)
            with self.assertRaises(SandboxPolicyError):
                SandboxPolicy(app_id="ok.app", app_dir=app_dir, profile="permissive")  # type: ignore[arg-type]
            with self.assertRaises(SandboxPolicyError):
                SandboxPolicy(app_id="ok.app", app_dir=app_dir, terminate_timeout_s=-0.5)
            with self.assertRaises(SandboxPolicyError):
                SandboxPolicy(app_id="ok.app", app_dir=app_dir, allow_env=("AWS_SECRET_ACCESS_KEY",))

    def test_from_capabilities_only_opens_direct_network_for_tier3_network_any(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            tier2 = SandboxPolicy.from_capabilities(
                app_id="dev.luvatrix.net_scoped",
                app_dir=app_dir,
                granted_capabilities=["window.write", "network.hosts:api.example.com", "storage.app"],
            )
            self.assertFalse(tier2.allow_network)
            self.assertEqual(tier2.allowed_network_hosts, ("api.example.com",))

            tier3 = SandboxPolicy.from_capabilities(
                app_id="dev.luvatrix.net_any",
                app_dir=app_dir,
                granted_capabilities=["window.write", "network.any"],
            )
            self.assertTrue(tier3.allow_network)


class SanitizedEnvTests(unittest.TestCase):
    def test_build_sanitized_env_strips_all_ambient_secrets_and_arbitrary_vars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            tmp_dir = Path(td) / "app_tmp"
            app_dir.mkdir()
            policy = SandboxPolicy(
                app_id="dev.luvatrix.scrub",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                allow_env=("NO_COLOR", "RUST_LOG"),
            )
            host_env = {
                "PATH": f".::/usr/bin:/bin",
                "LANG": "en_US.UTF-8",
                "LC_ALL": "en_US.UTF-8",
                "TZ": "UTC",
                "HOME": "/home/hostuser",
                "TMPDIR": "/host/global/tmp",
                "PYTHONPATH": "/host/injected/site",
                "NO_COLOR": "1",
                "RUST_LOG": "info",
                "AWS_ACCESS_KEY_ID": "dummy-aws-id",
                "AWS_SECRET_ACCESS_KEY": "dummy-aws-value",
                "AWS_SESSION_TOKEN": "dummy-aws-session",
                "OPENAI_API_KEY": "dummy-openai-value",
                "ANTHROPIC_API_KEY": "dummy-anthropic-value",
                "SSH_AUTH_SOCK": "/tmp/agent.sock",
                "SSH_AGENT_PID": "9999",
                "GITHUB_TOKEN": "dummy-gh-value",
                "GH_TOKEN": "dummy-gh-cli-value",
                "LD_PRELOAD": "/evil/preload.so",
                "DYLD_INSERT_LIBRARIES": "/evil/inject.dylib",
                "ARBITRARY_USER_VAR": "should-not-leak",
                "DATABASE_URL": "postgres://user:pass@localhost/db",
            }
            sanitized = build_sanitized_env(policy, host_env=host_env)

            # Safe allowed keys present.
            self.assertEqual(sanitized["PATH"], "/usr/bin:/bin")
            self.assertEqual(sanitized["LANG"], "en_US.UTF-8")
            self.assertEqual(sanitized["LC_ALL"], "en_US.UTF-8")
            self.assertEqual(sanitized["TZ"], "UTC")
            self.assertEqual(sanitized["TMPDIR"], str(tmp_dir.resolve()))
            self.assertEqual(sanitized["LUVATRIX_APP_ID"], "dev.luvatrix.scrub")
            self.assertEqual(sanitized["LUVATRIX_IPC_VERSION"], "3")
            self.assertEqual(sanitized["LUVATRIX_SANDBOX_PROFILE"], "strict")
            self.assertEqual(sanitized["LUVATRIX_APP_DIR"], str(app_dir.resolve()))
            self.assertEqual(sanitized["NO_COLOR"], "1")
            self.assertEqual(sanitized["RUST_LOG"], "info")

            # All secrets and arbitrary host vars stripped.
            for forbidden in (
                "HOME",
                "PYTHONPATH",
                "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY",
                "AWS_SESSION_TOKEN",
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "SSH_AUTH_SOCK",
                "SSH_AGENT_PID",
                "GITHUB_TOKEN",
                "GH_TOKEN",
                "LD_PRELOAD",
                "DYLD_INSERT_LIBRARIES",
                "ARBITRARY_USER_VAR",
                "DATABASE_URL",
            ):
                self.assertNotIn(forbidden, sanitized, f"{forbidden} must not leak into child env")

    def test_blocked_secret_env_var_rejected_in_allow_env(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            blocked_names = (
                "AWS_ACCESS_KEY_ID",
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "SSH_AUTH_SOCK",
                "GITHUB_TOKEN",
                "CUSTOM_SECRET_VALUE",
                "DB_PASSWORD",
                "LD_PRELOAD",
                "DYLD_INSERT_LIBRARIES",
                "LUVATRIX_APP_ID",
            )
            for name in blocked_names:
                self.assertTrue(is_blocked_secret_env_var(name), f"{name} should be blocked")
                with self.assertRaises(SandboxPolicyError):
                    SandboxPolicy(app_id="dev.luvatrix.test", app_dir=app_dir, allow_env=(name,))

    def test_build_sanitized_env_defaults_and_authoritative_luvatrix_vars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            py_dir = Path(td) / "pylib"
            app_dir.mkdir()
            py_dir.mkdir()
            policy = SandboxPolicy(app_id="dev.luvatrix.defaults", app_dir=app_dir)
            sanitized = build_sanitized_env(
                policy,
                host_env={"PATH": ".:relative/bin", "PYTHONPATH": "/host/evil"},
                extra_env={"LUVATRIX_APP_ID": "spoofed", "CUSTOM_HOST_FLAG": "yes"},
                python_paths=[py_dir],
            )
            self.assertEqual(sanitized["PATH"], "/usr/bin:/bin:/usr/sbin:/sbin")
            self.assertEqual(sanitized["LANG"], "C.UTF-8")
            self.assertEqual(sanitized["PYTHONPATH"], str(py_dir.resolve()))
            self.assertEqual(sanitized["LUVATRIX_APP_ID"], "dev.luvatrix.defaults")
            self.assertEqual(sanitized["CUSTOM_HOST_FLAG"], "yes")
            self.assertNotIn("TMPDIR", sanitized)

    def test_spawned_child_process_never_receives_host_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            tmp_dir = Path(td) / "tmp"
            app_dir.mkdir()
            policy = SandboxPolicy(
                app_id="dev.luvatrix.env_child",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                fail_closed=False,
                allow_env=("SAFE_APP_FLAG",),
            )
            host_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "LANG": "C.UTF-8",
                "SAFE_APP_FLAG": "enabled",
                "AWS_SECRET_ACCESS_KEY": "dummy-aws-child-check",
                "OPENAI_API_KEY": "dummy-openai-child-check",
                "ANTHROPIC_API_KEY": "dummy-anthropic-child-check",
                "SSH_AUTH_SOCK": "/tmp/fake-ssh.sock",
                "GITHUB_TOKEN": "dummy-github-child-check",
                "ARBITRARY_HOST_VAR": "should-never-appear",
            }
            launcher = ProcessSandboxLauncher(registry=SandboxBackendRegistry())
            code = "import json, os; print(json.dumps(dict(os.environ)))"
            with launcher.launch(
                [sys.executable, "-c", code],
                policy=policy,
                host_env=host_env,
            ) as supervised:
                assert supervised.proc.stdout is not None
                output = supervised.proc.stdout.read()
                supervised.wait(timeout=5.0)
            child_env = json.loads(output)

            self.assertEqual(child_env.get("LUVATRIX_APP_ID"), "dev.luvatrix.env_child")
            self.assertEqual(child_env.get("LUVATRIX_IPC_VERSION"), "3")
            self.assertEqual(child_env.get("TMPDIR"), str(tmp_dir.resolve()))
            self.assertEqual(child_env.get("SAFE_APP_FLAG"), "enabled")
            for forbidden in (
                "AWS_SECRET_ACCESS_KEY",
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "SSH_AUTH_SOCK",
                "GITHUB_TOKEN",
                "ARBITRARY_HOST_VAR",
            ):
                self.assertNotIn(forbidden, child_env)


class FailClosedAndRegistryTests(unittest.TestCase):
    def test_protocol_conformance(self) -> None:
        stub = _StubSandboxBackend("stub-backend")
        launcher = ProcessSandboxLauncher(registry=SandboxBackendRegistry())
        self.assertIsInstance(stub, SandboxBackend)
        self.assertIsInstance(launcher, SandboxLauncher)

    def test_default_registry_fails_closed_without_spawning_child(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            marker = app_dir / "should_not_exist.txt"
            policy = SandboxPolicy(
                app_id="dev.luvatrix.fail_closed",
                app_dir=app_dir,
                fail_closed=True,
            )
            launcher = ProcessSandboxLauncher(registry=DEFAULT_SANDBOX_REGISTRY.copy())
            with self.assertRaises(SandboxUnavailableError):
                launcher.launch(
                    [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"],
                    policy=policy,
                )
            self.assertFalse(marker.exists())

    def test_unavailable_or_wrong_platform_backend_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            registry = SandboxBackendRegistry()
            registry.register(_StubSandboxBackend("unavailable", available=False))
            other_platform = "macos" if current_platform() != "macos" else "linux"
            registry.register(_StubSandboxBackend("other-os", platforms=(other_platform,), available=True))

            policy = SandboxPolicy(app_id="dev.luvatrix.closed", app_dir=app_dir, fail_closed=True)
            launcher = ProcessSandboxLauncher(registry=registry)
            with self.assertRaises(SandboxUnavailableError):
                launcher.launch([sys.executable, "-c", "pass"], policy=policy)

    def test_backend_returning_unsandboxed_plan_fails_closed_and_runs_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            registry = SandboxBackendRegistry()
            bad_backend = _StubSandboxBackend("downgrading", sandboxed=False)
            registry.register(bad_backend)

            policy = SandboxPolicy(app_id="dev.luvatrix.no_downgrade", app_dir=app_dir, fail_closed=True)
            launcher = ProcessSandboxLauncher(registry=registry)
            with self.assertRaises(SandboxUnavailableError):
                launcher.launch([sys.executable, "-c", "pass"], policy=policy)
            self.assertIn("cleanup", bad_backend.events)

    def test_registry_priority_preferred_selection_and_lifecycle_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            registry = SandboxBackendRegistry()
            low = _StubSandboxBackend("low-prio")
            high = _StubSandboxBackend("high-prio")
            registry.register(low, priority=10)
            registry.register(high, priority=50)

            with self.assertRaises(ValueError):
                registry.register(_StubSandboxBackend("high-prio"), priority=1)

            self.assertIs(registry.resolve(fail_closed=True), high)
            self.assertIs(registry.resolve(preferred="low-prio", fail_closed=True), low)

            launcher = ProcessSandboxLauncher(registry=registry)
            policy = SandboxPolicy(app_id="dev.luvatrix.hooks", app_dir=app_dir, fail_closed=True)
            with launcher.launch([sys.executable, "-c", "print('ok')"], policy=policy) as proc:
                self.assertEqual(proc.backend_name, "high-prio")
                self.assertTrue(proc.sandboxed)
                assert proc.proc.stdout is not None
                self.assertEqual(proc.proc.stdout.read().strip(), "ok")
                proc.wait(timeout=5.0)
                first_stop = proc.stop()
                second_stop = proc.stop()
                self.assertEqual(first_stop, second_stop)
                self.assertTrue(first_stop.already_exited)
            self.assertEqual(high.events, ["prepare", "post_spawn", "on_terminate", "cleanup"])
            self.assertEqual(len(high.spawned_pids), 1)

            # Unregistering falls back to low-prio.
            self.assertIs(registry.unregister("high-prio"), high)
            self.assertIs(registry.resolve(fail_closed=True), low)

    def test_post_spawn_failure_tears_down_process_group_and_runs_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            registry = SandboxBackendRegistry()
            failing = _StubSandboxBackend("failing-post-spawn", post_spawn_exc=RuntimeError("job attach failed"))
            registry.register(failing)
            launcher = ProcessSandboxLauncher(registry=registry)
            policy = SandboxPolicy(app_id="dev.luvatrix.post_spawn_fail", app_dir=app_dir, fail_closed=True)

            with self.assertRaisesRegex(RuntimeError, "job attach failed"):
                launcher.launch([sys.executable, "-c", "import time; time.sleep(30)"], policy=policy)

            self.assertIn("cleanup", failing.events)
            self.assertEqual(len(failing.spawned_pids), 1)
            self.assertTrue(_wait_pid_dead(failing.spawned_pids[0], timeout_s=2.0))

    def test_spawn_failure_and_reserved_popen_kwargs_run_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            registry = SandboxBackendRegistry()
            stub = _StubSandboxBackend("cleanup-check")
            registry.register(stub)
            launcher = ProcessSandboxLauncher(registry=registry)
            policy = SandboxPolicy(app_id="dev.luvatrix.spawn_err", app_dir=app_dir, fail_closed=True)

            with self.assertRaises(FileNotFoundError):
                launcher.launch(["/nonexistent/luvatrix-binary-xyz"], policy=policy)
            self.assertIn("cleanup", stub.events)

            cleanup_called = False

            def _mark_cleanup() -> None:
                nonlocal cleanup_called
                cleanup_called = True

            prepared = PreparedSandboxLaunch(
                backend_name="bad-kwargs",
                command=(sys.executable, "-c", "pass"),
                env={},
                cwd=app_dir,
                sandboxed=True,
                popen_kwargs={"shell": True},
                cleanup=_mark_cleanup,
            )
            supervisor = ProcessGroupSupervisor()
            with self.assertRaises(SandboxPolicyError):
                supervisor.spawn(prepared, policy=policy)
            self.assertTrue(cleanup_called)


@unittest.skipUnless(os.name == "posix", "POSIX process-group isolation tests")
class ProcessGroupSupervisionTests(unittest.TestCase):
    def _spawn_grandchild_script(self, *, ignore_sigterm: bool, child_crashes: bool) -> str:
        grandchild_lines = [
            "import signal, sys, time",
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if ignore_sigterm else "pass",
            "print('READY', flush=True)",
            "time.sleep(60)",
        ]
        grandchild_code = "; ".join(grandchild_lines)
        parent_lines = [
            "import json, os, signal, subprocess, sys, time",
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if ignore_sigterm else "pass",
            f"gc = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}], stdout=subprocess.PIPE, text=True)",
            "assert gc.stdout is not None and gc.stdout.readline().strip() == 'READY'",
            "print(json.dumps({'child_pid': os.getpid(), 'child_pgid': os.getpgrp(), 'grandchild_pid': gc.pid}), flush=True)",
        ]
        if child_crashes:
            parent_lines.append("os._exit(1)")
        else:
            parent_lines.append("time.sleep(60)")
        return "\n".join(parent_lines)

    def test_stop_kills_child_and_grandchild_in_isolated_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            policy = SandboxPolicy(app_id="dev.luvatrix.pgid_term", app_dir=Path(td), fail_closed=False)
            launcher = ProcessSandboxLauncher(registry=SandboxBackendRegistry())
            script = self._spawn_grandchild_script(ignore_sigterm=False, child_crashes=False)

            proc = launcher.launch([sys.executable, "-c", script], policy=policy)
            try:
                assert proc.proc.stdout is not None
                info = json.loads(proc.proc.stdout.readline())
                child_pid = int(info["child_pid"])
                child_pgid = int(info["child_pgid"])
                grandchild_pid = int(info["grandchild_pid"])

                self.assertNotEqual(child_pgid, os.getpgrp())
                self.assertEqual(proc.pgid, child_pgid)
                self.assertTrue(_pid_is_alive(child_pid))
                self.assertTrue(_pid_is_alive(grandchild_pid))

                result = proc.stop(timeout_s=2.0)
                self.assertIsInstance(result, TeardownResult)
                self.assertTrue(result.sent_sigterm)
                self.assertTrue(result.group_cleared)
                self.assertTrue(_wait_pid_dead(child_pid))
                self.assertTrue(_wait_pid_dead(grandchild_pid))
            finally:
                proc.stop(timeout_s=0.2)

    def test_stop_escalates_sigterm_to_sigkill_for_uncooperative_grandchild(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            policy = SandboxPolicy(app_id="dev.luvatrix.pgid_kill", app_dir=Path(td), fail_closed=False)
            launcher = ProcessSandboxLauncher(registry=SandboxBackendRegistry())
            script = self._spawn_grandchild_script(ignore_sigterm=True, child_crashes=False)

            proc = launcher.launch([sys.executable, "-c", script], policy=policy)
            try:
                assert proc.proc.stdout is not None
                info = json.loads(proc.proc.stdout.readline())
                child_pid = int(info["child_pid"])
                grandchild_pid = int(info["grandchild_pid"])
                self.assertTrue(_pid_is_alive(grandchild_pid))

                result = proc.stop(timeout_s=0.25)
                self.assertTrue(result.sent_sigterm)
                self.assertTrue(result.sent_sigkill)
                self.assertTrue(result.group_cleared)
                self.assertTrue(_wait_pid_dead(child_pid))
                self.assertTrue(_wait_pid_dead(grandchild_pid))
            finally:
                proc.stop(timeout_s=0.2)

    def test_crash_teardown_kills_orphaned_grandchild_even_after_child_exits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            policy = SandboxPolicy(app_id="dev.luvatrix.pgid_crash", app_dir=Path(td), fail_closed=False)
            launcher = ProcessSandboxLauncher(registry=SandboxBackendRegistry())
            script = self._spawn_grandchild_script(ignore_sigterm=True, child_crashes=True)

            proc = launcher.launch([sys.executable, "-c", script], policy=policy)
            try:
                assert proc.proc.stdout is not None
                info = json.loads(proc.proc.stdout.readline())
                grandchild_pid = int(info["grandchild_pid"])
                # Wait for direct child to finish crashing.
                returncode = proc.wait(timeout=3.0)
                self.assertEqual(returncode, 1)
                # Grandchild is still alive after child crashed!
                self.assertTrue(_pid_is_alive(grandchild_pid))
                self.assertTrue(proc.is_group_alive())

                result = proc.stop(timeout_s=0.25)
                self.assertTrue(result.sent_sigterm)
                self.assertTrue(result.sent_sigkill)
                self.assertTrue(result.group_cleared)
                self.assertTrue(_wait_pid_dead(grandchild_pid))
            finally:
                proc.stop(timeout_s=0.2)

    def test_context_manager_tears_down_grandchild_on_host_exception(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            policy = SandboxPolicy(app_id="dev.luvatrix.pgid_ctx", app_dir=Path(td), fail_closed=False)
            launcher = ProcessSandboxLauncher(registry=SandboxBackendRegistry())
            script = self._spawn_grandchild_script(ignore_sigterm=False, child_crashes=False)
            grandchild_pid = 0

            with self.assertRaisesRegex(RuntimeError, "simulated host crash"):
                with launcher.launch([sys.executable, "-c", script], policy=policy) as proc:
                    assert proc.proc.stdout is not None
                    info = json.loads(proc.proc.stdout.readline())
                    grandchild_pid = int(info["grandchild_pid"])
                    self.assertTrue(_pid_is_alive(grandchild_pid))
                    raise RuntimeError("simulated host crash")

            self.assertGreater(grandchild_pid, 0)
            self.assertTrue(_wait_pid_dead(grandchild_pid))

    def test_supervisor_stop_all_terminates_multiple_process_groups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            supervisor = ProcessGroupSupervisor()
            launcher = ProcessSandboxLauncher(registry=SandboxBackendRegistry(), supervisor=supervisor)
            policy = SandboxPolicy(app_id="dev.luvatrix.pgid_multi", app_dir=Path(td), fail_closed=False)
            script = self._spawn_grandchild_script(ignore_sigterm=False, child_crashes=False)

            p1 = launcher.launch([sys.executable, "-c", script], policy=policy)
            p2 = launcher.launch([sys.executable, "-c", script], policy=policy)
            try:
                assert p1.proc.stdout is not None and p2.proc.stdout is not None
                gc1 = int(json.loads(p1.proc.stdout.readline())["grandchild_pid"])
                gc2 = int(json.loads(p2.proc.stdout.readline())["grandchild_pid"])
                self.assertEqual(len(supervisor.active_processes), 2)
                self.assertTrue(_pid_is_alive(gc1))
                self.assertTrue(_pid_is_alive(gc2))

                results = supervisor.stop_all(timeout_s=2.0)
                self.assertEqual(len(results), 2)
                self.assertEqual(len(supervisor.active_processes), 0)
                self.assertTrue(_wait_pid_dead(gc1))
                self.assertTrue(_wait_pid_dead(gc2))
            finally:
                supervisor.stop_all(timeout_s=0.2)


if __name__ == "__main__":
    unittest.main()
