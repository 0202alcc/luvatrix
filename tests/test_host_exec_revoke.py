from __future__ import annotations

import base64
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any

from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.core.capability_policy import CapabilityTier, classify_capability
from luvatrix_core.core.host_exec_rpc import (
    CAPABILITY_HOST_PROCESS_EXEC,
    CAPABILITY_HOST_PTY,
    HOST_EXEC_RPC_METHODS,
    HOST_PROCESS_RPC_METHODS,
    HOST_PTY_RPC_METHODS,
    HostExecCapabilityDeniedError,
    HostExecContext,
    HostExecLimitError,
    HostExecService,
    HostExecSessionNotFoundError,
    HostExecValidationError,
    register_host_exec_rpcs,
)
from luvatrix_core.core.process_ipc import IPC_PROTOCOL_V3, validate_envelope
from luvatrix_core.core.rpc_registry import (
    RPC_ERROR_CAPABILITY_DENIED,
    RPC_ERROR_INTERNAL,
    RPC_ERROR_INVALID_PARAMS,
    RpcHandlerRegistry,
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


def _wait_pid_dead(pid: int, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _pid_is_alive(pid):
            return True
        time.sleep(0.02)
    return not _pid_is_alive(pid)


def _wait_for_json_file(path: Path, timeout_s: float = 4.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                try:
                    return json.loads(raw)
                except json.JSONDecodeError:
                    pass
        time.sleep(0.02)
    raise TimeoutError(f"timed out waiting for JSON file: {path}")


def _grandchild_script(info_path: Path, *, ignore_sigterm: bool = True) -> str:
    gc_lines = [
        "import signal, time",
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if ignore_sigterm else "pass",
        "print('GC_READY', flush=True)",
        "time.sleep(60)",
    ]
    gc_code = "; ".join(gc_lines)
    lines = [
        "import json, os, pathlib, signal, subprocess, sys, time",
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if ignore_sigterm else "pass",
        f"gc = subprocess.Popen([sys.executable, '-c', {gc_code!r}], stdout=subprocess.PIPE, text=True)",
        "assert gc.stdout is not None and gc.stdout.readline().strip() == 'GC_READY'",
        "payload = {'child_pid': os.getpid(), 'child_pgid': os.getpgrp(), 'grandchild_pid': gc.pid}",
        f"tmp = pathlib.Path({str(info_path)!r} + '.tmp')",
        f"dst = pathlib.Path({str(info_path)!r})",
        "tmp.write_text(json.dumps(payload), encoding='utf-8')",
        "tmp.replace(dst)",
        "print('PARENT_READY', flush=True)",
        "time.sleep(60)",
    ]
    return "\n".join(lines)


class HostExecCapabilityAndValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.work_dir = self.base / "work"
        self.work_dir.mkdir()
        self.outside_dir = self.base / "outside"
        self.outside_dir.mkdir()

        self.audit_events: list[dict[str, Any]] = []
        self.service = HostExecService(
            audit_logger=self.audit_events.append,
            default_cwd=self.work_dir,
            allowed_cwd_roots=(self.work_dir,),
            max_output_bytes=2048,
            revoke_timeout_s=0.2,
        )
        self.registry = RpcHandlerRegistry()
        register_host_exec_rpcs(self.registry, self.service)

    def tearDown(self) -> None:
        self.service.close()
        self._tmp.cleanup()

    def _dispatch(
        self,
        method: str,
        params: dict[str, Any],
        *,
        req_id: str | int = 1,
        app_id: str = "dev.test.execapp",
        granted_capabilities: set[str] | None = None,
        capability_checker: Any = None,
        context: Any = None,
    ) -> dict[str, Any]:
        resp = self.registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": req_id,
                "method": method,
                "params": params,
            },
            context=context,
            app_id=app_id,
            granted_capabilities=granted_capabilities,
            capability_checker=capability_checker,
        )
        wire = resp.to_wire()
        validate_envelope(wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        return wire

    def test_capabilities_are_tier3_and_all_methods_registered(self) -> None:
        self.assertEqual(classify_capability(CAPABILITY_HOST_PROCESS_EXEC), CapabilityTier.TIER_3)
        self.assertEqual(classify_capability(CAPABILITY_HOST_PTY), CapabilityTier.TIER_3)
        self.assertEqual(
            set(HOST_PROCESS_RPC_METHODS),
            {
                "host.process.exec",
                "host.process.spawn",
                "host.process.poll",
                "host.process.kill",
                "host.process.list",
            },
        )
        self.assertEqual(
            set(HOST_PTY_RPC_METHODS),
            {
                "host.pty.open",
                "host.pty.write",
                "host.pty.read",
                "host.pty.resize",
                "host.pty.close",
            },
        )
        for method in HOST_EXEC_RPC_METHODS:
            self.assertTrue(self.registry.has(method), f"missing registered RPC: {method}")

    def test_tier3_capability_denied_before_execution_direct_and_rpc(self) -> None:
        marker = self.work_dir / "must_not_exist.txt"
        argv = [
            sys.executable,
            "-c",
            f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')",
        ]

        # Direct call with no grants/checker fails closed.
        with self.assertRaises(HostExecCapabilityDeniedError):
            self.service.exec(argv, app_id="dev.test.denied")
        self.assertFalse(marker.exists())
        self.assertTrue(
            any(
                e["action"] == "host.process.exec"
                and e["status"] == "DENIED"
                and e["capability"] == CAPABILITY_HOST_PROCESS_EXEC
                for e in self.audit_events
            )
        )

        # Having host.pty does NOT authorize host.process.exec.
        with self.assertRaises(HostExecCapabilityDeniedError):
            self.service.exec(
                argv,
                app_id="dev.test.denied",
                granted_capabilities={CAPABILITY_HOST_PTY},
            )
        self.assertFalse(marker.exists())

        # Having host.process.exec does NOT authorize host.pty.
        with self.assertRaises(HostExecCapabilityDeniedError):
            self.service.pty_open(
                argv,
                app_id="dev.test.denied",
                granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
            )
        self.assertFalse(marker.exists())

        # Registry dispatch with empty grants returns DENIED without executing.
        wire_exec = self._dispatch(
            "host.process.exec",
            {"argv": argv},
            req_id="deny-1",
            granted_capabilities={"window.write", "storage.app"},
        )
        self.assertFalse(wire_exec["ok"])
        self.assertEqual(wire_exec["status"], "DENIED")
        self.assertEqual(wire_exec["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(wire_exec["error"]["capability"], CAPABILITY_HOST_PROCESS_EXEC)
        self.assertFalse(marker.exists())

        # Registry dispatch with no grants/checker also fails closed.
        wire_pty = self._dispatch(
            "host.pty.open",
            {"argv": argv},
            req_id="deny-2",
            granted_capabilities=None,
        )
        self.assertFalse(wire_pty["ok"])
        self.assertEqual(wire_pty["status"], "DENIED")
        self.assertEqual(wire_pty["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)
        self.assertEqual(wire_pty["error"]["capability"], CAPABILITY_HOST_PTY)
        self.assertFalse(marker.exists())

    def test_exec_success_stdin_cwd_and_nonzero_exit(self) -> None:
        sub = self.work_dir / "nested"
        sub.mkdir()
        code = (
            "import os, sys; "
            "data = sys.stdin.read(); "
            "print(f'OUT:{os.getcwd()}|{data}'); "
            "print('ERR_MSG', file=sys.stderr)"
        )
        wire = self._dispatch(
            "host.process.exec",
            {
                "argv": [sys.executable, "-c", code],
                "cwd": str(sub),
                "stdin": "hello-stdin",
            },
            req_id="exec-ok",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertTrue(wire["ok"])
        self.assertEqual(wire["status"], "OK")
        res = wire["result"]
        self.assertEqual(res["exit_code"], 0)
        self.assertFalse(res["timed_out"])
        self.assertFalse(res["truncated"])
        self.assertIn(f"OUT:{sub.resolve()}|hello-stdin", res["stdout"])
        self.assertIn("ERR_MSG", res["stderr"])
        self.assertIsInstance(res["session_id"], str)

        # Non-zero exit code still returns OK envelope with exit_code reported.
        wire_nz = self._dispatch(
            "host.process.exec",
            {"argv": [sys.executable, "-c", "import sys; sys.exit(42)"]},
            req_id="exec-nz",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(wire_nz["status"], "OK")
        self.assertEqual(wire_nz["result"]["exit_code"], 42)

        # Base64 stdin/stdout round-trip.
        raw_in = b"\x00\x01\xfe\xff"
        wire_b64 = self._dispatch(
            "host.process.exec",
            {
                "argv": [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                "stdin": base64.b64encode(raw_in).decode("ascii"),
                "stdin_encoding": "base64",
                "encoding": "base64",
            },
            req_id="exec-b64",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(wire_b64["status"], "OK")
        self.assertEqual(base64.b64decode(wire_b64["result"]["stdout"]), raw_in)

    def test_exec_timeout_kills_process_group_and_grandchild(self) -> None:
        info_path = self.work_dir / "timeout_info.json"
        script = _grandchild_script(info_path, ignore_sigterm=True)

        wire = self._dispatch(
            "host.process.exec",
            {
                "argv": [sys.executable, "-c", script],
                "timeout_s": 0.6,
            },
            req_id="exec-to",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(wire["status"], "OK")
        res = wire["result"]
        self.assertTrue(res["timed_out"])
        self.assertIsNotNone(res["pgid"])

        if info_path.exists():
            info = json.loads(info_path.read_text(encoding="utf-8"))
            self.assertTrue(_wait_pid_dead(int(info["child_pid"])))
            self.assertTrue(_wait_pid_dead(int(info["grandchild_pid"])))

    def test_exec_output_limit_truncates_cleanly(self) -> None:
        code = "import sys; sys.stdout.write('A' * 10000); sys.stderr.write('B' * 10000)"
        wire = self._dispatch(
            "host.process.exec",
            {
                "argv": [sys.executable, "-c", code],
                "max_output_bytes": 512,
            },
            req_id="exec-trunc",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(wire["status"], "OK")
        res = wire["result"]
        self.assertEqual(res["exit_code"], 0)
        self.assertTrue(res["truncated"])
        self.assertTrue(res["stdout_truncated"])
        self.assertTrue(res["stderr_truncated"])
        self.assertEqual(len(res["stdout"].encode("utf-8")), 512)
        self.assertEqual(len(res["stderr"].encode("utf-8")), 512)

    def test_shell_false_and_input_validation_rejects_bad_argv_and_cwd(self) -> None:
        marker = self.work_dir / "shell_injection.txt"
        payload = f"; touch {marker}; $(touch {marker})"
        wire = self._dispatch(
            "host.process.exec",
            {
                "argv": [sys.executable, "-c", "import sys; print(sys.argv[1])", payload],
            },
            req_id="shell-false",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(wire["status"], "OK")
        self.assertEqual(wire["result"]["stdout"].strip(), payload)
        self.assertFalse(marker.exists())

        # Invalid argv cases -> ERROR / INVALID_PARAMS.
        bad_params_cases = [
            {"argv": "echo hi"},  # string instead of list
            {"argv": []},  # empty list
            {"argv": [123]},  # non-string arg
            {"argv": [""]},  # empty executable
            {"argv": [sys.executable, "arg\x00nul"]},  # NUL byte in arg
            {"argv": [sys.executable, "-c", "pass"], "cwd": str(self.work_dir) + "\x00"},  # NUL in cwd
            {"argv": [sys.executable, "-c", "pass"], "cwd": str(self.work_dir / "missing_dir")},  # non-existent
            {"argv": [sys.executable, "-c", "pass"], "cwd": str(self.outside_dir)},  # outside allowed_cwd_roots
            {"argv": [sys.executable, "-c", "pass"], "env": {"LD_PRELOAD": "/evil.so"}},  # blocked env override
            {"argv": [sys.executable, "-c", "pass"], "env": {"DYLD_INSERT_LIBRARIES": "/evil.dylib"}},
            {"argv": [sys.executable, "-c", "pass"], "env": {"LUVATRIX_APP_ID": "spoof"}},
        ]
        for idx, params in enumerate(bad_params_cases):
            with self.subTest(case=idx, params=params):
                err_wire = self._dispatch(
                    "host.process.exec",
                    params,
                    req_id=f"bad-{idx}",
                    granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
                )
                self.assertFalse(err_wire["ok"])
                self.assertEqual(err_wire["status"], "ERROR")
                self.assertEqual(err_wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # Symlink escaping allowed_cwd_roots must also be rejected.
        escape_link = self.work_dir / "escape_link"
        escape_link.symlink_to(self.outside_dir)
        symlink_wire = self._dispatch(
            "host.process.exec",
            {"argv": [sys.executable, "-c", "pass"], "cwd": str(escape_link)},
            req_id="bad-symlink-cwd",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(symlink_wire["status"], "ERROR")
        self.assertEqual(symlink_wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # CWD pointing to a regular file instead of directory rejected.
        regular_file = self.work_dir / "not_a_dir.txt"
        regular_file.write_text("hi", encoding="utf-8")
        file_cwd_wire = self._dispatch(
            "host.process.exec",
            {"argv": [sys.executable, "-c", "pass"], "cwd": str(regular_file)},
            req_id="bad-file-cwd",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(file_cwd_wire["status"], "ERROR")
        self.assertEqual(file_cwd_wire["error"]["code"], RPC_ERROR_INVALID_PARAMS)

    def test_secret_env_scrubbing_for_exec_and_pty(self) -> None:
        host_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8",
            "SAFE_ALLOWED_FLAG": "yes-allowed",
            "AWS_SECRET_ACCESS_KEY": "super-secret-aws-key-999",
            "OPENAI_API_KEY": "sk-secret-openai-999",
            "ANTHROPIC_API_KEY": "sk-ant-secret-999",
            "GITHUB_TOKEN": "ghp_secret_token_999",
            "SSH_AUTH_SOCK": "/tmp/fake-ssh-agent.sock",
            "LD_PRELOAD": "/tmp/evil.so",
            "HOME": "/home/hostuser",
            "PYTHONPATH": "/host/poison",
            "ARBITRARY_HOST_VAR": "never-leak-me",
        }
        scrub_service = HostExecService(
            audit_logger=self.audit_events.append,
            default_cwd=self.work_dir,
            host_env=host_env,
            allow_env=("SAFE_ALLOWED_FLAG",),
            revoke_timeout_s=0.2,
        )
        try:
            res = scrub_service.exec(
                [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"],
                env={"CUSTOM_SAFE_VAR": "ok-value"},
                app_id="dev.test.envscrub",
                granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
            )
            child_env = json.loads(res["stdout"])
            self.assertEqual(child_env.get("SAFE_ALLOWED_FLAG"), "yes-allowed")
            self.assertEqual(child_env.get("CUSTOM_SAFE_VAR"), "ok-value")
            self.assertEqual(child_env.get("LUVATRIX_APP_ID"), "dev.test.envscrub")
            for forbidden in (
                "AWS_SECRET_ACCESS_KEY",
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "GITHUB_TOKEN",
                "SSH_AUTH_SOCK",
                "LD_PRELOAD",
                "HOME",
                "PYTHONPATH",
                "ARBITRARY_HOST_VAR",
            ):
                self.assertNotIn(forbidden, child_env, f"{forbidden} leaked to exec child")

            if os.name == "posix":
                env_out_file = self.work_dir / "pty_env.json"
                pty_code = (
                    "import json, os, pathlib; "
                    f"pathlib.Path({str(env_out_file)!r}).write_text(json.dumps(dict(os.environ)), encoding='utf-8')"
                )
                opened = scrub_service.pty_open(
                    [sys.executable, "-c", pty_code],
                    app_id="dev.test.envscrub",
                    granted_capabilities={CAPABILITY_HOST_PTY},
                )
                try:
                    pty_env = _wait_for_json_file(env_out_file)
                    self.assertEqual(pty_env.get("SAFE_ALLOWED_FLAG"), "yes-allowed")
                    self.assertEqual(pty_env.get("LUVATRIX_APP_ID"), "dev.test.envscrub")
                    for forbidden in (
                        "AWS_SECRET_ACCESS_KEY",
                        "OPENAI_API_KEY",
                        "ANTHROPIC_API_KEY",
                        "GITHUB_TOKEN",
                        "SSH_AUTH_SOCK",
                        "LD_PRELOAD",
                        "HOME",
                        "PYTHONPATH",
                        "ARBITRARY_HOST_VAR",
                    ):
                        self.assertNotIn(forbidden, pty_env, f"{forbidden} leaked to PTY child")
                finally:
                    scrub_service.pty_close(
                        opened["session_id"],
                        app_id="dev.test.envscrub",
                        granted_capabilities={CAPABILITY_HOST_PTY},
                    )
        finally:
            scrub_service.close()


@unittest.skipUnless(os.name == "posix", "POSIX PTY and process-group tests")
class HostPtyAndRevocationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.audit_events: list[dict[str, Any]] = []
        self.jsonl_sink = JsonlAuditSink(self.base / "audit.jsonl")
        self.sqlite_sink = SQLiteAuditSink(self.base / "audit.db")

        def _audit(entry: dict[str, Any]) -> None:
            self.audit_events.append(entry)
            self.jsonl_sink.log(entry)
            self.sqlite_sink.log(entry)

        self.service = HostExecService(
            audit_logger=_audit,
            default_cwd=self.base,
            revoke_timeout_s=0.2,
        )
        self.registry = RpcHandlerRegistry()
        register_host_exec_rpcs(self.registry, self.service)

    def tearDown(self) -> None:
        self.service.close()
        self.sqlite_sink.close()
        self._tmp.cleanup()

    def _dispatch(
        self,
        method: str,
        params: dict[str, Any],
        *,
        req_id: str | int = 1,
        app_id: str = "dev.test.ptyapp",
        granted_capabilities: set[str] | None = None,
    ) -> dict[str, Any]:
        resp = self.registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": req_id,
                "method": method,
                "params": params,
            },
            app_id=app_id,
            granted_capabilities=granted_capabilities,
        )
        wire = resp.to_wire()
        validate_envelope(wire, expected_version=IPC_PROTOCOL_V3, direction="host_to_app")
        return wire

    def _read_pty_until(
        self,
        session_id: str,
        needle: str,
        *,
        app_id: str = "dev.test.ptyapp",
        timeout_s: float = 4.0,
    ) -> str:
        deadline = time.monotonic() + timeout_s
        collected = ""
        while time.monotonic() < deadline:
            wire = self._dispatch(
                "host.pty.read",
                {"session_id": session_id, "timeout_s": 0.1, "max_bytes": 4096},
                app_id=app_id,
                granted_capabilities={CAPABILITY_HOST_PTY},
            )
            self.assertEqual(wire["status"], "OK")
            chunk = wire["result"]["data"]
            if chunk:
                collected += chunk
                if needle in collected:
                    return collected
            if wire["result"]["eof"]:
                break
        return collected

    def test_pty_open_write_read_resize_close_roundtrip(self) -> None:
        pty_script = (
            "import os, sys; "
            "print(f'TTY={os.isatty(0)}', flush=True); "
            "sz = os.get_terminal_size(0); "
            "print(f'INIT_SIZE={sz.columns}x{sz.lines}', flush=True); "
            "line1 = sys.stdin.readline().strip(); "
            "print(f'GOT1={line1}', flush=True); "
            "line2 = sys.stdin.readline().strip(); "
            "sz2 = os.get_terminal_size(0); "
            "print(f'RESIZED={sz2.columns}x{sz2.lines}|{line2}', flush=True)"
        )
        open_wire = self._dispatch(
            "host.pty.open",
            {
                "argv": [sys.executable, "-c", pty_script],
                "rows": 24,
                "cols": 80,
            },
            req_id="pty-open",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(open_wire["status"], "OK")
        session_id = open_wire["result"]["session_id"]
        pid = int(open_wire["result"]["pid"])
        pgid = int(open_wire["result"]["pgid"])
        self.assertNotEqual(pgid, os.getpgrp())
        self.assertEqual(open_wire["result"]["rows"], 24)
        self.assertEqual(open_wire["result"]["cols"], 80)

        master_fd = self.service.get_pty_master_fd(session_id)
        self.assertIsNotNone(master_fd)
        assert master_fd is not None

        boot_out = self._read_pty_until(session_id, "INIT_SIZE=80x24")
        self.assertIn("TTY=True", boot_out)
        self.assertIn("INIT_SIZE=80x24", boot_out)

        # Write secret-like payload and verify echo/response while ensuring payload is NOT in audit log.
        secret_stdin = "SECRET_PTY_INPUT_XYZ987"
        write1 = self._dispatch(
            "host.pty.write",
            {"session_id": session_id, "data": secret_stdin + "\n"},
            req_id="pty-w1",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(write1["status"], "OK")
        self.assertEqual(write1["result"]["bytes_written"], len(secret_stdin) + 1)

        out1 = self._read_pty_until(session_id, f"GOT1={secret_stdin}")
        self.assertIn(f"GOT1={secret_stdin}", out1)

        # Resize PTY and verify child sees new geometry.
        resize_wire = self._dispatch(
            "host.pty.resize",
            {"session_id": session_id, "rows": 40, "cols": 120},
            req_id="pty-resize",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(resize_wire["status"], "OK")
        self.assertEqual(resize_wire["result"]["rows"], 40)
        self.assertEqual(resize_wire["result"]["cols"], 120)

        write2 = self._dispatch(
            "host.pty.write",
            {"session_id": session_id, "data": "check_size\n"},
            req_id="pty-w2",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(write2["status"], "OK")
        out2 = self._read_pty_until(session_id, "RESIZED=120x40|check_size")
        self.assertIn("RESIZED=120x40|check_size", out2)

        # Close PTY and confirm fd closed + process group cleared.
        close_wire = self._dispatch(
            "host.pty.close",
            {"session_id": session_id},
            req_id="pty-close",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(close_wire["status"], "OK")
        self.assertTrue(close_wire["result"]["group_cleared"])
        self.assertTrue(close_wire["result"]["fd_closed"])
        self.assertTrue(_wait_pid_dead(pid))

        # Verify master_fd is actually closed in the OS.
        with self.assertRaises(OSError) as cm:
            os.fstat(master_fd)
        self.assertEqual(cm.exception.errno, errno.EBADF)

        # Audit log must record every PTY operation WITHOUT logging the written payload!
        actions = {e["action"] for e in self.audit_events}
        for expected in (
            "host.pty.open",
            "host.pty.write",
            "host.pty.read",
            "host.pty.resize",
            "host.pty.close",
        ):
            self.assertIn(expected, actions)
        serialized_audit = json.dumps(self.audit_events)
        self.assertNotIn(secret_stdin, serialized_audit)

    def test_spawn_poll_list_kill_and_cross_app_isolation(self) -> None:
        info_path = self.base / "spawn_info.json"
        script = _grandchild_script(info_path, ignore_sigterm=False)

        spawn_wire = self._dispatch(
            "host.process.spawn",
            {"argv": [sys.executable, "-c", script]},
            req_id="sp-1",
            app_id="dev.test.app_a",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(spawn_wire["status"], "OK")
        session_id = spawn_wire["result"]["session_id"]

        info = _wait_for_json_file(info_path)
        child_pid = int(info["child_pid"])
        grandchild_pid = int(info["grandchild_pid"])
        self.assertTrue(_pid_is_alive(child_pid))
        self.assertTrue(_pid_is_alive(grandchild_pid))

        # List shows session for app_a, NOT for app_b.
        list_a = self._dispatch(
            "host.process.list",
            {},
            req_id="ls-a",
            app_id="dev.test.app_a",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual([s["session_id"] for s in list_a["result"]["sessions"]], [session_id])

        list_b = self._dispatch(
            "host.process.list",
            {},
            req_id="ls-b",
            app_id="dev.test.app_b",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(list_b["result"]["sessions"], [])

        # App B cannot poll or kill App A's session.
        cross_poll = self._dispatch(
            "host.process.poll",
            {"session_id": session_id},
            req_id="x-poll",
            app_id="dev.test.app_b",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(cross_poll["status"], "ERROR")
        self.assertEqual(cross_poll["error"]["code"], RPC_ERROR_INTERNAL)

        # App A polls and sees PARENT_READY + running=True.
        deadline = time.monotonic() + 2.0
        polled_stdout = ""
        while time.monotonic() < deadline and "PARENT_READY" not in polled_stdout:
            poll_wire = self._dispatch(
                "host.process.poll",
                {"session_id": session_id},
                req_id="poll-a",
                app_id="dev.test.app_a",
                granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
            )
            self.assertEqual(poll_wire["status"], "OK")
            self.assertTrue(poll_wire["result"]["running"])
            polled_stdout += poll_wire["result"]["stdout"]
            if "PARENT_READY" not in polled_stdout:
                time.sleep(0.02)
        self.assertIn("PARENT_READY", polled_stdout)

        # Kill terminates both child and grandchild.
        kill_wire = self._dispatch(
            "host.process.kill",
            {"session_id": session_id},
            req_id="kill-a",
            app_id="dev.test.app_a",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(kill_wire["status"], "OK")
        self.assertTrue(kill_wire["result"]["group_cleared"])
        self.assertTrue(_wait_pid_dead(child_pid))
        self.assertTrue(_wait_pid_dead(grandchild_pid))

    def test_revocation_immediately_kills_spawned_process_and_grandchild_ignoring_sigterm(self) -> None:
        exec_info_a = self.base / "rev_exec_a.json"
        pty_info_a = self.base / "rev_pty_a.json"
        exec_info_b = self.base / "rev_exec_b.json"

        spawn_a = self.service.spawn(
            [sys.executable, "-c", _grandchild_script(exec_info_a, ignore_sigterm=True)],
            app_id="dev.test.app_a",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        pty_a = self.service.pty_open(
            [sys.executable, "-c", _grandchild_script(pty_info_a, ignore_sigterm=True)],
            app_id="dev.test.app_a",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        spawn_b = self.service.spawn(
            [sys.executable, "-c", _grandchild_script(exec_info_b, ignore_sigterm=True)],
            app_id="dev.test.app_b",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )

        info_ea = _wait_for_json_file(exec_info_a)
        info_pa = _wait_for_json_file(pty_info_a)
        info_eb = _wait_for_json_file(exec_info_b)

        pty_master_fd = self.service.get_pty_master_fd(pty_a["session_id"])
        self.assertIsNotNone(pty_master_fd)
        assert pty_master_fd is not None

        # Confirm all 6 processes (3 children + 3 grandchildren) are alive.
        for pid in (
            info_ea["child_pid"],
            info_ea["grandchild_pid"],
            info_pa["child_pid"],
            info_pa["grandchild_pid"],
            info_eb["child_pid"],
            info_eb["grandchild_pid"],
        ):
            self.assertTrue(_pid_is_alive(int(pid)), f"expected pid {pid} alive")

        # 1) Revoke ONLY host.process.exec for app_a -> kills spawn_a + its grandchild (via SIGTERM->SIGKILL).
        rev1 = self.service.revoke_app("dev.test.app_a", capability=CAPABILITY_HOST_PROCESS_EXEC)
        self.assertEqual(rev1["killed_count"], 1)
        self.assertEqual(rev1["session_ids"], [spawn_a["session_id"]])
        self.assertTrue(rev1["sessions"][0]["sent_sigterm"])
        self.assertTrue(rev1["sessions"][0]["sent_sigkill"])
        self.assertTrue(rev1["sessions"][0]["group_cleared"])
        self.assertTrue(_wait_pid_dead(int(info_ea["child_pid"])))
        self.assertTrue(_wait_pid_dead(int(info_ea["grandchild_pid"])))

        # App A's PTY and App B's exec MUST still be alive!
        self.assertTrue(_pid_is_alive(int(info_pa["child_pid"])))
        self.assertTrue(_pid_is_alive(int(info_pa["grandchild_pid"])))
        self.assertTrue(_pid_is_alive(int(info_eb["child_pid"])))
        self.assertTrue(_pid_is_alive(int(info_eb["grandchild_pid"])))

        # 2) Revoke ALL capabilities for app_a (capability=None) -> kills pty_a + grandchild + closes master_fd.
        rev2 = self.service.revoke_app("dev.test.app_a")
        self.assertEqual(rev2["killed_count"], 1)
        self.assertEqual(rev2["session_ids"], [pty_a["session_id"]])
        self.assertTrue(rev2["sessions"][0]["sent_sigterm"])
        self.assertTrue(rev2["sessions"][0]["sent_sigkill"])
        self.assertTrue(rev2["sessions"][0]["group_cleared"])
        self.assertTrue(rev2["sessions"][0]["fd_closed"])
        self.assertTrue(_wait_pid_dead(int(info_pa["child_pid"])))
        self.assertTrue(_wait_pid_dead(int(info_pa["grandchild_pid"])))
        with self.assertRaises(OSError) as cm:
            os.fstat(pty_master_fd)
        self.assertEqual(cm.exception.errno, errno.EBADF)

        # App B's exec MUST STILL be alive!
        self.assertTrue(_pid_is_alive(int(info_eb["child_pid"])))
        self.assertTrue(_pid_is_alive(int(info_eb["grandchild_pid"])))

        # 3) Revoke App B -> kills spawn_b + grandchild.
        rev3 = self.service.revoke_app("dev.test.app_b")
        self.assertEqual(rev3["killed_count"], 1)
        self.assertTrue(_wait_pid_dead(int(info_eb["child_pid"])))
        self.assertTrue(_wait_pid_dead(int(info_eb["grandchild_pid"])))

        # Verify revocation audit events persisted to both JSONL and SQLite sinks.
        jsonl_summary = self.jsonl_sink.summarize()
        sqlite_summary = self.sqlite_sink.summarize()
        self.assertEqual(jsonl_summary["by_action"].get("host.exec.revoke"), 3)
        self.assertEqual(jsonl_summary["by_action"].get("host.exec.revoke_kill"), 3)
        self.assertEqual(sqlite_summary["by_action"].get("host.exec.revoke"), 3)
        self.assertEqual(sqlite_summary["by_action"].get("host.exec.revoke_kill"), 3)

    def test_revocation_kills_inflight_synchronous_exec_and_grandchild(self) -> None:
        info_path = self.base / "inflight_exec.json"
        script = _grandchild_script(info_path, ignore_sigterm=True)
        holder: dict[str, Any] = {}

        def _run_exec() -> None:
            holder["result"] = self.service.exec(
                [sys.executable, "-c", script],
                timeout_s=30.0,
                app_id="dev.test.inflight",
                granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
            )

        t = threading.Thread(target=_run_exec, daemon=True)
        t.start()
        try:
            info = _wait_for_json_file(info_path)
            self.assertTrue(_pid_is_alive(int(info["child_pid"])))
            self.assertTrue(_pid_is_alive(int(info["grandchild_pid"])))

            rev = self.service.revoke_app("dev.test.inflight", capability=CAPABILITY_HOST_PROCESS_EXEC)
            self.assertEqual(rev["killed_count"], 1)
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive())
            self.assertTrue(holder["result"]["revoked"])
            self.assertTrue(_wait_pid_dead(int(info["child_pid"])))
            self.assertTrue(_wait_pid_dead(int(info["grandchild_pid"])))
        finally:
            self.service.revoke_app("dev.test.inflight")
            t.join(timeout=2.0)

    def test_audit_never_logs_sensitive_stdin_or_env_values(self) -> None:
        secret_stdin = "SUPER_SECRET_STDIN_PAYLOAD_42"
        secret_env = "SUPER_SECRET_ENV_VALUE_42"
        res = self.service.exec(
            [sys.executable, "-c", "import sys; sys.stdin.read(); print('done')"],
            stdin=secret_stdin,
            env={"APP_CUSTOM_VAR": secret_env},
            app_id="dev.test.audit_redaction",
            granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
        )
        self.assertEqual(res["exit_code"], 0)
        exec_entries = [e for e in self.audit_events if e["action"] == "host.process.exec" and e["status"] == "OK"]
        self.assertTrue(exec_entries)
        last = exec_entries[-1]
        self.assertEqual(last["executable"], sys.executable)
        self.assertEqual(last["argv_count"], 3)
        self.assertEqual(last["exit_code"], 0)
        self.assertEqual(last["session_id"], res["session_id"])

        serialized = json.dumps(self.audit_events)
        self.assertNotIn(secret_stdin, serialized)
        self.assertNotIn(secret_env, serialized)

    def test_pty_validation_error_paths_session_limits_and_unrelated_revoke_noop(self) -> None:
        # Invalid PTY resize / open / write params return ERROR / INVALID_PARAMS.
        bad_open = self._dispatch(
            "host.pty.open",
            {"argv": [sys.executable, "-c", "pass"], "rows": 0, "cols": 80},
            req_id="pty-bad-rows",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(bad_open["status"], "ERROR")
        self.assertEqual(bad_open["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # Spawn failure on nonexistent executable audits ERROR and leaves no tracked session.
        missing_open = self._dispatch(
            "host.pty.open",
            {"argv": ["/nonexistent/luvatrix-pty-bin-xyz"]},
            req_id="pty-missing-bin",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(missing_open["status"], "ERROR")
        self.assertTrue(
            any(e["action"] == "host.pty.open" and e["status"] == "ERROR" for e in self.audit_events)
        )

        # Missing data param on host.pty.write -> INVALID_PARAMS.
        bad_write = self._dispatch(
            "host.pty.write",
            {"session_id": "pty_unknown"},
            req_id="pty-missing-data",
            granted_capabilities={CAPABILITY_HOST_PTY},
        )
        self.assertEqual(bad_write["status"], "ERROR")
        self.assertEqual(bad_write["error"]["code"], RPC_ERROR_INVALID_PARAMS)

        # Per-app session limit enforcement + unrelated capability revoke is a no-op.
        limited_svc = HostExecService(
            audit_logger=self.audit_events.append,
            default_cwd=self.base,
            max_sessions_per_app=1,
            revoke_timeout_s=0.2,
        )
        try:
            s1 = limited_svc.spawn(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                app_id="dev.test.limited",
                granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
            )
            with self.assertRaises(HostExecLimitError):
                limited_svc.spawn(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    app_id="dev.test.limited",
                    granted_capabilities={CAPABILITY_HOST_PROCESS_EXEC},
                )
            noop = limited_svc.revoke_app("dev.test.limited", capability="storage.app")
            self.assertEqual(noop["killed_count"], 0)
            self.assertTrue(_pid_is_alive(int(s1["pid"])))
        finally:
            limited_svc.close()

    def test_dynamic_capability_checker_revocation_blocks_subsequent_rpcs(self) -> None:
        active_grants = {CAPABILITY_HOST_PROCESS_EXEC}
        ctx = HostExecContext(
            app_id="dev.test.dynamic",
            capability_checker=lambda cap: cap in active_grants,
        )
        resp1 = self.registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": "dyn-1",
                "method": "host.process.spawn",
                "params": {"argv": [sys.executable, "-c", "import time; time.sleep(30)"]},
            },
            context=ctx,
            app_id="dev.test.dynamic",
            capability_checker=ctx.capability_checker,
        ).to_wire()
        self.assertEqual(resp1["status"], "OK")
        pid = int(resp1["result"]["pid"])
        self.assertTrue(_pid_is_alive(pid))

        # Simulate permission revocation in policy + immediate teardown in HostExecService.
        active_grants.discard(CAPABILITY_HOST_PROCESS_EXEC)
        rev = self.service.revoke_app("dev.test.dynamic", capability=CAPABILITY_HOST_PROCESS_EXEC)
        self.assertEqual(rev["killed_count"], 1)
        self.assertTrue(_wait_pid_dead(pid))

        # Subsequent RPC is immediately DENIED.
        resp2 = self.registry.dispatch_envelope(
            {
                "v": 3,
                "type": "app.rpc_request",
                "req_id": "dyn-2",
                "method": "host.process.exec",
                "params": {"argv": [sys.executable, "-c", "print('nope')"]},
            },
            context=ctx,
            app_id="dev.test.dynamic",
            capability_checker=ctx.capability_checker,
        ).to_wire()
        self.assertEqual(resp2["status"], "DENIED")
        self.assertEqual(resp2["error"]["code"], RPC_ERROR_CAPABILITY_DENIED)


class LazyImportHygieneTests(unittest.TestCase):
    def test_importing_host_exec_rpc_avoids_eager_platform_and_torch_imports(self) -> None:
        code = (
            "import sys; "
            "import luvatrix_core.core.host_exec_rpc; "
            "forbidden = [m for m in ('torch', 'AppKit', 'Metal', 'Quartz', 'vulkan') if m in sys.modules]; "
            "assert not forbidden, f'eager imports found: {forbidden}'; "
            "print('CLEAN')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "CLEAN")


if __name__ == "__main__":
    unittest.main()
