from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.core.capability_policy import (
    DEFAULT_HASH_IGNORE_NAMES,
    CapabilityGrant,
    CapabilityTier,
    CapabilityUpdateDiff,
    InvalidCapabilityError,
    ParsedCapability,
    PermissionDecision,
    PermissionStore,
    PermissionStoreError,
    PolicyCapabilityDecider,
    SymlinkEscapeError,
    canonicalize_capability,
    classify_capability,
    compute_app_content_hash,
    default_permissions_store_path,
    parse_capability,
)


class AppContentHasherTests(unittest.TestCase):
    def test_hash_is_deterministic_across_order_and_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dir_a = Path(td) / "app_a"
            dir_b = Path(td) / "app_b"
            (dir_a / "src").mkdir(parents=True)
            (dir_b / "src").mkdir(parents=True)

            (dir_a / "app.toml").write_text('app_id = "demo"\n', encoding="utf-8")
            (dir_a / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
            (dir_a / "assets.bin").write_bytes(b"\x00\x01\x02\xff")

            # Create files in reverse order in dir_b with different mtimes
            (dir_b / "assets.bin").write_bytes(b"\x00\x01\x02\xff")
            (dir_b / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
            (dir_b / "app.toml").write_text('app_id = "demo"\n', encoding="utf-8")
            os.utime(dir_b / "app.toml", (1_700_000_000, 1_700_000_000))

            hash_a = compute_app_content_hash(dir_a)
            hash_b = compute_app_content_hash(dir_b)

            self.assertEqual(len(hash_a), 64)
            self.assertTrue(all(ch in "0123456789abcdef" for ch in hash_a))
            self.assertEqual(hash_a, hash_b)

    def test_hash_changes_on_content_rename_or_structure_change(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            app_dir.mkdir()
            (app_dir / "app.toml").write_text('app_id = "demo"\n', encoding="utf-8")
            (app_dir / "a.txt").write_text("hello", encoding="utf-8")

            h_base = compute_app_content_hash(app_dir)

            # Content edit changes hash
            (app_dir / "a.txt").write_text("hello!", encoding="utf-8")
            h_edit = compute_app_content_hash(app_dir)
            self.assertNotEqual(h_base, h_edit)

            # Rename changes hash
            (app_dir / "a.txt").write_text("hello", encoding="utf-8")
            (app_dir / "a.txt").rename(app_dir / "b.txt")
            h_rename = compute_app_content_hash(app_dir)
            self.assertNotEqual(h_base, h_rename)

            # Adding an empty non-ignored directory changes hash
            (app_dir / "b.txt").rename(app_dir / "a.txt")
            (app_dir / "empty_dir").mkdir()
            h_dir = compute_app_content_hash(app_dir)
            self.assertNotEqual(h_base, h_dir)

    def test_hash_ignores_git_pycache_and_luvatrix_runtime_state(self) -> None:
        self.assertTrue({".git", "__pycache__", ".luvatrix"}.issubset(DEFAULT_HASH_IGNORE_NAMES))
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            (app_dir / "pkg").mkdir(parents=True)
            (app_dir / "app.toml").write_text('app_id = "demo"\n', encoding="utf-8")
            (app_dir / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")

            baseline = compute_app_content_hash(app_dir)

            # Populate ignored directories at root and nested levels
            (app_dir / ".git" / "objects").mkdir(parents=True)
            (app_dir / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (app_dir / "__pycache__").mkdir()
            (app_dir / "__pycache__" / "mod.cpython-314.pyc").write_bytes(b"\xde\xad\xbe\xef")
            (app_dir / "pkg" / "__pycache__").mkdir()
            (app_dir / "pkg" / "__pycache__" / "mod.cpython-314.pyc").write_bytes(b"\xca\xfe")
            (app_dir / ".luvatrix").mkdir()
            (app_dir / ".luvatrix" / "mcp-session.json").write_text('{"token":"secret"}\n', encoding="utf-8")

            self.assertEqual(compute_app_content_hash(app_dir), baseline)

    def test_hash_allows_internal_symlinks_without_cycle_hang(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            app_dir.mkdir()
            (app_dir / "target.txt").write_text("inside", encoding="utf-8")
            (app_dir / "other.txt").write_text("other", encoding="utf-8")
            os.symlink("target.txt", app_dir / "link.txt")
            os.symlink(".", app_dir / "self_dir")

            h1 = compute_app_content_hash(app_dir)
            self.assertEqual(len(h1), 64)

            # Changing internal symlink target changes hash
            (app_dir / "link.txt").unlink()
            os.symlink("other.txt", app_dir / "link.txt")
            h2 = compute_app_content_hash(app_dir)
            self.assertNotEqual(h1, h2)

    def test_hash_rejects_symlink_escapes_outside_app_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            outside = base / "secret.txt"
            outside.write_text("host-secret", encoding="utf-8")

            # 1. Absolute symlink outside root
            app_abs = base / "app_abs"
            app_abs.mkdir()
            os.symlink(str(outside), app_abs / "leak.txt")
            with self.assertRaises(SymlinkEscapeError):
                compute_app_content_hash(app_abs)

            # 2. Relative traversal symlink outside root
            app_rel = base / "app_rel"
            (app_rel / "sub").mkdir(parents=True)
            os.symlink("../../secret.txt", app_rel / "sub" / "leak.txt")
            with self.assertRaises(SymlinkEscapeError):
                compute_app_content_hash(app_rel)

            # 3. Dangling symlink pointing outside root
            app_dangling = base / "app_dangling"
            app_dangling.mkdir()
            os.symlink(str(base / "does_not_exist_outside"), app_dangling / "dangling")
            with self.assertRaises(SymlinkEscapeError):
                compute_app_content_hash(app_dangling)

            # 4. Chained symlink escaping root
            app_chain = base / "app_chain"
            app_chain.mkdir()
            os.symlink("hop2", app_chain / "hop1")
            os.symlink("../secret.txt", app_chain / "hop2")
            with self.assertRaises(SymlinkEscapeError):
                compute_app_content_hash(app_chain)

            # 5. Symlink to external directory
            outside_dir = base / "outside_dir"
            outside_dir.mkdir()
            app_dir_link = base / "app_dir_link"
            app_dir_link.mkdir()
            os.symlink(str(outside_dir), app_dir_link / "ext")
            with self.assertRaises(SymlinkEscapeError):
                compute_app_content_hash(app_dir_link)

            # 6. Prefix-confusion sibling directory (app vs app_evil)
            app_prefix = base / "app"
            app_evil = base / "app_evil"
            app_prefix.mkdir()
            app_evil.mkdir()
            (app_evil / "secret.txt").write_text("evil", encoding="utf-8")
            os.symlink(str(app_evil / "secret.txt"), app_prefix / "trick.txt")
            with self.assertRaises(SymlinkEscapeError):
                compute_app_content_hash(app_prefix)

            # Confirm SymlinkEscapeError is a ValueError subclass
            self.assertTrue(issubclass(SymlinkEscapeError, ValueError))

    def test_hash_rejects_broken_internal_symlink_missing_root_and_special_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            with self.assertRaises(FileNotFoundError):
                compute_app_content_hash(base / "missing")

            plain_file = base / "not_a_dir.txt"
            plain_file.write_text("x", encoding="utf-8")
            with self.assertRaises(NotADirectoryError):
                compute_app_content_hash(plain_file)

            app_broken = base / "app_broken"
            app_broken.mkdir()
            os.symlink("nonexistent_inside.txt", app_broken / "broken")
            with self.assertRaises(ValueError):
                compute_app_content_hash(app_broken)

            if hasattr(os, "mkfifo"):
                app_fifo = base / "app_fifo"
                app_fifo.mkdir()
                os.mkfifo(app_fifo / "pipe")
                with self.assertRaises(ValueError):
                    compute_app_content_hash(app_fifo)


class CapabilityClassifierTests(unittest.TestCase):
    def test_tier0_safe_ui_capabilities(self) -> None:
        tier0_caps = [
            "window.write",
            "window.chrome",
            "hdi.keyboard",
            "hdi.mouse",
            "hdi.trackpad",
            "hdi.touch",
            "storage.app",
        ]
        for cap in tier0_caps:
            parsed = parse_capability(cap)
            self.assertEqual(parsed.tier, CapabilityTier.TIER_0, cap)
            self.assertEqual(parsed.name, cap)
            self.assertIsNone(parsed.scope)
            self.assertTrue(parsed.known)
            self.assertEqual(classify_capability(cap), CapabilityTier.TIER_0)

    def test_tier1_desktop_hooks_sensors_and_app_secrets(self) -> None:
        tier1_caps = [
            "desktop.notifications",
            "desktop.tray",
            "desktop.shortcuts",
            "desktop.overlay",
            "desktop.clipboard.write",
            "secrets.app",
            "sensor.thermal",
            "sensor.power",
            "sensor.motion",
            "sensor.camera",
            "sensor.microphone",
            "sensor.display",
            "sensor.speaker",
            "sensor.high_precision",
            "sensor.*",
        ]
        for cap in tier1_caps:
            parsed = parse_capability(cap)
            self.assertEqual(parsed.tier, CapabilityTier.TIER_1, cap)
            self.assertTrue(parsed.known)
            self.assertIsNone(parsed.scope)

    def test_tier2_scoped_fs_network_mcp_ai_and_clipboard_read(self) -> None:
        p_fs_read = parse_capability("fs.read:~/Documents/notes/")
        self.assertEqual(p_fs_read.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_fs_read.name, "fs.read")
        self.assertEqual(p_fs_read.scope, "~/Documents/notes")
        self.assertEqual(p_fs_read.canonical, "fs.read:~/Documents/notes")

        p_fs_spaces = parse_capability("fs.write:/Users/alec/My Projects/app")
        self.assertEqual(p_fs_spaces.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_fs_spaces.scope, "/Users/alec/My Projects/app")

        p_net = parse_capability("network.hosts:API.GitHub.COM")
        self.assertEqual(p_net.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_net.name, "network.hosts")
        self.assertEqual(p_net.scope, "api.github.com")
        self.assertEqual(p_net.canonical, "network.hosts:api.github.com")

        p_net_sub = parse_capability("network.hosts:*.Example.ORG")
        self.assertEqual(p_net_sub.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_net_sub.scope, "*.example.org")

        p_net_port = parse_capability("network.hosts:localhost:11434")
        self.assertEqual(p_net_port.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_net_port.scope, "localhost:11434")

        p_mcp = parse_capability("mcp.client:github")
        self.assertEqual(p_mcp.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_mcp.name, "mcp.client")
        self.assertEqual(p_mcp.scope, "github")

        p_mcp_tool = parse_capability("mcp.client:github:create_issue")
        self.assertEqual(p_mcp_tool.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_mcp_tool.scope, "github:create_issue")

        p_ai = parse_capability("ai.sample")
        self.assertEqual(p_ai.tier, CapabilityTier.TIER_2)
        self.assertIsNone(p_ai.scope)

        p_ai_scoped = parse_capability("ai.sample:ollama")
        self.assertEqual(p_ai_scoped.tier, CapabilityTier.TIER_2)
        self.assertEqual(p_ai_scoped.scope, "ollama")

        p_clip = parse_capability("desktop.clipboard.read")
        self.assertEqual(p_clip.tier, CapabilityTier.TIER_2)

    def test_tier3_unrestricted_host_and_fail_closed_unknown(self) -> None:
        for cap in ("host.fs.full", "host.process.exec", "host.pty", "network.any"):
            parsed = parse_capability(cap)
            self.assertEqual(parsed.tier, CapabilityTier.TIER_3, cap)
            self.assertTrue(parsed.known)

        # Root path fs scopes (including double-slash POSIX forms) escalate to Tier 3
        self.assertEqual(classify_capability("fs.read:/"), CapabilityTier.TIER_3)
        self.assertEqual(classify_capability("fs.write:/"), CapabilityTier.TIER_3)
        self.assertEqual(classify_capability("fs.read://"), CapabilityTier.TIER_3)
        self.assertEqual(parse_capability("fs.read://").canonical, "fs.read:/")
        self.assertEqual(parse_capability("fs.read://tmp/work").canonical, "fs.read:/tmp/work")

        # Unknown capabilities fail closed to Tier 3 with known=False
        unknown = parse_capability("vendor.experimental.feature")
        self.assertEqual(unknown.tier, CapabilityTier.TIER_3)
        self.assertFalse(unknown.known)

    def test_invalid_capabilities_and_scopes_rejected(self) -> None:
        invalid_cases = [
            "",
            "   ",
            "window.write\n",
            "window.write:unexpected",
            "storage.app:scoped",
            "host.pty:sub",
            "fs.read",
            "fs.read:",
            "fs.read:   ",
            "fs.read:*",
            "fs.read:~/docs/../.ssh",
            "fs.write:../escape",
            "fs.read:/tmp/a\x00b",
            "network.hosts",
            "network.hosts:",
            "network.hosts:*",
            "network.hosts:https://api.github.com",
            "network.hosts:api.github.com/repos",
            "network.hosts:localhost:99999",
            "network.hosts:bad host",
            "mcp.client",
            "mcp.client:",
            "mcp.client:*",
            "mcp.client:bad server",
            "mcp.client:github:",
            "ai.sample:",
        ]
        for raw in invalid_cases:
            with self.subTest(raw=raw):
                with self.assertRaises(InvalidCapabilityError):
                    parse_capability(raw)
        self.assertTrue(issubclass(InvalidCapabilityError, ValueError))
        self.assertEqual(canonicalize_capability("network.hosts:EXAMPLE.COM"), "network.hosts:example.com")


class PermissionStoreTests(unittest.TestCase):
    def test_grant_deny_atomic_persistence_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store_path = Path(td) / "nested" / "permissions.json"
            store = PermissionStore(store_path)

            self.assertEqual(
                store.get_decision("dev.alec.notes", "hash_v1", "window.write"),
                PermissionDecision.UNDECIDED,
            )

            grant = store.grant("dev.alec.notes", "hash_v1", "network.hosts:API.GitHub.COM", source="user")
            self.assertIsInstance(grant, CapabilityGrant)
            self.assertEqual(grant.capability, "network.hosts:api.github.com")
            self.assertEqual(grant.decision, PermissionDecision.GRANTED)
            self.assertEqual(grant.tier, CapabilityTier.TIER_2)

            store.deny("dev.alec.notes", "hash_v1", "desktop.notifications", source="user", reason="quiet")

            # Verify file mode is owner-only 0600 and no temp files remain
            mode = stat.S_IMODE(store_path.stat().st_mode)
            self.assertEqual(mode, 0o600)
            leftovers = [p for p in store_path.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            # Reload in a brand new PermissionStore instance
            reloaded = PermissionStore(store_path)
            self.assertEqual(
                reloaded.get_decision("dev.alec.notes", "hash_v1", "network.hosts:api.github.com"),
                PermissionDecision.GRANTED,
            )
            self.assertEqual(
                reloaded.get_decision("dev.alec.notes", "hash_v1", "desktop.notifications"),
                PermissionDecision.DENIED,
            )
            # Isolated by content_hash and app_id
            self.assertEqual(
                reloaded.get_decision("dev.alec.notes", "hash_v2", "network.hosts:api.github.com"),
                PermissionDecision.UNDECIDED,
            )
            self.assertEqual(
                reloaded.get_decision("dev.alec.other", "hash_v1", "network.hosts:api.github.com"),
                PermissionDecision.UNDECIDED,
            )
            self.assertEqual(reloaded.latest_content_hash("dev.alec.notes"), "hash_v1")
            self.assertEqual(reloaded.list_apps(), ["dev.alec.notes"])

    def test_revoke_single_capability_all_hashes_and_full_app(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store_path = Path(td) / "permissions.json"
            store = PermissionStore(store_path)
            store.grant("app.one", "h1", "window.write")
            store.grant("app.one", "h1", "ai.sample")
            store.grant("app.one", "h2", "ai.sample")
            store.grant("app.two", "h1", "window.write")

            # Revoke single capability on specific hash
            removed = store.revoke("app.one", "window.write", content_hash="h1")
            self.assertEqual(removed, 1)
            self.assertEqual(store.get_decision("app.one", "h1", "window.write"), PermissionDecision.UNDECIDED)
            self.assertEqual(store.get_decision("app.one", "h1", "ai.sample"), PermissionDecision.GRANTED)

            # Revoke capability across all hashes of app.one
            removed_all_hashes = store.revoke("app.one", "ai.sample")
            self.assertEqual(removed_all_hashes, 2)
            self.assertEqual(store.get_decision("app.one", "h1", "ai.sample"), PermissionDecision.UNDECIDED)
            self.assertEqual(store.get_decision("app.one", "h2", "ai.sample"), PermissionDecision.UNDECIDED)

            # Reload confirms revocations persisted and app.two untouched
            reloaded = PermissionStore(store_path)
            self.assertEqual(reloaded.get_decision("app.two", "h1", "window.write"), PermissionDecision.GRANTED)

            # Full app revoke
            self.assertEqual(reloaded.revoke("app.two"), 1)
            self.assertEqual(reloaded.list_apps(), [])

    def test_atomic_write_failure_preserves_existing_store_and_cleans_temp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store_path = Path(td) / "permissions.json"
            store = PermissionStore(store_path)
            store.grant("app.safe", "h1", "window.write")
            before_bytes = store_path.read_bytes()

            with mock.patch("luvatrix_core.core.capability_policy.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    store.grant("app.safe", "h1", "ai.sample")

            # Existing file untouched and no stray temp file
            self.assertEqual(store_path.read_bytes(), before_bytes)
            leftovers = [p for p in store_path.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            # Reloading recovers intact pre-failure state
            reloaded = PermissionStore(store_path)
            self.assertEqual(reloaded.get_decision("app.safe", "h1", "window.write"), PermissionDecision.GRANTED)
            self.assertEqual(reloaded.get_decision("app.safe", "h1", "ai.sample"), PermissionDecision.UNDECIDED)

    def test_corrupted_store_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store_path = Path(td) / "permissions.json"
            store_path.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(PermissionStoreError):
                PermissionStore(store_path)

            store_path.write_text(json.dumps({"schema_version": 999, "records": {}}), encoding="utf-8")
            with self.assertRaises(PermissionStoreError):
                PermissionStore(store_path)

            # Boolean tier or invalid capability inside persisted JSON must raise PermissionStoreError
            store_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "records": {
                            "app": {
                                "latest_content_hash": "h1",
                                "hashes": {
                                    "h1": {
                                        "app_id": "app",
                                        "content_hash": "h1",
                                        "updated_at_ns": 1,
                                        "grants": {
                                            "window.write": {
                                                "decision": "granted",
                                                "tier": True,
                                                "updated_at_ns": 1,
                                                "source": "user",
                                            }
                                        },
                                    }
                                },
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PermissionStoreError):
                PermissionStore(store_path)

            store_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "records": {
                            "app": {
                                "latest_content_hash": "h1",
                                "hashes": {
                                    "h1": {
                                        "app_id": "app",
                                        "content_hash": "h1",
                                        "updated_at_ns": 1,
                                        "grants": {
                                            "fs.read:": {
                                                "decision": "granted",
                                                "tier": 2,
                                                "updated_at_ns": 1,
                                                "source": "user",
                                            }
                                        },
                                    }
                                },
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PermissionStoreError):
                PermissionStore(store_path)

    def test_update_diff_carries_over_unchanged_grants_and_denials(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = PermissionStore(Path(td) / "permissions.json")
            store.grant("dev.alec.app", "hash_v1", "window.write")
            store.grant("dev.alec.app", "hash_v1", "desktop.notifications")
            store.grant("dev.alec.app", "hash_v1", "fs.read:~/Documents/notes")
            store.deny("dev.alec.app", "hash_v1", "desktop.tray")

            requested = [
                "window.write",
                "desktop.notifications",
                "fs.read:~/Documents/notes",
                "desktop.tray",
            ]
            diff = store.apply_update("dev.alec.app", "hash_v2", requested)
            self.assertIsInstance(diff, CapabilityUpdateDiff)
            self.assertFalse(diff.requires_reconsent)
            self.assertEqual(
                diff.carried_over_grants,
                ("desktop.notifications", "fs.read:~/Documents/notes", "window.write"),
            )
            self.assertEqual(diff.carried_over_denials, ("desktop.tray",))
            self.assertEqual(diff.added, ())
            self.assertEqual(diff.escalated, ())
            self.assertEqual(diff.removed, ())
            self.assertFalse(diff.tier_increased)

            # New hash now has carried-over grants and denials persisted
            reloaded = PermissionStore(Path(td) / "permissions.json")
            self.assertEqual(reloaded.latest_content_hash("dev.alec.app"), "hash_v2")
            self.assertEqual(
                reloaded.get_decision("dev.alec.app", "hash_v2", "fs.read:~/Documents/notes"),
                PermissionDecision.GRANTED,
            )
            self.assertEqual(
                reloaded.get_decision("dev.alec.app", "hash_v2", "desktop.tray"),
                PermissionDecision.DENIED,
            )

    def test_update_diff_flags_new_capabilities_scope_expansion_and_tier3_reverification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = PermissionStore(Path(td) / "permissions.json")
            store.grant("dev.alec.app", "hash_v1", "window.write")
            store.grant("dev.alec.app", "hash_v1", "fs.read:~/Documents/notes")
            store.grant("dev.alec.app", "hash_v1", "host.process.exec")

            requested = [
                "window.write",
                "fs.read:~/Documents",  # Expanded scope!
                "network.hosts:api.openai.com",  # Newly added!
                "host.process.exec",  # Tier 3 requires re-verification on hash change!
            ]
            diff = store.apply_update(
                "dev.alec.app",
                "hash_v2",
                requested,
                prune_previous_hash=True,
            )

            self.assertTrue(diff.requires_reconsent)
            self.assertEqual(diff.carried_over_grants, ("window.write",))
            self.assertEqual(diff.removed, ("fs.read:~/Documents/notes",))
            self.assertEqual(diff.added, ("fs.read:~/Documents", "network.hosts:api.openai.com"))
            self.assertEqual(diff.reverify_required, ("host.process.exec",))
            self.assertEqual(
                diff.escalated,
                ("fs.read:~/Documents", "host.process.exec", "network.hosts:api.openai.com"),
            )

            # Unapproved escalated capabilities remain UNDECIDED under hash_v2
            self.assertEqual(store.get_decision("dev.alec.app", "hash_v2", "window.write"), PermissionDecision.GRANTED)
            self.assertEqual(store.get_decision("dev.alec.app", "hash_v2", "fs.read:~/Documents"), PermissionDecision.UNDECIDED)
            self.assertEqual(store.get_decision("dev.alec.app", "hash_v2", "host.process.exec"), PermissionDecision.UNDECIDED)
            # Pruned previous hash
            self.assertEqual(store.get_decision("dev.alec.app", "hash_v1", "window.write"), PermissionDecision.UNDECIDED)

    def test_update_diff_tier_increase_and_local_tier3_carryover_option(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = PermissionStore(Path(td) / "permissions.json")
            store.grant("dev.alec.tool", "h1", "window.write")
            diff_up = store.diff_capabilities("dev.alec.tool", "h2", ["window.write", "ai.sample"])
            self.assertEqual(diff_up.previous_max_tier, CapabilityTier.TIER_0)
            self.assertEqual(diff_up.new_max_tier, CapabilityTier.TIER_2)
            self.assertTrue(diff_up.tier_increased)

            # Trusted local app can opt out of Tier 3 hash-change re-verification
            store.grant("dev.alec.local", "h1", "host.pty")
            diff_local = store.diff_capabilities(
                "dev.alec.local",
                "h2",
                ["host.pty"],
                reverify_tier3=False,
            )
            self.assertFalse(diff_local.requires_reconsent)
            self.assertEqual(diff_local.carried_over_grants, ("host.pty",))
            self.assertEqual(diff_local.reverify_required, ())

    def test_default_permissions_store_path_returns_permissions_json(self) -> None:
        path = default_permissions_store_path()
        self.assertEqual(path.name, "permissions.json")


class PolicyCapabilityDeciderTests(unittest.TestCase):
    def test_decider_auto_grants_tier0_and_fails_closed_for_higher_tiers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = PermissionStore(Path(td) / "permissions.json")
            audit_sink = JsonlAuditSink(Path(td) / "audit.jsonl")

            decider = PolicyCapabilityDecider(
                app_id="dev.alec.demo",
                content_hash="h1",
                store=store,
                audit_logger=audit_sink.log,
            )

            self.assertTrue(decider("window.write"))
            self.assertFalse(decider("desktop.notifications"))
            self.assertFalse(decider("fs.read:~/Documents"))
            self.assertFalse(decider("host.process.exec"))

            # Tier 0 persisted as granted
            self.assertEqual(store.get_decision("dev.alec.demo", "h1", "window.write"), PermissionDecision.GRANTED)
            # Audit log captured all 4 decisions
            summary = audit_sink.summarize()
            self.assertEqual(summary["total"], 4)
            self.assertEqual(summary["by_action"]["policy_granted"], 1)
            self.assertEqual(summary["by_action"]["policy_denied"], 3)

    def test_decider_uses_prompt_callback_persists_and_respects_stored_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = PermissionStore(Path(td) / "permissions.json")
            sqlite_sink = SQLiteAuditSink(Path(td) / "audit.db")
            prompted: list[ParsedCapability] = []

            def prompt(parsed: ParsedCapability) -> bool:
                prompted.append(parsed)
                return parsed.tier <= CapabilityTier.TIER_2

            try:
                decider = PolicyCapabilityDecider(
                    app_id="dev.alec.demo",
                    content_hash="h1",
                    store=store,
                    prompt_callback=prompt,
                    audit_logger=sqlite_sink.log,
                )

                self.assertTrue(decider("network.hosts:api.github.com"))
                self.assertFalse(decider("host.pty"))
                self.assertEqual(len(prompted), 2)

                # Subsequent calls reuse stored decisions without re-prompting
                self.assertTrue(decider("network.hosts:API.GITHUB.COM"))
                self.assertFalse(decider("host.pty"))
                self.assertEqual(len(prompted), 2)

                self.assertEqual(sqlite_sink.summarize()["total"], 4)
            finally:
                sqlite_sink.close()

    def test_decider_deny_all_overrides_even_tier0_and_stored_grants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = PermissionStore(Path(td) / "permissions.json")
            store.grant("dev.alec.demo", "h1", "window.write")
            store.grant("dev.alec.demo", "h1", "ai.sample")

            decider = PolicyCapabilityDecider(
                app_id="dev.alec.demo",
                content_hash="h1",
                store=store,
                deny_all=True,
            )

            self.assertFalse(decider("window.write"))
            self.assertFalse(decider("ai.sample"))


if __name__ == "__main__":
    unittest.main()
