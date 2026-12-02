from __future__ import annotations

from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import main as cli_main
from luvatrix_core.cli.registry import get_default_cli_registry, reset_default_cli_registry
from luvatrix_core.core.audit import JsonlAuditSink, SQLiteAuditSink
from luvatrix_core.core.capability_policy import (
    CapabilityTier,
    PermissionDecision,
    PermissionStore,
    PermissionsMenuAction,
    PermissionsMenuHook,
    PermissionsMenuModel,
    PermissionsMenuToggleResult,
    PolicyCapabilityDecider,
    PolicyFileError,
    build_permissions_menu_model,
    build_runtime_capability_decider,
    compute_app_content_hash,
    load_capability_policy_file,
)


REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_test_app(
    app_dir: Path,
    *,
    app_id: str = "test.policy.app",
    required_capabilities: list[str] | None = None,
    optional_capabilities: list[str] | None = None,
    app_main_source: str | None = None,
) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    req = required_capabilities if required_capabilities is not None else ["window.write"]
    opt = optional_capabilities if optional_capabilities is not None else []
    toml_lines = [
        f'app_id = "{app_id}"',
        'protocol_version = "3"',
        'entrypoint = "app_main:create"',
        f"required_capabilities = {json.dumps(req)}",
        f"optional_capabilities = {json.dumps(opt)}",
        "",
        "[render]",
        'preferred = "matrix"',
        'fallbacks = ["matrix"]',
        "",
    ]
    (app_dir / "app.toml").write_text("\n".join(toml_lines), encoding="utf-8")
    source = app_main_source or (
        "class _App:\n"
        "    def init(self, ctx):\n"
        "        pass\n"
        "    def loop(self, ctx, dt):\n"
        "        pass\n"
        "    def stop(self, ctx):\n"
        "        pass\n"
        "def create():\n"
        "    return _App()\n"
    )
    (app_dir / "app_main.py").write_text(source, encoding="utf-8")
    return app_dir


