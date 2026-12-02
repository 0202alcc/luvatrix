from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import main as cli_main


REPO_ROOT = Path(__file__).resolve().parents[1]
HELLO_WORLD_APP = REPO_ROOT / "examples" / "hello_world"


class AuditCliWiringTests(unittest.TestCase):
    def test_build_audit_sink_none_returns_none(self) -> None:
        self.assertIsNone(cli_main._build_audit_sink(None))
        self.assertIsNone(cli_main._build_audit_sink(None, None))

    def test_build_audit_sink_sqlite_binds_log_and_persists_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "audit.db"
            logger = cli_main._build_audit_sink(db_path)
            self.assertIsNotNone(logger)
            assert logger is not None
            logger(
                {
                    "ts_ns": 1001,
                    "action": "granted_required",
                    "capability": "window.write",
                    "actor": "app_runtime",
                }
            )
            sink = getattr(logger, "__self__", None)
            if sink is not None and callable(getattr(sink, "close", None)):
                sink.close()

            with closing(sqlite3.connect(db_path)) as conn:
                rows = conn.execute(
                    "SELECT ts_ns, action, actor, payload_json FROM audit_events ORDER BY id ASC"
                ).fetchall()
            self.assertEqual(len(rows), 1)
            ts_ns, action, actor, payload_json = rows[0]
            self.assertEqual(ts_ns, 1001)
            self.assertEqual(action, "granted_required")
            self.assertEqual(actor, "app_runtime")
            self.assertEqual(json.loads(payload_json)["capability"], "window.write")

    def test_build_audit_sink_jsonl_persists_structured_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jsonl_path = Path(td) / "nested" / "audit.jsonl"
            logger = cli_main._build_audit_sink(None, jsonl_path)
            self.assertIsNotNone(logger)
            assert logger is not None
            logger(
                {
                    "ts_ns": 2002,
                    "action": "granted_required",
                    "capability": "window.write",
                    "actor": "app_runtime",
                }
            )
            lines = [line for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            row = json.loads(lines[0])
            self.assertEqual(row["ts_ns"], 2002)
            self.assertEqual(row["action"], "granted_required")
            self.assertEqual(row["capability"], "window.write")
            self.assertEqual(row["actor"], "app_runtime")

    def test_build_audit_sink_fans_out_to_sqlite_and_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "audit.db"
            jsonl_path = Path(td) / "audit.jsonl"
            logger = cli_main._build_audit_sink(db_path, jsonl_path)
            self.assertIsNotNone(logger)
            assert logger is not None
            entry = {
                "ts_ns": 3003,
                "action": "granted_optional_capability",
                "capability": "hdi.keyboard",
                "actor": "app_runtime",
            }
            logger(entry)
            sink = getattr(logger, "__self__", None)
            if sink is not None and callable(getattr(sink, "close", None)):
                sink.close()

            with closing(sqlite3.connect(db_path)) as conn:
                db_rows = conn.execute("SELECT action, payload_json FROM audit_events").fetchall()
            jsonl_rows = [
                json.loads(line)
                for line in jsonl_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(db_rows), 1)
            self.assertEqual(len(jsonl_rows), 1)
            self.assertEqual(db_rows[0][0], "granted_optional_capability")
            self.assertEqual(json.loads(db_rows[0][1]), entry)
            self.assertEqual(jsonl_rows[0], entry)

    def test_composite_audit_sink_fans_out_and_closes_children(self) -> None:
        from luvatrix_core.core.audit import CompositeAuditSink, JsonlAuditSink, SQLiteAuditSink

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "audit.db"
            jsonl_path = Path(td) / "audit.jsonl"
            sqlite_sink = SQLiteAuditSink(db_path)
            jsonl_sink = JsonlAuditSink(jsonl_path)
            composite = CompositeAuditSink([sqlite_sink, jsonl_sink])
            composite.log({"ts_ns": 4004, "action": "denied_required", "actor": "policy"})
            composite.close()

            self.assertIsNone(sqlite_sink._conn)
            with closing(sqlite3.connect(db_path)) as conn:
                count = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
            self.assertEqual(count, 1)
            self.assertEqual(jsonl_sink.summarize()["total"], 1)

            empty = CompositeAuditSink([])
            empty.log({"ts_ns": 4005, "action": "noop", "actor": "test"})
            empty.close()

    def test_cli_run_app_audit_sqlite_records_capability_events(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "sub" / "audit.db"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "main.py"),
                    "run-app",
                    str(HELLO_WORLD_APP),
                    "--render",
                    "headless",
                    "--ticks",
                    "1",
                    "--energy-safety",
                    "off",
                    "--audit-sqlite",
                    str(db_path),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertTrue(db_path.exists())
            with closing(sqlite3.connect(db_path)) as conn:
                rows = conn.execute(
                    "SELECT action, actor, payload_json FROM audit_events ORDER BY id ASC"
                ).fetchall()
            self.assertGreaterEqual(len(rows), 1)
            payloads = [json.loads(row[2]) for row in rows]
            self.assertTrue(
                any(
                    p.get("action") == "granted_required"
                    and p.get("capability") == "window.write"
                    and p.get("actor") == "app_runtime"
                    for p in payloads
                ),
                msg=f"expected window.write capability grant in {payloads}",
            )

    def test_cli_run_app_audit_jsonl_records_capability_events(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            jsonl_path = Path(td) / "sub" / "audit.jsonl"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "main.py"),
                    "run-app",
                    str(HELLO_WORLD_APP),
                    "--render",
                    "headless",
                    "--ticks",
                    "1",
                    "--energy-safety",
                    "off",
                    "--audit-jsonl",
                    str(jsonl_path),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertTrue(jsonl_path.exists())
            lines = [line for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertGreaterEqual(len(lines), 1)
            payloads = [json.loads(line) for line in lines]
            self.assertTrue(
                any(
                    p.get("action") == "granted_required"
                    and p.get("capability") == "window.write"
                    and p.get("actor") == "app_runtime"
                    and isinstance(p.get("ts_ns"), int)
                    for p in payloads
                ),
                msg=f"expected window.write capability grant in {payloads}",
            )

    def test_cli_run_app_audit_sqlite_and_jsonl_emit_matching_records(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "audit.db"
            jsonl_path = Path(td) / "audit.jsonl"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "main.py"),
                    "run-app",
                    str(HELLO_WORLD_APP),
                    "--render",
                    "headless",
                    "--ticks",
                    "1",
                    "--energy-safety",
                    "off",
                    "--audit-sqlite",
                    str(db_path),
                    "--audit-jsonl",
                    str(jsonl_path),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
            with closing(sqlite3.connect(db_path)) as conn:
                db_payloads = [
                    json.loads(row[0])
                    for row in conn.execute("SELECT payload_json FROM audit_events ORDER BY id ASC").fetchall()
                ]
            jsonl_payloads = [
                json.loads(line)
                for line in jsonl_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertGreaterEqual(len(db_payloads), 1)
            self.assertEqual(db_payloads, jsonl_payloads)


if __name__ == "__main__":
    unittest.main()
