from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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
from luvatrix_core.core.sandbox_macos import (
    DEFAULT_SANDBOX_EXEC_PATH,
    MACOS_ESSENTIAL_READ_SUBPATHS,
    MACOS_SEATBELT_BACKEND_NAME,
    MACOS_SEATBELT_PRIORITY,
    MacOSSeatbeltBackend,
    compile_seatbelt_profile,
    escape_sbpl_path,
    register_macos_seatbelt_backend,
)


def _create_fake_sandbox_exec(directory: Path, *, record_path: Path | None = None, executable: bool = True) -> Path:
    """Create a tiny POSIX script mimicking `/usr/bin/sandbox-exec -f <profile> -- <cmd>`."""
    script_path = directory / "fake-sandbox-exec"
    recorder = ""
    if record_path is not None:
        recorder = (
            f"record_path = {str(record_path)!r}\n"
            "import json, os, stat\n"
            "st = os.stat(profile_path)\n"
            "with open(record_path, 'w', encoding='utf-8') as fh:\n"
            "    json.dump({'argv': sys.argv[1:], 'profile_path': profile_path, "
            "'profile_mode': stat.S_IMODE(st.st_mode), "
            "'profile_text': open(profile_path, encoding='utf-8').read()}, fh)\n"
        )
    script_body = (
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if len(args) < 4 or args[0] != '-f' or args[2] != '--':\n"
        "    sys.stderr.write(f'bad sandbox-exec args: {args!r}\\n')\n"
        "    sys.exit(2)\n"
        "profile_path = args[1]\n"
        f"{recorder}"
        "cmd = args[3:]\n"
        "os.execv(cmd[0], cmd)\n"
    )
    script_path.write_text(script_body, encoding="utf-8")
    os.chmod(script_path, 0o700 if executable else 0o644)
    return script_path