def _run_cli_subprocess(*args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(**__import__("os").environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


class PolicyFileLoadingTests(unittest.TestCase):
    def test_load_json_and_toml_policy_files_and_app_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            json_path = Path(td) / "policy.json"
            json_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "auto_grant_tier0": True,
                        "grant": ["desktop.notifications", "network.hosts:API.GitHub.COM"],
                        "deny": ["sensor.camera"],
                        "apps": {
                            "dev.alec.demo": {
                                "grant": ["sensor.camera", "ai.sample"],
                                "deny": ["desktop.notifications"],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            cfg = load_capability_policy_file(json_path)
            other = cfg.resolve_for_app("dev.alec.other")
            self.assertTrue(other.auto_grant_tier0)
            self.assertFalse(other.deny_all)
            self.assertIn("desktop.notifications", other.grant)
            self.assertIn("network.hosts:api.github.com", other.grant)
            self.assertIn("sensor.camera", other.deny)

            demo = cfg.resolve_for_app("dev.alec.demo")
            self.assertIn("sensor.camera", demo.grant)
            self.assertIn("ai.sample", demo.grant)
            self.assertIn("desktop.notifications", demo.deny)
            self.assertNotIn("desktop.notifications", demo.grant)

            toml_path = Path(td) / "policy.toml"
            toml_path.write_text(
                'auto_grant_tier0 = false\n'
                'grant = ["window.write"]\n'
                'deny = ["window.write", "host.pty"]\n',
                encoding="utf-8",
            )
            toml_cfg = load_capability_policy_file(toml_path)
            resolved = toml_cfg.resolve_for_app("any.app")
            # Deny beats grant at the same precedence level (fail closed).
            self.assertFalse(resolved.auto_grant_tier0)
            self.assertIn("window.write", resolved.deny)
            self.assertNotIn("window.write", resolved.grant)

    def test_malformed_or_unknown_key_policy_file_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad_json = Path(td) / "bad.json"
            bad_json.write_text("{broken", encoding="utf-8")
            with self.assertRaises(PolicyFileError):
                load_capability_policy_file(bad_json)

            unknown_key = Path(td) / "typo.json"
            unknown_key.write_text(json.dumps({"grants": ["window.write"]}), encoding="utf-8")
            with self.assertRaises(PolicyFileError):
                load_capability_policy_file(unknown_key)

            bad_cap = Path(td) / "bad_cap.json"
            bad_cap.write_text(json.dumps({"grant": ["fs.read:../escape"]}), encoding="utf-8")
            with self.assertRaises(PolicyFileError):
                load_capability_policy_file(bad_cap)

            with self.assertRaises(PolicyFileError):
                load_capability_policy_file(Path(td) / "missing.json")


class RuntimeCapabilityCliWiringTests(unittest.TestCase):
    def test_run_app_wires_policy_capability_decider_instead_of_lambda(self) -> None:
        captured: dict[str, object] = {}

        class _FakeRuntime:
            def __init__(self, **kwargs) -> None:
                captured.update(kwargs)

            def run_app(self, app_dir, **kwargs):
                return types.SimpleNamespace(
                    ticks_run=1,
                    frames_presented=0,
                    stopped_by_target_close=False,
                    stopped_by_energy_safety=False,
                )

        with tempfile.TemporaryDirectory() as td:
            app_dir = _write_test_app(Path(td) / "app", app_id="test.wired.decider")
            expected_hash = compute_app_content_hash(app_dir)
            store_path = Path(td) / "permissions.json"
            with (
                patch.object(
                    sys,
                    "argv",
                    [
                        "luvatrix",
                        "run-app",
                        str(app_dir),
                        "--render",
                        "headless",
                        "--ticks",
                        "1",
                        "--permissions-store",
                        str(store_path),
                    ],
                ),
                patch("main.validate_app_install"),
                patch("main.UnifiedRuntime", _FakeRuntime),
            ):
                cli_main.main()

        decider = captured.get("capability_decider")
        self.assertIsInstance(decider, PolicyCapabilityDecider)
        assert isinstance(decider, PolicyCapabilityDecider)
        self.assertEqual(decider.app_id, "test.wired.decider")
        self.assertEqual(decider.content_hash, expected_hash)

    def test_denied_required_capability_fails_fast_and_records_audit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = _write_test_app(
                root / "app",
                app_id="test.denied.required",
                required_capabilities=["window.write", "desktop.notifications"],
            )
            store_path = root / "permissions.json"
            db_path = root / "audit.db"
            jsonl_path = root / "audit.jsonl"

            proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--audit-sqlite",
                str(db_path),
                "--audit-jsonl",
                str(jsonl_path),
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("desktop.notifications", proc.stderr + proc.stdout)

            jsonl_rows = [
                json.loads(line)
                for line in jsonl_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            with closing(sqlite3.connect(db_path)) as conn:
                db_rows = [
                    json.loads(row[0])
                    for row in conn.execute("SELECT payload_json FROM audit_events ORDER BY id ASC").fetchall()
                ]
            self.assertEqual(db_rows, jsonl_rows)
            self.assertTrue(
                any(
                    r.get("actor") == "capability_policy"
                    and r.get("action") == "policy_denied"
                    and r.get("capability") == "desktop.notifications"
                    for r in jsonl_rows
                ),
                msg=f"expected policy_denied for desktop.notifications in {jsonl_rows}",
            )
            self.assertTrue(
                any(
                    r.get("actor") == "app_runtime"
                    and r.get("action") == "denied_required"
                    and r.get("capability") == "desktop.notifications"
                    for r in jsonl_rows
                ),
                msg=f"expected denied_required in {jsonl_rows}",
            )

    def test_denied_optional_capability_runs_and_returns_denied_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "probe.json"
            app_source = (
                "import json\n"
                "from pathlib import Path\n"
                f"MARKER = Path({str(marker)!r})\n"
                "class _App:\n"
                "    def init(self, ctx):\n"
                "        sample = ctx.read_sensor('thermal.temperature')\n"
                "        MARKER.write_text(json.dumps({\n"
                "            'has_window': ctx.has_capability('window.write'),\n"
                "            'has_sensor': ctx.has_capability('sensor.thermal'),\n"
                "            'sensor_status': sample.status,\n"
                "            'sensor_value': sample.value,\n"
                "        }), encoding='utf-8')\n"
                "    def loop(self, ctx, dt):\n"
                "        pass\n"
                "    def stop(self, ctx):\n"
                "        pass\n"
                "def create():\n"
                "    return _App()\n"
            )
            app_dir = _write_test_app(
                root / "app",
                app_id="test.denied.optional",
                required_capabilities=["window.write"],
                optional_capabilities=["sensor.thermal"],
                app_main_source=app_source,
            )
            store_path = root / "permissions.json"
            jsonl_path = root / "audit.jsonl"

            proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--audit-jsonl",
                str(jsonl_path),
            )
            self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
            probe = json.loads(marker.read_text(encoding="utf-8"))
            self.assertTrue(probe["has_window"])
            self.assertFalse(probe["has_sensor"])
            self.assertEqual(probe["sensor_status"], "DENIED")
            self.assertIsNone(probe["sensor_value"])

            rows = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertTrue(
                any(
                    r.get("actor") == "capability_policy"
                    and r.get("action") == "policy_denied"
                    and r.get("capability") == "sensor.thermal"
                    for r in rows
                )
            )
            self.assertTrue(
                any(
                    r.get("actor") == "app_runtime"
                    and r.get("action") == "denied_optional"
                    and r.get("capability") == "sensor.thermal"
                    for r in rows
                )
            )

    def test_run_app_deny_all_overrides_tier0_and_stored_grants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = _write_test_app(root / "app", app_id="test.deny.all", required_capabilities=["window.write"])
            store_path = root / "permissions.json"
            jsonl_path = root / "audit.jsonl"
            content_hash = compute_app_content_hash(app_dir)
            PermissionStore(store_path).grant("test.deny.all", content_hash, "window.write")

            proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--deny-all",
                "--audit-jsonl",
                str(jsonl_path),
            )
            self.assertNotEqual(proc.returncode, 0)
            rows = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertTrue(
                any(
                    r.get("actor") == "capability_policy"
                    and r.get("action") == "policy_denied"
                    and r.get("capability") == "window.write"
                    and r.get("source") == "deny_all"
                    for r in rows
                ),
                msg=f"expected deny_all audit entry in {rows}",
            )

    def test_run_app_policy_file_allows_required_tier1_without_mutating_store(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = _write_test_app(
                root / "app",
                app_id="test.policy.file",
                required_capabilities=["window.write", "desktop.notifications"],
            )
            store_path = root / "permissions.json"
            policy_path = root / "ci_policy.json"
            jsonl_path = root / "audit.jsonl"
            policy_path.write_text(
                json.dumps(
                    {
                        "grant": ["desktop.notifications"],
                    }
                ),
                encoding="utf-8",
            )

            proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--policy-file",
                str(policy_path),
                "--audit-jsonl",
                str(jsonl_path),
            )
            self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
            # Ephemeral CI policy file must not mutate persistent permissions.json
            self.assertFalse(store_path.exists())
            rows = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertTrue(
                any(
                    r.get("actor") == "capability_policy"
                    and r.get("action") == "policy_granted"
                    and r.get("capability") == "desktop.notifications"
                    and r.get("source") == "policy_file"
                    for r in rows
                )
            )

            # TOML policy file explicitly denying Tier 0 window.write fails fast
            deny_toml = root / "deny.toml"
            deny_toml.write_text('deny = ["window.write"]\n', encoding="utf-8")
            deny_proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--policy-file",
                str(deny_toml),
            )
            self.assertNotEqual(deny_proc.returncode, 0)
            self.assertIn("window.write", deny_proc.stderr + deny_proc.stdout)

    def test_run_app_cli_grant_flag_and_deny_all_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = _write_test_app(
                root / "app",
                app_id="test.cli.grant",
                required_capabilities=["window.write", "desktop.notifications"],
            )
            store_path = root / "permissions.json"

            ok_proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--grant",
                "desktop.notifications",
            )
            self.assertEqual(ok_proc.returncode, 0, msg=f"stdout={ok_proc.stdout}\nstderr={ok_proc.stderr}")

            # --deny-all always overrides --grant
            blocked_proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--grant",
                "desktop.notifications",
                "--deny-all",
            )
            self.assertNotEqual(blocked_proc.returncode, 0)

    def test_unchanged_scope_grant_persists_across_hash_update_and_escalation_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = _write_test_app(
                root / "app",
                app_id="test.carryover.app",
                required_capabilities=["window.write", "desktop.notifications", "fs.read:~/Documents/notes"],
            )
            store_path = root / "permissions.json"

            # Grant v1 via permissions CLI
            grant_proc = _run_cli_subprocess(
                "permissions",
                "grant",
                "test.carryover.app",
                "desktop.notifications",
                "fs.read:~/Documents/notes",
                "--app-dir",
                str(app_dir),
                "--store",
                str(store_path),
            )
            self.assertEqual(grant_proc.returncode, 0, msg=grant_proc.stderr)
            hash_v1 = compute_app_content_hash(app_dir)

            # Mutate app code WITHOUT changing declared capability scope -> hash_v2
            (app_dir / "app_main.py").write_text(
                (app_dir / "app_main.py").read_text(encoding="utf-8") + "\n# harmless self-update\n",
                encoding="utf-8",
            )
            hash_v2 = compute_app_content_hash(app_dir)
            self.assertNotEqual(hash_v1, hash_v2)

            run_v2 = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
            )
            self.assertEqual(run_v2.returncode, 0, msg=f"stdout={run_v2.stdout}\nstderr={run_v2.stderr}")
            reloaded = PermissionStore(store_path)
            self.assertEqual(reloaded.latest_content_hash("test.carryover.app"), hash_v2)
            self.assertEqual(
                reloaded.get_decision("test.carryover.app", hash_v2, "fs.read:~/Documents/notes"),
                PermissionDecision.GRANTED,
            )

            # Now expand scope: fs.read:~/Documents/notes -> fs.read:~/Documents (hash_v3)
            _write_test_app(
                app_dir,
                app_id="test.carryover.app",
                required_capabilities=["window.write", "desktop.notifications", "fs.read:~/Documents"],
            )
            run_v3 = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
            )
            self.assertNotEqual(run_v3.returncode, 0)
            self.assertIn("fs.read:~/Documents", run_v3.stderr + run_v3.stdout)


class PermissionsCliPluginTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_default_cli_registry()

    def test_permissions_command_auto_discovered_by_default_registry(self) -> None:
        reset_default_cli_registry()
        registry = get_default_cli_registry()
        self.assertTrue(registry.has("permissions"))

    def test_permissions_list_show_grant_revoke_reset_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = _write_test_app(root / "demo", app_id="dev.alec.demo")
            store_path = root / "permissions.json"
            audit_jsonl = root / "cli_audit.jsonl"

            # 1. Empty list
            r_empty = _run_cli_subprocess("permissions", "list", "--store", str(store_path), "--json")
            self.assertEqual(r_empty.returncode, 0, msg=r_empty.stderr)
            self.assertEqual(json.loads(r_empty.stdout)["apps"], [])

            # 2. Grant capabilities using --app-dir
            r_grant = _run_cli_subprocess(
                "permissions",
                "grant",
                "dev.alec.demo",
                "desktop.notifications",
                "network.hosts:API.GitHub.COM",
                "--app-dir",
                str(app_dir),
                "--store",
                str(store_path),
                "--audit-jsonl",
                str(audit_jsonl),
                "--json",
            )
            self.assertEqual(r_grant.returncode, 0, msg=r_grant.stderr)
            grant_payload = json.loads(r_grant.stdout)
            self.assertEqual(grant_payload["app_id"], "dev.alec.demo")
            self.assertEqual(
                sorted(g["capability"] for g in grant_payload["grants"]),
                ["desktop.notifications", "network.hosts:api.github.com"],
            )

            # 3. List shows app
            r_list = _run_cli_subprocess("permissions", "list", "--store", str(store_path), "--json")
            self.assertEqual(r_list.returncode, 0, msg=r_list.stderr)
            apps = json.loads(r_list.stdout)["apps"]
            self.assertEqual(len(apps), 1)
            self.assertEqual(apps[0]["app_id"], "dev.alec.demo")
            self.assertEqual(apps[0]["granted"], 2)

            # 4. Show displays grants for app
            r_show = _run_cli_subprocess("permissions", "show", "dev.alec.demo", "--store", str(store_path), "--json")
            self.assertEqual(r_show.returncode, 0, msg=r_show.stderr)
            show_payload = json.loads(r_show.stdout)
            self.assertEqual(show_payload["app_id"], "dev.alec.demo")
            self.assertEqual(len(show_payload["grants"]), 2)

            # 5. Revoke single capability
            r_revoke = _run_cli_subprocess(
                "permissions",
                "revoke",
                "dev.alec.demo",
                "desktop.notifications",
                "--store",
                str(store_path),
                "--audit-jsonl",
                str(audit_jsonl),
                "--json",
            )
            self.assertEqual(r_revoke.returncode, 0, msg=r_revoke.stderr)
            self.assertEqual(json.loads(r_revoke.stdout)["removed"], 1)

            # 6. Explicit --deny persists DENIED decision
            r_deny = _run_cli_subprocess(
                "permissions",
                "revoke",
                "dev.alec.demo",
                "window.write",
                "--deny",
                "--app-dir",
                str(app_dir),
                "--store",
                str(store_path),
                "--json",
            )
            self.assertEqual(r_deny.returncode, 0, msg=r_deny.stderr)
            reloaded = PermissionStore(store_path)
            self.assertEqual(
                reloaded.get_decision("dev.alec.demo", compute_app_content_hash(app_dir), "window.write"),
                PermissionDecision.DENIED,
            )

            # 7. Reset single app
            r_reset = _run_cli_subprocess(
                "permissions",
                "reset",
                "dev.alec.demo",
                "--store",
                str(store_path),
                "--audit-jsonl",
                str(audit_jsonl),
                "--json",
            )
            self.assertEqual(r_reset.returncode, 0, msg=r_reset.stderr)
            self.assertEqual(PermissionStore(store_path).list_apps(), [])

            # 7b. Reset --all across multiple apps & pre-subcommand --store flag position
            store_multi = PermissionStore(store_path)
            store_multi.grant("app.alpha", "h1", "window.write")
            store_multi.grant("app.beta", "h2", "desktop.notifications")
            r_pre = _run_cli_subprocess("permissions", "--store", str(store_path), "--json", "list")
            self.assertEqual(r_pre.returncode, 0, msg=r_pre.stderr)
            self.assertEqual(len(json.loads(r_pre.stdout)["apps"]), 2)
            r_reset_all = _run_cli_subprocess(
                "permissions",
                "reset",
                "--all",
                "--store",
                str(store_path),
                "--json",
            )
            self.assertEqual(r_reset_all.returncode, 0, msg=r_reset_all.stderr)
            self.assertEqual(json.loads(r_reset_all.stdout)["apps_cleared"], 2)
            self.assertEqual(PermissionStore(store_path).list_apps(), [])

            # 8. Invalid capability returns non-zero exit
            r_bad = _run_cli_subprocess(
                "permissions",
                "grant",
                "dev.alec.demo",
                "fs.read:../escape",
                "--app-dir",
                str(app_dir),
                "--store",
                str(store_path),
            )
            self.assertNotEqual(r_bad.returncode, 0)

            # 9. Audit subcommand inspects recorded CLI & policy events
            r_audit = _run_cli_subprocess(
                "permissions",
                "audit",
                "--audit-jsonl",
                str(audit_jsonl),
                "--app-id",
                "dev.alec.demo",
                "--json",
            )
            self.assertEqual(r_audit.returncode, 0, msg=r_audit.stderr)
            audit_out = json.loads(r_audit.stdout)
            self.assertGreaterEqual(len(audit_out["events"]), 3)
            self.assertTrue(all(ev.get("app_id") == "dev.alec.demo" for ev in audit_out["events"]))

    def test_permissions_audit_subcommand_reads_sqlite_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = _write_test_app(
                root / "app",
                app_id="test.audit.view",
                required_capabilities=["window.write"],
                optional_capabilities=["desktop.notifications"],
            )
            store_path = root / "permissions.json"
            db_path = root / "audit.db"

            run_proc = _run_cli_subprocess(
                "run-app",
                str(app_dir),
                "--render",
                "headless",
                "--ticks",
                "1",
                "--energy-safety",
                "off",
                "--permissions-store",
                str(store_path),
                "--audit-sqlite",
                str(db_path),
            )
            self.assertEqual(run_proc.returncode, 0, msg=run_proc.stderr)

            r_sum = _run_cli_subprocess(
                "permissions",
                "audit",
                "--audit-sqlite",
                str(db_path),
                "--summary",
                "--json",
            )
            self.assertEqual(r_sum.returncode, 0, msg=r_sum.stderr)
            summary = json.loads(r_sum.stdout)
            self.assertGreaterEqual(summary["total"], 2)
            self.assertGreaterEqual(summary["by_action"].get("policy_granted", 0), 1)
            self.assertGreaterEqual(summary["by_action"].get("policy_denied", 0), 1)


