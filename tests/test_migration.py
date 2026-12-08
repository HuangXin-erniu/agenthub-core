from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

from support import (
    HubFixture,
    create_v4_database,
    hub,
    previous_release_runtime,
)


class MigrationTests(HubFixture):
    def prepare_v4(self) -> None:
        create_v4_database(self.state, self.base_commit, self.worktrees)

    def test_post_dry_run_does_not_migrate_legacy_state(self):
        self.prepare_v4()
        original = self.state.read_bytes()
        error = self.call_error("--device", "client_primary", "post", "admin_agent",
                                "--spec", json.dumps(self.packet()), "--dry-run")
        self.assertEqual(error.code, "state.migration")
        self.assertIn("status", error.message)
        self.assertEqual(self.state.read_bytes(), original)
        self.assertFalse(list(self.root.glob("state.db.v4-*.bak")))

    def test_v4_migrates_with_backup_and_preserves_rows(self):
        self.prepare_v4()
        data = self.call("--device", "client_primary", "status", "admin_agent")
        migration = data["migration"]
        self.assertEqual(migration["from"], 4)
        self.assertEqual(migration["to"], 7)
        self.assertEqual(migration["tasks"], 4)
        backup = Path(migration["backup"])
        self.assertTrue(backup.exists())
        conn = sqlite3.connect(self.state)
        conn.row_factory = sqlite3.Row
        try:
            metadata = dict(conn.execute("SELECT key,value FROM metadata"))
            columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            rows = {row["task_id"]: row for row in conn.execute("SELECT * FROM tasks")}
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        finally:
            conn.close()
        self.assertEqual(metadata["schema_version"], "7")
        with contextlib.closing(sqlite3.connect(migration["schema5_backup"])) as intermediate:
            self.assertEqual(intermediate.execute(
                "SELECT value FROM metadata WHERE key='schema_version'"
            ).fetchone()[0], "5")
        self.assertEqual(metadata["agenthub_version"], hub.VERSION)
        self.assertEqual(len(columns), 26)
        self.assertEqual(set(rows), {"T-CLOSED", "T-APPROVED", "T-ACTIVE", "T-BLOCKED"})
        self.assertIsNotNone(rows["T-CLOSED"]["approved_submission_id"])
        self.assertIsNotNone(rows["T-APPROVED"]["approved_submission_id"])
        self.assertIsNone(rows["T-ACTIVE"]["approved_submission_id"])
        contract = json.loads(rows["T-ACTIVE"]["contract_json"])
        self.assertEqual(contract["legacy"]["scope"], ["legacy scope"])
        self.assertEqual(contract["legacy"]["blocked_protocol"], "legacy blocked protocol")
        self.assertEqual(contract["instructions"], ["legacy instruction"])
        self.assertEqual(rows["T-ACTIVE"]["claim_session"], "legacy-session")
        self.assertEqual(violations, [])

    def test_migration_is_idempotent(self):
        self.prepare_v4()
        first = self.call("--device", "client_primary", "status", "admin_agent")
        self.assertIn("migration", first)
        second = self.call("--device", "client_primary", "status", "admin_agent")
        self.assertNotIn("migration", second)
        backups = list(self.root.glob("state.db.v4-*.bak"))
        self.assertEqual(len(backups), 1)

    def test_corrupt_v4_json_rolls_back_and_keeps_v4(self):
        self.prepare_v4()
        conn = sqlite3.connect(self.state)
        try:
            conn.execute("UPDATE tasks SET scope_json='{' WHERE task_id='T-ACTIVE'")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "client_primary", "status", "admin_agent")
        self.assertEqual(raised.exception.code, "state.corrupt")
        conn = sqlite3.connect(self.state)
        try:
            metadata = dict(conn.execute("SELECT key,value FROM metadata"))
            columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        finally:
            conn.close()
        self.assertEqual(metadata["schema_version"], "4")
        self.assertIn("scope_json", columns)
        self.assertTrue(list(self.root.glob("state.db.v4-*.bak")))

    def test_newer_schema_is_rejected(self):
        self.prepare_v4()
        conn = sqlite3.connect(self.state)
        try:
            conn.execute("UPDATE metadata SET value='8' WHERE key='schema_version'")
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "client_primary", "status", "admin_agent")
        self.assertEqual(raised.exception.code, "state.migration")
        self.assertFalse(list(self.root.glob("state.db.v4-*.bak")))

    def test_synthetic_submission_is_created_for_result_without_history(self):
        self.prepare_v4()
        conn = sqlite3.connect(self.state)
        try:
            conn.execute("DELETE FROM submissions WHERE task_id='T-APPROVED'")
            conn.commit()
        finally:
            conn.close()
        self.call("--device", "client_primary", "status", "admin_agent")
        conn = sqlite3.connect(self.state)
        try:
            row = conn.execute("SELECT approved_submission_id FROM tasks WHERE task_id='T-APPROVED'").fetchone()
            submissions = conn.execute("SELECT COUNT(*) FROM submissions WHERE task_id='T-APPROVED'").fetchone()[0]
            result = conn.execute(
                "SELECT result_json FROM submissions WHERE task_id='T-APPROVED' ORDER BY submission_id DESC LIMIT 1"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertIsNotNone(row[0])
        self.assertEqual(submissions, 1)
        self.assertEqual(json.loads(result)["summary"], "approved")

    def test_v4_backup_is_readable_by_the_previous_runtime(self):
        runtime = previous_release_runtime()
        if runtime is None:
            self.skipTest("v2.4.3 tag is not available")
        self.prepare_v4()
        data = self.call("--device", "client_primary", "status", "admin_agent")
        backup = Path(data["migration"]["backup"])
        result = subprocess.run(
            [sys.executable, str(runtime), "--local", "--config", str(self.config),
             "--state", str(backup), "--device", "client_primary", "status", "admin_agent", "--json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(sorted(task["id"] for task in payload["tasks"]), ["T-ACTIVE", "T-APPROVED", "T-BLOCKED"])

    def test_migration_preserves_checkpoints_and_events(self):
        self.prepare_v4()
        self.call("--device", "client_primary", "status", "admin_agent")
        conn = sqlite3.connect(self.state)
        try:
            checkpoint = conn.execute("SELECT summary FROM checkpoints WHERE task_id='T-ACTIVE'").fetchone()[0]
            events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(checkpoint, "legacy checkpoint")
        self.assertGreaterEqual(events, 1)

    def test_interrupted_initialization_is_atomic_and_can_retry(self):
        from agenthub import db

        with contextlib.closing(db.connect(self.state)) as conn:
            conn.set_authorizer(lambda action, name, *args: (
                sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_TABLE and name == "checkpoints"
                else sqlite3.SQLITE_OK
            ))
            with self.assertRaises(sqlite3.Error):
                db.prepare_database(conn, self.state)
            self.assertEqual(conn.execute("SELECT name FROM sqlite_master").fetchall(), [])
        self.assertEqual(self.call("--device", "client_primary", "status", "admin_agent")["tasks"], [])

    def test_empty_exact_v5_prefix_is_completed_on_open(self):
        from agenthub import db

        with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
            for statement in db._SCHEMA_STATEMENTS[:5]:
                conn.execute(statement)
        self.call("--device", "client_primary", "status", "admin_agent")
        with contextlib.closing(sqlite3.connect(self.state)) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"tasks", "checkpoints", "submissions"} <= tables)

    def test_current_schema_repairs_indexes_and_version_markers(self):
        self.decide()
        with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
            conn.execute("DROP INDEX idx_tasks_assignee")
            conn.execute("DELETE FROM metadata WHERE key='schema_version'")
            conn.execute("UPDATE metadata SET value='2.5.1' WHERE key='agenthub_version'")

        result = self.call("--device", "client_primary", "status", "admin_agent")
        self.assertNotIn("migration", result)
        with contextlib.closing(sqlite3.connect(self.state)) as conn:
            metadata = dict(conn.execute("SELECT key,value FROM metadata"))
            self.assertEqual(metadata["schema_version"], "7")
            self.assertEqual(metadata["agenthub_version"], hub.VERSION)
            indexes = {row[1] for row in conn.execute("PRAGMA index_list(tasks)")}
            self.assertIn("idx_tasks_assignee", indexes)

    def test_v5_migration_preserves_active_state_and_produces_readable_backup(self):
        from agenthub import db

        self.decide()
        self.post()
        self.claim("T-1", session="active-window")
        with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
            conn.execute("DROP TABLE task_dispatch")
            conn.execute("DROP TABLE task_chain_steps")
            conn.execute("DROP TABLE task_chains")
            conn.execute("UPDATE metadata SET value='5' WHERE key='schema_version'")
            conn.execute("UPDATE metadata SET value='2.5.2' WHERE key='agenthub_version'")

        result = self.call("--device", "authority", "--session", "active-window", "next", "worker_a")
        self.assertEqual(result["task"]["claim_session"], "active-window")
        migration = result["migration"]
        self.assertEqual((migration["from"], migration["to"]), (5, 7))
        backup = Path(migration["backup"])
        self.assertTrue(backup.match("state.db.v5-*.bak"))
        with contextlib.closing(db.connect(backup, read_only=True)) as conn:
            self.assertEqual(db.read_schema_version(conn), 5)
            self.assertEqual(db.load_task(conn, "T-1")["claim_session"], "active-window")
        with contextlib.closing(db.connect(self.state, read_only=True)) as conn:
            self.assertEqual(db.read_schema_version(conn), 7)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_chain_steps").fetchone()[0], 0)
        self.assertNotIn("migration", self.call("--device", "authority", "next", "worker_a"))

    def test_v6_active_work_resumes_through_start_after_migration(self):
        from agenthub import db

        self.decide()
        self.post()
        old = self.claim("T-1", session="active-window")["task"]
        with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
            conn.execute("DROP TABLE task_dispatch")
            conn.execute("UPDATE metadata SET value='6' WHERE key='schema_version'")
        resumed = self.call("--device", "authority", "--session", "active-window", "--agent", "worker_a", "start")
        self.assertEqual(resumed["task"]["worktree_path"], old["worktree_path"])
        self.assertEqual(resumed["status"], "working")
        self.assertEqual((resumed["migration"]["from"], resumed["migration"]["to"]), (6, 7))
        with contextlib.closing(db.connect(Path(resumed["migration"]["backup"]), read_only=True)) as conn:
            self.assertEqual(db.read_schema_version(conn), 6)

    def test_non_agenthub_database_is_not_modified(self):
        with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
            conn.execute("CREATE TABLE unrelated(value TEXT)")
        original = self.state.read_bytes()
        error = self.call_error("--device", "client_primary", "status", "admin_agent")
        self.assertEqual(error.code, "state.migration")
        self.assertEqual(self.state.read_bytes(), original)
        self.assertFalse(list(self.root.glob("state.db-*")))


if __name__ == "__main__":
    unittest.main()