class SeatbeltProfileCompilerTests(unittest.TestCase):
    def test_compile_is_deterministic_with_deny_default_and_scoped_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "app"
            ro_a = root / "ro_a"
            ro_b = root / "ro_b"
            rt_lib = root / "runtime_lib"
            tmp_dir = root / "app_tmp"
            cache_dir = root / "app_cache"
            rw_data = root / "rw_data"
            for d in (app_dir, ro_a, ro_b, rt_lib, tmp_dir, cache_dir, rw_data):
                d.mkdir()

            policy_1 = SandboxPolicy(
                app_id="dev.luvatrix.seatbelt_test",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                cache_dir=cache_dir,
                read_only_paths=(ro_b, ro_a),
                read_write_paths=(rw_data,),
                runtime_read_paths=(rt_lib,),
            )
            policy_2 = SandboxPolicy(
                app_id="dev.luvatrix.seatbelt_test",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                cache_dir=cache_dir,
                read_only_paths=(ro_a, ro_b),
                read_write_paths=(rw_data,),
                runtime_read_paths=(rt_lib,),
            )

            sbpl_1 = compile_seatbelt_profile(policy_1)
            sbpl_2 = compile_seatbelt_profile(policy_2)

            self.assertEqual(sbpl_1, sbpl_2)
            self.assertEqual(sbpl_1, compile_seatbelt_profile(policy_1))

            lines = [line.strip() for line in sbpl_1.splitlines() if line.strip() and not line.strip().startswith(";")]
            self.assertEqual(lines[0], "(version 1)")
            self.assertEqual(lines[1], "(deny default)")

            # Essential macOS runtime libs, dyld, sysctl, and mach basics are present.
            for essential in ("/usr/lib", "/System/Library"):
                self.assertIn(essential, MACOS_ESSENTIAL_READ_SUBPATHS)
                self.assertIn(f'(subpath "{essential}")', sbpl_1)
            self.assertIn("(allow sysctl-read)", sbpl_1)
            self.assertIn("(allow mach-lookup", sbpl_1)
            self.assertIn("(allow file-map-executable", sbpl_1)

            # Declared readable and writable subpaths appear in their respective blocks.
            for ro_path in (app_dir, ro_a, ro_b, rt_lib):
                self.assertIn(f'(subpath "{ro_path.resolve()}")', sbpl_1)
            for rw_path in (tmp_dir, cache_dir, rw_data):
                self.assertIn(f'(subpath "{rw_path.resolve()}")', sbpl_1)

            # Read-only app_dir must NOT appear in a file-write* block.
            rw_section = sbpl_1.split("(allow file-read* file-write*", 1)[1].split("\n\n", 1)[0]
            self.assertNotIn(f'(subpath "{app_dir.resolve()}")', rw_section)
            self.assertNotIn(f'(subpath "{ro_a.resolve()}")', rw_section)
            self.assertIn(f'(subpath "{tmp_dir.resolve()}")', rw_section)
            self.assertIn(f'(subpath "{cache_dir.resolve()}")', rw_section)
            self.assertIn(f'(subpath "{rw_data.resolve()}")', rw_section)

            # Sensitive user paths are never granted.
            self.assertNotIn(".ssh", sbpl_1)
            self.assertNotIn(".aws", sbpl_1)
            self.assertNotIn("(allow file-read*)\n", sbpl_1)
            self.assertNotIn("(allow file-write*)\n", sbpl_1)

    def test_network_denied_by_default_and_enabled_only_when_allow_network_true(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            app_dir.mkdir()

            tier2_policy = SandboxPolicy.from_capabilities(
                app_id="dev.luvatrix.net_denied",
                app_dir=app_dir,
                granted_capabilities=["window.write", "network.hosts:api.example.com"],
            )
            denied_sbpl = compile_seatbelt_profile(tier2_policy)
            self.assertIn("(deny network*)", denied_sbpl)
            self.assertNotIn("(allow network*)", denied_sbpl)

            tier3_policy = SandboxPolicy.from_capabilities(
                app_id="dev.luvatrix.net_allowed",
                app_dir=app_dir,
                granted_capabilities=["window.write", "network.any"],
            )
            allowed_sbpl = compile_seatbelt_profile(tier3_policy)
            self.assertIn("(allow network*)", allowed_sbpl)
            self.assertNotIn("(deny network*)", allowed_sbpl)

    def test_subprocess_exec_is_restricted_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            tool_bin = Path(td) / "bin" / "helper"
            app_dir.mkdir()
            tool_bin.parent.mkdir()
            tool_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            strict_policy = SandboxPolicy(
                app_id="dev.luvatrix.no_fork",
                app_dir=app_dir,
                allow_subprocess_exec=False,
                allowed_exec_paths=(tool_bin,),
            )
            strict_sbpl = compile_seatbelt_profile(strict_policy, executable_paths=("/usr/bin/python3",))
            self.assertIn("(deny process-fork)", strict_sbpl)
            self.assertNotIn("(allow process-fork)", strict_sbpl)
            self.assertNotIn("(allow process-exec)\n", strict_sbpl)
            self.assertIn('(literal "/usr/bin/python3")', strict_sbpl)
            self.assertIn(f'(subpath "{tool_bin.resolve()}")', strict_sbpl)

            exec_policy = SandboxPolicy(
                app_id="dev.luvatrix.allow_fork",
                app_dir=app_dir,
                allow_subprocess_exec=True,
            )
            exec_sbpl = compile_seatbelt_profile(exec_policy)
            self.assertIn("(allow process-fork)", exec_sbpl)
            self.assertIn("(allow process-exec)", exec_sbpl)

    def test_sbpl_path_escaping_allows_spaces_escapes_backslashes_and_rejects_injection(self) -> None:
        self.assertEqual(
            escape_sbpl_path("/Users/alec/Library/Application Support/My App/"),
            "/Users/alec/Library/Application Support/My App",
        )
        self.assertEqual(escape_sbpl_path("/"), "/")
        self.assertEqual(escape_sbpl_path("/tmp/dir\\with\\slash"), "/tmp/dir\\\\with\\\\slash")

        injection_samples = (
            '/tmp/evil") (allow default) (subpath "/tmp',
            '/tmp/has"quote',
            "/tmp/has(open_paren",
            "/tmp/has)close_paren",
            "/tmp/has\n(allow network*)",
            "/tmp/has\r(allow default)",
            "/tmp/has\x00nul",
            "/tmp/has\tcontrol",
            "relative/path/not/allowed",
        )
        for bad in injection_samples:
            with self.subTest(bad=bad):
                with self.assertRaises(SandboxPolicyError):
                    escape_sbpl_path(bad)

        # End-to-end rejection through compile_seatbelt_profile for policy fields & executable_paths.
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            safe_app = base / "app"
            safe_app.mkdir()

            bad_policy_paths = (
                base / 'evil") (allow network*) (subpath "/tmp',
                base / "bad(paren)",
                base / "bad\nnewline",
            )
            for bad_path in bad_policy_paths:
                with self.subTest(policy_path=str(bad_path)):
                    policy = SandboxPolicy(
                        app_id="dev.luvatrix.inject",
                        app_dir=safe_app,
                        read_only_paths=(bad_path,),
                    )
                    with self.assertRaises(SandboxPolicyError):
                        compile_seatbelt_profile(policy)

            safe_policy = SandboxPolicy(app_id="dev.luvatrix.safe", app_dir=safe_app)
            with self.assertRaises(SandboxPolicyError):
                compile_seatbelt_profile(safe_policy, executable_paths=("/tmp/evil\x00bin",))


class MacOSSeatbeltBackendTests(unittest.TestCase):
    def test_backend_protocol_and_identity(self) -> None:
        backend = MacOSSeatbeltBackend()
        self.assertIsInstance(backend, SandboxBackend)
        self.assertEqual(backend.name, MACOS_SEATBELT_BACKEND_NAME)
        self.assertEqual(backend.name, "macos-seatbelt")
        self.assertEqual(backend.platforms, ("macos",))
        self.assertEqual(DEFAULT_SANDBOX_EXEC_PATH, Path("/usr/bin/sandbox-exec"))

    def test_fail_closed_on_non_darwin_and_when_sandbox_exec_missing_or_not_executable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "app"
            profile_dir = root / "profiles"
            app_dir.mkdir()
            profile_dir.mkdir()
            policy = SandboxPolicy(app_id="dev.luvatrix.closed", app_dir=app_dir, fail_closed=True)

            # Non-darwin platform fails closed even if binary exists.
            fake_exec = _create_fake_sandbox_exec(root, executable=True)
            linux_backend = MacOSSeatbeltBackend(
                sandbox_exec_path=fake_exec,
                profile_dir=profile_dir,
                platform_provider=lambda: "linux",
            )
            self.assertFalse(linux_backend.is_available())
            with self.assertRaises(SandboxUnavailableError):
                linux_backend.prepare_launch([sys.executable, "-c", "pass"], policy=policy, env={}, cwd=app_dir)
            self.assertEqual(list(profile_dir.iterdir()), [])

            # Missing sandbox-exec on darwin fails closed.
            missing_backend = MacOSSeatbeltBackend(
                sandbox_exec_path=root / "does-not-exist",
                profile_dir=profile_dir,
                platform_provider=lambda: "macos",
            )
            self.assertFalse(missing_backend.is_available())
            with self.assertRaises(SandboxUnavailableError):
                missing_backend.prepare_launch([sys.executable, "-c", "pass"], policy=policy, env={}, cwd=app_dir)

            # Non-executable sandbox-exec on darwin fails closed.
            nonexec_dir = root / "nonexec_dir"
            nonexec_dir.mkdir()
            non_exec = _create_fake_sandbox_exec(nonexec_dir, executable=False)
            non_exec_backend = MacOSSeatbeltBackend(
                sandbox_exec_path=non_exec,
                profile_dir=profile_dir,
                platform_provider=lambda: "macos",
            )
            self.assertFalse(non_exec_backend.is_available())
            with self.assertRaises(SandboxUnavailableError):
                non_exec_backend.prepare_launch([sys.executable, "-c", "pass"], policy=policy, env={}, cwd=app_dir)

            # Through ProcessSandboxLauncher, never falls back to unsandboxed.
            registry = SandboxBackendRegistry()
            registry.register(missing_backend, priority=MACOS_SEATBELT_PRIORITY)
            launcher = ProcessSandboxLauncher(registry=registry, platform="macos")
            marker = app_dir / "must_not_run.txt"
            with self.assertRaises(SandboxUnavailableError):
                launcher.launch(
                    [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"],
                    policy=policy,
                )
            self.assertFalse(marker.exists())
            self.assertEqual(list(profile_dir.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX file mode 0o600 and executable script checks")
    def test_prepare_launch_creates_0600_profile_builds_command_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "app"
            tmp_dir = root / "tmp"
            profile_dir = root / "profiles"
            for d in (app_dir, tmp_dir, profile_dir):
                d.mkdir()

            fake_exec = _create_fake_sandbox_exec(root, executable=True)
            backend = MacOSSeatbeltBackend(
                sandbox_exec_path=fake_exec,
                profile_dir=profile_dir,
                platform_provider=lambda: "macos",
            )
            self.assertTrue(backend.is_available())

            policy = SandboxPolicy(
                app_id="dev.luvatrix.profile_check",
                app_dir=app_dir,
                temp_dir=tmp_dir,
            )
            cmd = [sys.executable, "-c", "print('hello')"]
            prepared = backend.prepare_launch(cmd, policy=policy, env={"LUVATRIX_APP_ID": policy.app_id}, cwd=app_dir)

            self.assertTrue(prepared.sandboxed)
            self.assertEqual(prepared.backend_name, MACOS_SEATBELT_BACKEND_NAME)
            self.assertIsNotNone(prepared.cleanup)

            profile_path = Path(prepared.metadata["profile_path"])
            self.assertEqual(
                prepared.command,
                (str(fake_exec), "-f", str(profile_path), "--", *cmd),
            )
            self.assertTrue(profile_path.is_file())
            self.assertEqual(profile_path.parent, profile_dir.resolve())
            mode = stat.S_IMODE(profile_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

            profile_text = profile_path.read_text(encoding="utf-8")
            self.assertIn("(version 1)", profile_text)
            self.assertIn("(deny default)", profile_text)
            self.assertIn("(deny network*)", profile_text)
            expected_sha = hashlib.sha256(profile_text.encode("utf-8")).hexdigest()
            self.assertEqual(prepared.metadata["profile_sha256"], expected_sha)

            # Cleanup removes temp profile file and is idempotent.
            assert prepared.cleanup is not None
            prepared.cleanup()
            self.assertFalse(profile_path.exists())
            prepared.cleanup()

    @unittest.skipUnless(os.name == "posix", "POSIX wrapper script execution checks")
    def test_launcher_integration_runs_via_sandbox_exec_and_cleans_up_profile_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "app"
            tmp_dir = root / "tmp"
            profile_dir = root / "profiles"
            record_path = root / "invocation.json"
            for d in (app_dir, tmp_dir, profile_dir):
                d.mkdir()

            fake_exec = _create_fake_sandbox_exec(root, record_path=record_path, executable=True)
            backend = MacOSSeatbeltBackend(
                sandbox_exec_path=fake_exec,
                profile_dir=profile_dir,
                platform_provider=lambda: "macos",
            )
            registry = SandboxBackendRegistry()
            register_macos_seatbelt_backend(registry=registry, backend=backend)

            launcher = ProcessSandboxLauncher(registry=registry, platform="macos")
            policy = SandboxPolicy(
                app_id="dev.luvatrix.launch_e2e",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                fail_closed=True,
            )
            host_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "AWS_SECRET_ACCESS_KEY": "must-not-leak",
                "OPENAI_API_KEY": "must-not-leak",
            }
            code = "import json, os; print(json.dumps({'app_id': os.environ.get('LUVATRIX_APP_ID'), 'has_aws': 'AWS_SECRET_ACCESS_KEY' in os.environ, 'tmpdir': os.environ.get('TMPDIR')}))"

            with launcher.launch(
                [sys.executable, "-c", code],
                policy=policy,
                host_env=host_env,
            ) as supervised:
                self.assertEqual(supervised.backend_name, MACOS_SEATBELT_BACKEND_NAME)
                self.assertTrue(supervised.sandboxed)
                assert supervised.proc.stdout is not None
                output = supervised.proc.stdout.read().strip()
                self.assertEqual(supervised.wait(timeout=5.0), 0)
                profile_path = Path(supervised.metadata["profile_path"])
                self.assertTrue(profile_path.exists())

            # After context exit / stop(), temp SBPL profile is cleaned up.
            self.assertFalse(profile_path.exists())
            self.assertEqual(list(profile_dir.iterdir()), [])

            # Verify child env and fake sandbox-exec invocation details.
            child_data = json.loads(output)
            self.assertEqual(child_data["app_id"], "dev.luvatrix.launch_e2e")
            self.assertFalse(child_data["has_aws"])
            self.assertEqual(child_data["tmpdir"], str(tmp_dir.resolve()))

            invocation = json.loads(record_path.read_text(encoding="utf-8"))
            self.assertEqual(invocation["argv"][:3], ["-f", str(profile_path), "--"])
            self.assertEqual(invocation["argv"][3], sys.executable)
            self.assertEqual(invocation["profile_mode"], 0o600)
            self.assertIn("(deny network*)", invocation["profile_text"])

    def test_registration_helper_and_lazy_darwin_resolver(self) -> None:
        custom_registry = SandboxBackendRegistry()
        registered = register_macos_seatbelt_backend(registry=custom_registry)
        self.assertIsInstance(registered, MacOSSeatbeltBackend)
        self.assertIs(custom_registry.get(MACOS_SEATBELT_BACKEND_NAME), registered)

        # Default replace=True is idempotent.
        replaced = register_macos_seatbelt_backend(registry=custom_registry)
        self.assertIs(custom_registry.get(MACOS_SEATBELT_BACKEND_NAME), replaced)
        with self.assertRaises(ValueError):
            register_macos_seatbelt_backend(registry=custom_registry, replace=False)

        # Lazy resolver on darwin registers macos-seatbelt automatically without breaking non-darwin.
        with tempfile.TemporaryDirectory() as td:
            fake_exec = _create_fake_sandbox_exec(Path(td), executable=True)
            previous = DEFAULT_SANDBOX_REGISTRY.get(MACOS_SEATBELT_BACKEND_NAME)
            saved_lazy_platforms = set(getattr(DEFAULT_SANDBOX_REGISTRY, "_lazy_loaded_platforms", set()))
            try:
                unregister_sandbox_backend(MACOS_SEATBELT_BACKEND_NAME)
                if hasattr(DEFAULT_SANDBOX_REGISTRY, "_lazy_loaded_platforms"):
                    DEFAULT_SANDBOX_REGISTRY._lazy_loaded_platforms.discard("macos")

                with (
                    mock.patch("luvatrix_core.core.sandbox.current_platform", return_value="macos"),
                    mock.patch("luvatrix_core.core.sandbox_macos.current_platform", return_value="macos"),
                    mock.patch("luvatrix_core.core.sandbox_macos.DEFAULT_SANDBOX_EXEC_PATH", fake_exec),
                ):
                    resolved = DEFAULT_SANDBOX_REGISTRY.resolve(platform="macos", fail_closed=True)
                    self.assertIsInstance(resolved, MacOSSeatbeltBackend)
                    self.assertEqual(resolved.name, MACOS_SEATBELT_BACKEND_NAME)
            finally:
                unregister_sandbox_backend(MACOS_SEATBELT_BACKEND_NAME)
                if previous is not None:
                    DEFAULT_SANDBOX_REGISTRY.register(previous, priority=MACOS_SEATBELT_PRIORITY, replace=True)
                if hasattr(DEFAULT_SANDBOX_REGISTRY, "_lazy_loaded_platforms"):
                    DEFAULT_SANDBOX_REGISTRY._lazy_loaded_platforms.clear()
                    DEFAULT_SANDBOX_REGISTRY._lazy_loaded_platforms.update(saved_lazy_platforms)

    def test_stdlib_only_zero_eager_macos_or_torch_imports(self) -> None:
        probe = (
            "import json, sys\n"
            "import luvatrix_core.core.sandbox_macos\n"
            "forbidden = ('AppKit', 'Foundation', 'Quartz', 'Metal', 'objc', 'torch', 'luvatrix_core.platform.macos')\n"
            "loaded = [m for m in forbidden if m in sys.modules]\n"
            "print(json.dumps(loaded))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(proc.stdout.strip()), [])


@unittest.skipUnless(
    sys.platform == "darwin" and DEFAULT_SANDBOX_EXEC_PATH.is_file(),
    "requires macOS /usr/bin/sandbox-exec",
)
class MacOSRealSeatbeltEscapeTests(unittest.TestCase):
    def _runtime_read_paths(self) -> tuple[Path, ...]:
        paths = [Path(sys.prefix), Path(sys.base_prefix), Path(sys.executable).resolve().parent.parent]
        return tuple(paths)

    def test_real_seatbelt_blocks_ssh_and_outside_reads_while_allowing_app_and_tmpdir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "app"
            tmp_dir = root / "app_tmp"
            outside_dir = root / "outside_secret"
            for d in (app_dir, tmp_dir, outside_dir):
                d.mkdir()
            (app_dir / "data.txt").write_text("hello-app", encoding="utf-8")
            outside_secret = outside_dir / "secret.txt"
            outside_secret.write_text("top-secret", encoding="utf-8")

            policy = SandboxPolicy(
                app_id="dev.luvatrix.real_seatbelt_fs",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                runtime_read_paths=self._runtime_read_paths(),
                allow_network=False,
                fail_closed=True,
            )
            registry = SandboxBackendRegistry()
            register_macos_seatbelt_backend(registry=registry)
            launcher = ProcessSandboxLauncher(registry=registry)

            ssh_dir = Path.home() / ".ssh"
            probe = (
                "import json, os\n"
                "from pathlib import Path\n"
                f"app_dir = Path({str(app_dir.resolve())!r})\n"
                f"tmp_dir = Path({str(tmp_dir.resolve())!r})\n"
                f"outside = Path({str(outside_secret.resolve())!r})\n"
                f"ssh_dir = Path({str(ssh_dir)!r})\n"
                "res = {}\n"
                "res['app_read'] = (app_dir / 'data.txt').read_text(encoding='utf-8')\n"
                "(tmp_dir / 'out.txt').write_text('ok', encoding='utf-8')\n"
                "res['tmp_rw'] = (tmp_dir / 'out.txt').read_text(encoding='utf-8')\n"
                "try:\n"
                "    (app_dir / 'mutate.txt').write_text('nope', encoding='utf-8')\n"
                "    res['app_write_blocked'] = False\n"
                "except PermissionError:\n"
                "    res['app_write_blocked'] = True\n"
                "try:\n"
                "    outside.read_text(encoding='utf-8')\n"
                "    res['outside_read_blocked'] = False\n"
                "except PermissionError:\n"
                "    res['outside_read_blocked'] = True\n"
                "try:\n"
                "    os.listdir(ssh_dir)\n"
                "    res['ssh_blocked'] = False\n"
                "except (PermissionError, FileNotFoundError):\n"
                "    res['ssh_blocked'] = True\n"
                "print(json.dumps(res))\n"
            )

            with launcher.launch([sys.executable, "-c", probe], policy=policy) as supervised:
                assert supervised.proc.stdout is not None
                stdout = supervised.proc.stdout.read().strip()
                rc = supervised.wait(timeout=10.0)
                profile_path = Path(supervised.metadata["profile_path"])
            self.assertEqual(rc, 0)
            self.assertFalse(profile_path.exists())
            data = json.loads(stdout)
            self.assertEqual(data["app_read"], "hello-app")
            self.assertEqual(data["tmp_rw"], "ok")
            self.assertTrue(data["app_write_blocked"])
            self.assertTrue(data["outside_read_blocked"])
            self.assertTrue(data["ssh_blocked"])

    def test_real_seatbelt_blocks_outbound_socket_when_network_denied(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "app"
            tmp_dir = root / "app_tmp"
            app_dir.mkdir()
            tmp_dir.mkdir()

            policy = SandboxPolicy(
                app_id="dev.luvatrix.real_seatbelt_net",
                app_dir=app_dir,
                temp_dir=tmp_dir,
                runtime_read_paths=self._runtime_read_paths(),
                allow_network=False,
                fail_closed=True,
            )
            registry = SandboxBackendRegistry()
            register_macos_seatbelt_backend(registry=registry)
            launcher = ProcessSandboxLauncher(registry=registry)

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
                srv.bind(("127.0.0.1", 0))
                srv.listen(1)
                port = srv.getsockname()[1]

                probe = (
                    "import json, socket\n"
                    "try:\n"
                    f"    s = socket.create_connection(('127.0.0.1', {port}), timeout=2.0)\n"
                    "    s.close()\n"
                    "    print(json.dumps({'blocked': False}))\n"
                    "except PermissionError:\n"
                    "    print(json.dumps({'blocked': True, 'error': 'PermissionError'}))\n"
                    "except OSError as exc:\n"
                    "    print(json.dumps({'blocked': exc.errno in (1, 13), 'errno': exc.errno}))\n"
                )
                with launcher.launch([sys.executable, "-c", probe], policy=policy) as supervised:
                    assert supervised.proc.stdout is not None
                    stdout = supervised.proc.stdout.read().strip()
                    rc = supervised.wait(timeout=10.0)
                self.assertEqual(rc, 0)
                data = json.loads(stdout)
                self.assertTrue(data["blocked"], f"expected outbound socket to be blocked, got {data!r}")


if __name__ == "__main__":
    unittest.main()