class PermissionsMenuHookTests(unittest.TestCase):
    def test_build_permissions_menu_model_and_toggle_hook_updates_store_and_audits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = PermissionStore(Path(td) / "permissions.json")
            audit_sink = JsonlAuditSink(Path(td) / "menu_audit.jsonl")
            app_id = "dev.alec.menu"
            content_hash = "abc123"
            store.grant(app_id, content_hash, "window.write", source="auto_tier0")
            store.deny(app_id, content_hash, "desktop.notifications", source="user")

            model = build_permissions_menu_model(
                store,
                app_id,
                content_hash,
                declared_capabilities=[
                    "window.write",
                    "desktop.notifications",
                    "network.hosts:API.GitHub.COM",
                ],
                required_capabilities=["window.write"],
            )
            self.assertIsInstance(model, PermissionsMenuModel)
            self.assertEqual(model.app_id, app_id)
            self.assertEqual(model.content_hash, content_hash)

            toggle_actions = [a for a in model.actions if a.kind == "toggle"]
            self.assertEqual(
                [a.capability for a in toggle_actions],
                ["window.write", "desktop.notifications", "network.hosts:api.github.com"],
            )
            self.assertTrue(toggle_actions[0].checked)
            self.assertTrue(toggle_actions[0].required)
            self.assertFalse(toggle_actions[1].checked)
            self.assertEqual(toggle_actions[2].decision, PermissionDecision.UNDECIDED)
            self.assertEqual(model.actions[-1].action_id, "permissions.reset")
            self.assertEqual(model.actions[-1].kind, "reset")
            self.assertEqual(model.to_dict()["app_id"], app_id)

            changes: list[PermissionsMenuToggleResult] = []
            hook = PermissionsMenuHook(
                store=store,
                app_id=app_id,
                content_hash=content_hash,
                declared_capabilities=[
                    "window.write",
                    "desktop.notifications",
                    "network.hosts:api.github.com",
                ],
                required_capabilities=["window.write"],
                on_change=changes.append,
                audit_logger=audit_sink.log,
            )

            # Dispatch toggle on denied capability -> GRANTED
            res1 = hook.dispatch("permissions.toggle.desktop.notifications")
            self.assertEqual(res1.previous_decision, PermissionDecision.DENIED)
            self.assertEqual(res1.new_decision, PermissionDecision.GRANTED)
            self.assertEqual(store.get_decision(app_id, content_hash, "desktop.notifications"), PermissionDecision.GRANTED)

            # Toggle again -> DENIED
            res2 = hook.toggle("desktop.notifications")
            self.assertEqual(res2.previous_decision, PermissionDecision.GRANTED)
            self.assertEqual(res2.new_decision, PermissionDecision.DENIED)
            self.assertEqual(store.get_decision(app_id, content_hash, "desktop.notifications"), PermissionDecision.DENIED)

            # Dispatch reset -> clears grants for content_hash
            res3 = hook.dispatch("permissions.reset")
            self.assertGreaterEqual(res3.removed_count, 2)
            self.assertEqual(store.list_grants(app_id, content_hash=content_hash), {})
            self.assertEqual(len(changes), 3)
            self.assertEqual(audit_sink.summarize()["total"], 3)

            with self.assertRaises(KeyError):
                hook.dispatch("permissions.unknown")


class LazyImportIsolationTests(unittest.TestCase):
    def test_importing_capability_policy_permissions_cli_and_main_stays_lazy(self) -> None:
        probe = (
            "import sys\n"
            "import luvatrix_core.core.capability_policy\n"
            "import luvatrix_core.cli.commands.permissions\n"
            "import main\n"
            "main.build_parser()\n"
            "blocked_prefixes = (\n"
            "    'luvatrix_core.platform.macos',\n"
            "    'luvatrix_core.platform.ios',\n"
            "    'luvatrix_core.platform.web',\n"
            "    'luvatrix_core.platform.android',\n"
            ")\n"
            "blocked_modules = {'torch', 'AppKit', 'Quartz', 'Metal', 'objc', 'vulkan', 'websocket', 'websockets'}\n"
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
