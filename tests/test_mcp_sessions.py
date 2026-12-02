"""Tests for canonical installed-app MCP session registry and explicit attach toggle."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from luvatrix_core.core.mcp_protocol import MCP_PROTOCOL_VERSION
from luvatrix_core.core.mcp_sessions import (
    MCP_ATTACH_MENU_LABEL,
    MCP_ATTACH_TOGGLE_ACTION_ID,
    InvalidMcpSessionError,
    McpAttachDisabledError,
    McpAttachMenuAction,
    McpAttachMenuHook,
    McpAttachMenuModel,
    McpAttachMenuToggleResult,
    McpSessionError,
    McpSessionNotFoundError,
    McpSessionRecord,
    McpSessionRegistry,
    build_mcp_attach_menu_model,
    default_mcp_sessions_dir,
    sanitize_session_app_id,
    validate_loopback_endpoint,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class DefaultSessionsDirTests(unittest.TestCase):
    def test_macos_default_dir(self) -> None:
        home = Path("/Users/alec")
        resolved = default_mcp_sessions_dir(platform_name="darwin", env={}, home=home)
        self.assertEqual(
            resolved,
            home / "Library" / "Application Support" / "Luvatrix" / "sessions",
        )
        self.assertEqual(
            default_mcp_sessions_dir(platform_name="macos", env={}, home=home),
            home / "Library" / "Application Support" / "Luvatrix" / "sessions",
        )

    def test_linux_xdg_state_home_and_fallback(self) -> None:
        home = Path("/home/alec")
        with_xdg = default_mcp_sessions_dir(
            platform_name="linux",
            env={"XDG_STATE_HOME": "/var/tmp/alec-state"},
            home=home,
        )
        self.assertEqual(with_xdg, Path("/var/tmp/alec-state/luvatrix/sessions"))

        without_xdg = default_mcp_sessions_dir(platform_name="linux", env={}, home=home)
        self.assertEqual(without_xdg, home / ".local" / "state" / "luvatrix" / "sessions")

        relative_xdg = default_mcp_sessions_dir(
            platform_name="linux",
            env={"XDG_STATE_HOME": "relative/state"},
            home=home,
        )
        self.assertEqual(relative_xdg, home / ".local" / "state" / "luvatrix" / "sessions")

    def test_windows_localappdata_and_fallback(self) -> None:
        home = Path("/Users/alec")
        with_local = default_mcp_sessions_dir(
            platform_name="win32",
            env={"LOCALAPPDATA": "/mock/LocalAppData"},
            home=home,
        )
        self.assertEqual(with_local, Path("/mock/LocalAppData/Luvatrix/sessions"))

        without_local = default_mcp_sessions_dir(platform_name="win32", env={}, home=home)
        self.assertEqual(without_local, home / "AppData" / "Local" / "Luvatrix" / "sessions")

    def test_env_override_takes_precedence(self) -> None:
        resolved = default_mcp_sessions_dir(
            platform_name="darwin",
            env={"LUVATRIX_MCP_SESSIONS_DIR": "/tmp/custom-sessions"},
            home=Path("/Users/alec"),
        )
        self.assertEqual(resolved, Path("/tmp/custom-sessions"))


class ValidationTests(unittest.TestCase):
    def test_sanitize_app_id_accepts_valid_identifiers(self) -> None:
        for valid in ("app1", "dev.alec.json_inspector", "examples.spotify-light", "A_B-1.2"):
            self.assertEqual(sanitize_session_app_id(valid), valid)

    def test_sanitize_app_id_rejects_traversal_slashes_and_reserved_names(self) -> None:
        invalid_ids = [
            "",
            "   ",
            ".",
            "..",
            "../escape",
            "../../etc/passwd",
            "foo/bar",
            "foo\\bar",
            ".hidden",
            "trailing.",
            "-leading",
            "trailing-",
            "a..b",
            "app\x00id",
            "app id",
            "app\nid",
            "CON",
            "NUL.app",
            "COM1",
            "a" * 129,
        ]
        for bad in invalid_ids:
            with self.subTest(app_id=bad):
                with self.assertRaises(InvalidMcpSessionError):
                    sanitize_session_app_id(bad)

    def test_validate_loopback_endpoint_accepts_loopback_http(self) -> None:
        valid_endpoints = [
            "http://127.0.0.1:8123",
            "http://127.0.0.1:8123/mcp",
            "http://localhost:9000",
            "http://localhost:9000/mcp",
            "http://LOCALHOST:45678/mcp",
        ]
        for endpoint in valid_endpoints:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(validate_loopback_endpoint(endpoint), endpoint)

    def test_validate_loopback_endpoint_rejects_non_loopback_and_malformed(self) -> None:
        bad_endpoints = [
            "",
            "   ",
            "https://127.0.0.1:8123/mcp",
            "https://localhost:8123/mcp",
            "http://example.com:8123/mcp",
            "http://192.168.1.10:8123/mcp",
            "http://10.0.0.1:8123/mcp",
            "http://0.0.0.0:8123/mcp",
            "http://127.0.0.2:8123/mcp",
            "http://127.0.0.1.evil.com:8123/mcp",
            "http://127.0.0.1@evil.com:8123/mcp",
            "http://user:pass@127.0.0.1:8123/mcp",
            "http://127.0.0.1",
            "http://localhost/mcp",
            "http://127.0.0.1:0/mcp",
            "http://127.0.0.1:65536/mcp",
            "http://127.0.0.1:abc/mcp",
            "http://127.0.0.1:8123/mcp?token=secret",
            "http://127.0.0.1:8123/mcp#frag",
            "http://127.0.0.1:8123/../secret",
            "http://127.0.0.1:8123/mcp\r\nX-Header: bad",
            "file:///tmp/mcp.sock",
            "ws://127.0.0.1:8123/mcp",
        ]
        for bad in bad_endpoints:
            with self.subTest(endpoint=bad):
                with self.assertRaises(InvalidMcpSessionError):
                    validate_loopback_endpoint(bad)

    def test_register_rejects_empty_or_whitespace_token_without_echoing_secret(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            registry = McpSessionRegistry(Path(td) / "sessions")
            for bad_token in ("", "   ", "bad token", "secret\nline", "secret\x00null"):
                with self.subTest(token=bad_token):
                    with self.assertRaises(InvalidMcpSessionError) as ctx:
                        registry.register_session(
                            "dev.alec.demo",
                            endpoint="http://127.0.0.1:8123/mcp",
                            token=bad_token,
                        )
                    if bad_token.strip():
                        self.assertNotIn("secret", str(ctx.exception))


class RegistryPersistenceAndPermissionsTests(unittest.TestCase):
    def test_atomic_write_enforces_0700_dir_and_0600_file_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sessions_dir = Path(td) / "sessions"
            registry = McpSessionRegistry(sessions_dir, pid_alive_fn=lambda _pid: True)
            fsync_calls: list[int] = []
            real_fsync = os.fsync
            real_replace = os.replace
            replace_calls: list[tuple[str, str]] = []

            def _tracking_fsync(fd: int) -> None:
                fsync_calls.append(fd)
                real_fsync(fd)

            def _tracking_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
                replace_calls.append((str(src), str(dst)))
                real_replace(src, dst)

            with (
                mock.patch("os.fsync", side_effect=_tracking_fsync),
                mock.patch("os.replace", side_effect=_tracking_replace),
            ):
                record = registry.register_session(
                    "dev.alec.inspector",
                    pid=4242,
                    endpoint="http://127.0.0.1:41001/mcp",
                    token="super-secret-bearer-token-1234",
                    capabilities=["mcp.control", "mcp.inspect"],
                )

            self.assertEqual(record.app_id, "dev.alec.inspector")
            self.assertEqual(record.pid, 4242)
            self.assertEqual(record.mode, "installed")
            self.assertFalse(record.attach_enabled)
            self.assertEqual(record.capabilities, ("mcp.control", "mcp.inspect"))
            self.assertEqual(record.protocol_version, MCP_PROTOCOL_VERSION)

            self.assertGreaterEqual(len(fsync_calls), 1)
            self.assertEqual(len(replace_calls), 1)

            session_file = registry.session_path("dev.alec.inspector")
            self.assertTrue(session_file.exists())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(sessions_dir.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(session_file.stat().st_mode), 0o600)

            # No leftover temp files.
            tmp_files = [p for p in sessions_dir.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(tmp_files, [])

            # Updating attach_enabled keeps 0o600 and atomic write.
            updated = registry.set_attach_enabled("dev.alec.inspector", True)
            self.assertTrue(updated.attach_enabled)
            self.assertIsNone(updated.token)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(session_file.stat().st_mode), 0o600)

    def test_symlink_session_file_is_rejected(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX symlink test")
        with tempfile.TemporaryDirectory() as td:
            sessions_dir = Path(td) / "sessions"
            sessions_dir.mkdir(mode=0o700)
            outside_target = Path(td) / "outside.json"
            outside_target.write_text('{"secret": true}\n', encoding="utf-8")
            link_path = sessions_dir / "dev.alec.symlinked.json"
            os.symlink(outside_target, link_path)

            registry = McpSessionRegistry(sessions_dir, pid_alive_fn=lambda _pid: True)
            with self.assertRaises(InvalidMcpSessionError):
                registry.register_session(
                    "dev.alec.symlinked",
                    endpoint="http://127.0.0.1:41002/mcp",
                    token="tok-abc",
                )
            with self.assertRaises(InvalidMcpSessionError):
                registry.get_session("dev.alec.symlinked")
            with self.assertRaises(McpSessionNotFoundError):
                registry.resolve_attachable_session("dev.alec.symlinked", prune_stale=False)
            # Outside target must remain completely untouched.
            self.assertEqual(outside_target.read_text(encoding="utf-8"), '{"secret": true}\n')


class AttachToggleAndResolutionTests(unittest.TestCase):
    def test_default_attach_disabled_blocks_resolve_until_toggled(self) -> None:
        secret_token = "lvx-secret-bearer-token-987654"
        audit_events: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory() as td:
            registry = McpSessionRegistry(
                Path(td) / "sessions",
                pid_alive_fn=lambda pid: pid == 1001,
                audit_logger=audit_events.append,
            )
            registry.register_session(
                "dev.alec.notes",
                pid=1001,
                endpoint="http://localhost:43210/mcp",
                token=secret_token,
                capabilities=["mcp.inspect"],
            )

            # Default mode="installed" => attach_enabled is False; resolve must fail closed.
            with self.assertRaises(McpAttachDisabledError) as ctx:
                registry.resolve_attachable_session("dev.alec.notes")
            self.assertNotIn(secret_token, str(ctx.exception))
            self.assertIsInstance(ctx.exception, McpSessionError)

            # Explicitly enable attachment.
            toggled_on = registry.set_attach_enabled("dev.alec.notes", True)
            self.assertTrue(toggled_on.attach_enabled)
            self.assertIsNone(toggled_on.token)

            resolved = registry.resolve_attachable_session("dev.alec.notes")
            self.assertIsInstance(resolved, McpSessionRecord)
            self.assertEqual(resolved.app_id, "dev.alec.notes")
            self.assertEqual(resolved.token, secret_token)
            self.assertEqual(resolved.endpoint, "http://localhost:43210/mcp")
            self.assertTrue(resolved.attach_enabled)

            # Even on a full record, repr/str and default to_dict scrub the token.
            self.assertNotIn(secret_token, repr(resolved))
            self.assertNotIn(secret_token, str(resolved))
            self.assertNotIn("token", resolved.to_dict())
            self.assertEqual(resolved.to_dict(include_token=True)["token"], secret_token)

            # Disable again => blocked again.
            toggled_off = registry.set_attach_enabled("dev.alec.notes", False)
            self.assertFalse(toggled_off.attach_enabled)
            with self.assertRaises(McpAttachDisabledError):
                registry.resolve_attachable_session("dev.alec.notes")

            # Audit log must never contain the bearer token.
            self.assertGreaterEqual(len(audit_events), 3)
            self.assertNotIn(secret_token, json.dumps(audit_events))

    def test_get_session_redacts_token_by_default(self) -> None:
        secret_token = "tok-never-leak-in-summary"
        with tempfile.TemporaryDirectory() as td:
            registry = McpSessionRegistry(Path(td) / "sessions", pid_alive_fn=lambda _pid: True)
            self.assertIsNone(registry.get_session("dev.alec.missing"))

            registry.register_session(
                "dev.alec.reader",
                pid=2020,
                endpoint="http://127.0.0.1:44444/mcp",
                token=secret_token,
            )

            redacted = registry.get_session("dev.alec.reader")
            self.assertIsNotNone(redacted)
            assert redacted is not None
            self.assertIsNone(redacted.token)
            self.assertNotIn(secret_token, repr(redacted))
            self.assertNotIn("token", redacted.to_dict())

            full = registry.get_session("dev.alec.reader", include_token=True)
            self.assertIsNotNone(full)
            assert full is not None
            self.assertEqual(full.token, secret_token)
            self.assertNotIn(secret_token, repr(full))

    def test_set_attach_enabled_raises_not_found_for_missing_session(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            registry = McpSessionRegistry(Path(td) / "sessions")
            with self.assertRaises(McpSessionNotFoundError):
                registry.set_attach_enabled("dev.alec.absent", True)


class StaleAndCorruptCleanupTests(unittest.TestCase):
    def test_list_sessions_prunes_dead_pids_and_corrupt_files_and_scrubs_tokens(self) -> None:
        alive_pids = {5001, 5002}
        with tempfile.TemporaryDirectory() as td:
            sessions_dir = Path(td) / "sessions"
            registry = McpSessionRegistry(sessions_dir, pid_alive_fn=lambda pid: pid in alive_pids)

            registry.register_session(
                "dev.alec.alpha",
                pid=5001,
                endpoint="http://127.0.0.1:50001/mcp",
                token="secret-alpha-token",
                attach_enabled=True,
            )
            registry.register_session(
                "dev.alec.beta",
                pid=5002,
                endpoint="http://localhost:50002/mcp",
                token="secret-beta-token",
                attach_enabled=False,
            )
            registry.register_session(
                "dev.alec.dead",
                pid=9999,
                endpoint="http://127.0.0.1:50003/mcp",
                token="secret-dead-token",
                attach_enabled=True,
            )
            corrupt_path = sessions_dir / "dev.alec.corrupt.json"
            corrupt_path.write_text("{not valid json!!! token=secret-corrupt", encoding="utf-8")

            bad_schema_path = sessions_dir / "dev.alec.badschema.json"
            bad_schema_path.write_text(
                json.dumps({"app_id": "dev.alec.badschema", "endpoint": "http://evil.com:80/mcp"}),
                encoding="utf-8",
            )

            # With prune_stale=False: only live sessions returned, stale/corrupt files remain on disk.
            no_prune = registry.list_sessions(prune_stale=False)
            self.assertEqual([s.app_id for s in no_prune], ["dev.alec.alpha", "dev.alec.beta"])
            self.assertTrue(all(s.token is None for s in no_prune))
            self.assertNotIn("secret-alpha-token", repr(no_prune))
            self.assertNotIn("secret-beta-token", repr(no_prune))
            self.assertTrue(registry.session_path("dev.alec.dead").exists())
            self.assertTrue(corrupt_path.exists())
            self.assertTrue(bad_schema_path.exists())

            # With prune_stale=True (default): dead & corrupt files are removed.
            pruned = registry.list_sessions(prune_stale=True)
            self.assertEqual([s.app_id for s in pruned], ["dev.alec.alpha", "dev.alec.beta"])
            self.assertFalse(registry.session_path("dev.alec.dead").exists())
            self.assertFalse(corrupt_path.exists())
            self.assertFalse(bad_schema_path.exists())
            self.assertTrue(registry.session_path("dev.alec.alpha").exists())
            self.assertTrue(registry.session_path("dev.alec.beta").exists())

    def test_resolve_attachable_session_prunes_dead_pid_and_corrupt_file(self) -> None:
        alive_pids: set[int] = set()
        with tempfile.TemporaryDirectory() as td:
            sessions_dir = Path(td) / "sessions"
            registry = McpSessionRegistry(sessions_dir, pid_alive_fn=lambda pid: pid in alive_pids)

            registry.register_session(
                "dev.alec.stale",
                pid=7777,
                endpoint="http://127.0.0.1:50010/mcp",
                token="secret-stale-token",
                attach_enabled=True,
            )
            with self.assertRaises(McpSessionNotFoundError) as stale_ctx:
                registry.resolve_attachable_session("dev.alec.stale")
            self.assertNotIn("secret-stale-token", str(stale_ctx.exception))
            self.assertFalse(registry.session_path("dev.alec.stale").exists())

            corrupt_file = registry.session_path("dev.alec.corrupt")
            corrupt_file.write_text('{"token": "secret-corrupt-xyz", broken', encoding="utf-8")
            with self.assertRaises(McpSessionNotFoundError) as corrupt_ctx:
                registry.resolve_attachable_session("dev.alec.corrupt")
            self.assertNotIn("secret-corrupt-xyz", str(corrupt_ctx.exception))
            self.assertFalse(corrupt_file.exists())

    def test_unregister_session_guards_against_pid_race_clobbering(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            registry = McpSessionRegistry(Path(td) / "sessions", pid_alive_fn=lambda _pid: True)
            registry.register_session(
                "dev.alec.restarted",
                pid=8002,
                endpoint="http://127.0.0.1:50020/mcp",
                token="secret-new-proc",
            )

            # Old process exiting late must NOT clobber the new process's session.
            self.assertFalse(registry.unregister_session("dev.alec.restarted", pid=8001))
            self.assertIsNotNone(registry.get_session("dev.alec.restarted"))

            # Matching PID removes the session cleanly.
            self.assertTrue(registry.unregister_session("dev.alec.restarted", pid=8002))
            self.assertIsNone(registry.get_session("dev.alec.restarted"))

            # Second unregister is a clean no-op returning False.
            self.assertFalse(registry.unregister_session("dev.alec.restarted"))


class McpAttachMenuHookTests(unittest.TestCase):
    def test_menu_model_and_hook_toggle_round_trip(self) -> None:
        secret_token = "menu-secret-token-xyz"
        changes: list[McpAttachMenuToggleResult] = []
        audit_events: list[dict[str, object]] = []

        with tempfile.TemporaryDirectory() as td:
            registry = McpSessionRegistry(
                Path(td) / "sessions",
                pid_alive_fn=lambda pid: pid == 3001,
            )

            # Before session exists -> disabled, unchecked.
            inactive_model = build_mcp_attach_menu_model("dev.alec.panel", registry)
            self.assertIsInstance(inactive_model, McpAttachMenuModel)
            self.assertFalse(inactive_model.session_active)
            self.assertFalse(inactive_model.attach_enabled)
            self.assertEqual(len(inactive_model.actions), 1)
            self.assertIsInstance(inactive_model.actions[0], McpAttachMenuAction)
            self.assertEqual(inactive_model.actions[0].label, MCP_ATTACH_MENU_LABEL)
            self.assertEqual(inactive_model.actions[0].action_id, MCP_ATTACH_TOGGLE_ACTION_ID)
            self.assertFalse(inactive_model.actions[0].enabled)
            self.assertFalse(inactive_model.actions[0].checked)

            # Register active installed session (attach_enabled defaults to False).
            registry.register_session(
                "dev.alec.panel",
                pid=3001,
                endpoint="http://127.0.0.1:51000/mcp",
                token=secret_token,
            )

            hook = McpAttachMenuHook(
                app_id="dev.alec.panel",
                registry=registry,
                on_change=changes.append,
                audit_logger=audit_events.append,
            )
            model0 = hook.build_model()
            self.assertTrue(model0.session_active)
            self.assertFalse(model0.attach_enabled)
            self.assertTrue(model0.actions[0].enabled)
            self.assertFalse(model0.actions[0].checked)
            self.assertNotIn(secret_token, json.dumps(model0.to_dict()))

            # Dispatch menu toggle -> enables agent attachment.
            res1 = hook.dispatch(MCP_ATTACH_TOGGLE_ACTION_ID)
            self.assertEqual(res1.app_id, "dev.alec.panel")
            self.assertFalse(res1.previous_enabled)
            self.assertTrue(res1.new_enabled)
            self.assertTrue(hook.build_model().actions[0].checked)
            resolved = registry.resolve_attachable_session("dev.alec.panel")
            self.assertEqual(resolved.token, secret_token)

            # Dispatch again -> disables agent attachment.
            res2 = hook.dispatch(MCP_ATTACH_TOGGLE_ACTION_ID)
            self.assertTrue(res2.previous_enabled)
            self.assertFalse(res2.new_enabled)
            self.assertFalse(hook.build_model().actions[0].checked)
            with self.assertRaises(McpAttachDisabledError):
                registry.resolve_attachable_session("dev.alec.panel")

            # Explicit set_enabled works.
            res3 = hook.set_enabled(True)
            self.assertTrue(res3.new_enabled)

            self.assertEqual(len(changes), 3)
            self.assertEqual(len(audit_events), 3)
            self.assertNotIn(secret_token, json.dumps(audit_events))

            with self.assertRaises(KeyError):
                hook.dispatch("mcp.attach.unknown")


class LazyImportIsolationTests(unittest.TestCase):
    def test_importing_mcp_sessions_is_stdlib_and_torch_free(self) -> None:
        probe = (
            "import sys\n"
            "import luvatrix_core.core.mcp_sessions\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'torch', 'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'numpy'}\n"
            "blocked = [name for name in sys.modules "
            "if name.startswith(blocked_prefixes) or name in blocked_modules]\n"
            "if blocked:\n"
            "    raise SystemExit('\\n'.join(blocked))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
