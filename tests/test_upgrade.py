"""Behavioral tests for the deployment controller and authority worker."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


deploy = load("deploy_project")
worker = load("deploy_worker")


class DeployScriptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="agenthub-deploy-tests-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "state.db"
        self.meta = self.root / ".agenthub"
        self.launcher = "nested/launcher.sh"
        self.entries = [
            {"stage": "00-launcher.sh", "destination": self.launcher,
             "sha256": hashlib.sha256(b"new launcher").hexdigest()},
            {"stage": "01-runtime.py", "destination": "nested/pkg/runtime.py",
             "sha256": hashlib.sha256(b"new runtime").hexdigest()},
        ]
        self.request = {
            "root": str(self.root), "state": str(self.state), "entries": self.entries,
            "launcher": self.launcher, "hub": "", "config": "", "require_idle": False,
            "generation": uuid.uuid4().hex,
        }

    def prepared(self, invalid=False):
        stage = Path(worker.execute({**self.request, "operation": "prepare"})["stage"])
        (stage / "00-launcher.sh").write_bytes(b"new launcher")
        (stage / "01-runtime.py").write_bytes(b"corrupt" if invalid else b"new runtime")
        return stage

    def live_launcher(self, data=b"old launcher"):
        target = self.root / self.launcher
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def test_activation_hashes_all_files_before_replacing_and_retains_old_backup(self):
        target = self.live_launcher()
        previous = self.meta / worker.PREVIOUS
        previous.mkdir(parents=True)
        copy = previous / "00-launcher.sh"
        copy.write_bytes(b"older")
        stage = self.prepared(invalid=True)
        self.assertTrue(stage.is_dir())
        self.assertEqual(copy.read_bytes(), b"older")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            worker.execute({**self.request, "operation": "deploy"})
        self.assertEqual(target.read_bytes(), b"old launcher")
        self.assertEqual(copy.read_bytes(), b"older")

    def test_deploy_verify_and_rollback_restore_absent_files(self):
        launcher = self.live_launcher()
        self.prepared()
        remote = {"shell": "windows_cmd", "ssh_host": "fixture"}
        deployed = deploy.call_worker({**self.request, "operation": "deploy"}, remote, True)
        self.assertIn("staging-previous", deployed["previous_generation"])
        self.assertEqual(launcher.read_bytes(), b"new launcher")
        if os.name != "nt":
            self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
        result = worker.execute({**self.request, "operation": "verify"})
        self.assertTrue(all(file["match"] for file in result["files"]))
        worker.execute({**self.request, "operation": "rollback", "generation": uuid.uuid4().hex})
        self.assertEqual(launcher.read_bytes(), b"old launcher")
        self.assertFalse((self.root / "nested/pkg/runtime.py").exists())

    def test_self_check_runs_deployed_package_and_config(self):
        entries = deploy.load_entries(ROOT / "templates", {"deployment": {"managed_files": [
            {"source": "../agent_hub.py", "destination": ".agenthub/agent_hub.py"},
        ]}})
        config = json.dumps({
            "schema_version": 1, "project_id": "fixture", "devices": {"host": {}},
            "agents": {"worker": {"roles": ["executor"], "devices": ["host"]}},
            "state_authority": {"host": "host", "database": str(self.state)},
            "execution": {"repository": str(self.root), "worktree_root": str(self.root / "worktrees")},
        }).encode("utf-8")
        registration = {"stage": "99-project.json", "destination": ".agenthub/project.json",
                        "sha256": hashlib.sha256(config).hexdigest()}
        request = {**self.request, "hub": ".agenthub/agent_hub.py", "config": registration["destination"],
                   "entries": [*[{key: value for key, value in entry.items() if key != "source"}
                                 for entry in entries], registration]}
        stage = Path(worker.execute({**request, "operation": "prepare"})["stage"])
        for entry in entries:
            (stage / str(entry["stage"])).write_bytes(Path(entry["source"]).read_bytes())
        (stage / registration["stage"]).write_bytes(config)
        result = worker.execute({**request, "operation": "deploy"})
        self.assertTrue(result["self_check"].startswith("self-check ok "))
        self.assertFalse(self.state.exists())

    def test_self_check_failure_restores_old_files_and_absent_paths(self):
        launcher = self.live_launcher()
        self.prepared()
        with mock.patch.object(worker, "self_check", side_effect=RuntimeError("incompatible")):
            with self.assertRaisesRegex(RuntimeError, "incompatible"):
                worker.execute({**self.request, "operation": "deploy"})
        self.assertEqual(launcher.read_bytes(), b"old launcher")
        self.assertFalse((self.root / "nested/pkg/runtime.py").exists())
        journal = json.loads((self.meta / worker.JOURNAL).read_text(encoding="utf-8"))
        self.assertIsNone(journal["previous"])
        self.assertIsNone(journal["pending"])

    def test_interrupted_activation_recovers_before_next_deploy(self):
        launcher = self.live_launcher()
        self.prepared()
        original = worker.write_temp

        def interrupt(target, data, **kwargs):
            if target.name == "runtime.py":
                raise KeyboardInterrupt
            original(target, data, **kwargs)

        with mock.patch.object(worker, "write_temp", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                worker.execute({**self.request, "operation": "deploy"})
        self.assertEqual(launcher.read_bytes(), b"new launcher")
        self.request["generation"] = uuid.uuid4().hex
        self.prepared(invalid=True)
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            worker.execute({**self.request, "operation": "deploy"})
        self.assertEqual(launcher.read_bytes(), b"old launcher")
        self.assertFalse((self.root / "nested/pkg/runtime.py").exists())

    def test_distinct_staging_and_concurrent_deployments(self):
        self.live_launcher()
        request1 = dict(self.request)
        stage1 = self.prepared()
        self.request["generation"] = uuid.uuid4().hex
        stage2 = self.prepared()
        payload = b"second generation"
        (stage2 / "00-launcher.sh").write_bytes(payload)
        request2 = {**self.request, "entries": [
            {**self.entries[0], "sha256": hashlib.sha256(payload).hexdigest()}, self.entries[1],
        ]}
        self.assertNotEqual(stage1, stage2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(worker.execute, {**request1, "operation": "deploy"})
            second = pool.submit(worker.execute, {**request2, "operation": "deploy"})
            first.result()
            second.result()
        launcher = self.root / self.launcher
        live = launcher.read_bytes()
        worker.execute({**self.request, "operation": "rollback", "generation": uuid.uuid4().hex})
        self.assertEqual({live, launcher.read_bytes()}, {b"new launcher", payload})

    def test_verify_refuses_matching_files_until_pending_generation_is_recovered(self):
        launcher = self.live_launcher()
        self.prepared()
        worker.execute({**self.request, "operation": "deploy"})
        self.request["generation"] = uuid.uuid4().hex
        self.prepared()
        with mock.patch.object(worker, "self_check", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                worker.execute({**self.request, "operation": "deploy"})

        journal_path = self.meta / worker.JOURNAL
        journal = journal_path.read_bytes()
        self.assertEqual(launcher.read_bytes(), b"new launcher")
        self.assertEqual((self.root / "nested/pkg/runtime.py").read_bytes(), b"new runtime")
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            deploy.call_worker({**self.request, "operation": "verify"}, {}, True)
        self.assertEqual(failure.exception.returncode, 1)
        self.assertIn(b"needs recovery", failure.exception.stderr)
        self.assertEqual(journal_path.read_bytes(), journal)

        worker.execute({**self.request, "operation": "rollback", "generation": uuid.uuid4().hex})
        self.assertIsNone(json.loads(journal_path.read_bytes())["pending"])
        self.assertEqual(launcher.read_bytes(), b"old launcher")
        self.assertFalse((self.root / "nested/pkg/runtime.py").exists())

    def test_verify_waits_for_activation_to_commit(self):
        self.live_launcher()
        self.prepared()
        activating = threading.Event()
        verifying = threading.Event()
        finish_activation = threading.Event()
        lock = worker.deployment_lock

        def self_check(*args):
            activating.set()
            if not finish_activation.wait(10):
                raise RuntimeError("test activation was not released")
            return "self-check ok"

        @contextlib.contextmanager
        def observe_lock(path):
            if activating.is_set():
                verifying.set()
            with lock(path):
                yield

        with (
            mock.patch.object(worker, "self_check", side_effect=self_check),
            mock.patch.object(worker, "deployment_lock", side_effect=observe_lock),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            deploy_job = pool.submit(worker.execute, {**self.request, "operation": "deploy"})
            try:
                self.assertTrue(activating.wait(5))
                verify_job = pool.submit(worker.execute, {**self.request, "operation": "verify"})
                self.assertTrue(verifying.wait(5))
                self.assertFalse(verify_job.done())
            finally:
                finish_activation.set()
            deploy_job.result(timeout=5)
            self.assertTrue(all(row["match"] for row in verify_job.result(timeout=5)["files"]))

    def test_legacy_rollback_requires_a_complete_mapping(self):
        launcher = self.live_launcher()
        previous = self.meta / worker.LEGACY
        previous.mkdir(parents=True)
        (previous / "00-launcher.sh").write_bytes(b"legacy launcher")
        request = {**self.request, "operation": "rollback"}
        with self.assertRaisesRegex(ValueError, "map completely"):
            worker.execute(request)
        self.assertEqual(launcher.read_bytes(), b"old launcher")
        (previous / "01-runtime.py").write_bytes(b"legacy runtime")
        worker.execute(request)
        self.assertEqual(launcher.read_bytes(), b"legacy launcher")
        self.assertEqual((self.root / "nested/pkg/runtime.py").read_bytes(), b"legacy runtime")

    def test_state_is_protected_and_idle_requires_a_successful_query(self):
        db = sqlite3.connect(self.state)
        try:
            db.execute("CREATE TABLE unrelated(value TEXT)")
        finally:
            db.close()
        original = self.state.read_bytes()
        self.prepared()
        for operation in ("preview", "verify", "deploy", "rollback"):
            with self.subTest(operation=operation), self.assertRaisesRegex(RuntimeError, "cannot confirm"):
                worker.execute({**self.request, "operation": operation, "require_idle": True})
        for name in ("state.db", "state.db-wal", "state.db-shm", "state.db-journal"):
            with self.assertRaisesRegex(ValueError, "protected"):
                worker.execute({**self.request, "operation": "verify", "entries": [
                    {**self.entries[0], "destination": name},
                ]})
        self.assertEqual(self.state.read_bytes(), original)
        with mock.patch.object(deploy, "call_worker") as call:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                deploy.main(["--project", "demo", "--reset-state"])
            call.assert_not_called()

    def test_require_idle_checks_unfinished_tasks_and_allows_missing_state(self):
        request = {**self.request, "require_idle": True}
        self.assertEqual(worker.execute({**request, "operation": "preview"})["active_tasks"], [])
        self.assertFalse(self.meta.exists())
        self.assertEqual(worker.execute({**request, "operation": "verify"})["active_tasks"], [])
        self.assertFalse(self.state.exists())
        self.prepared()
        with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
            conn.execute("CREATE TABLE tasks(task_id,status,assignee,claimed_by)")
            conn.execute("INSERT INTO tasks VALUES('T-1','ready','worker',NULL)")
        before = self.state.read_bytes()
        for operation in ("preview", "verify", "deploy", "rollback"):
            with self.subTest(operation=operation), self.assertRaisesRegex(RuntimeError, "T-1"):
                worker.execute({**request, "operation": operation})
        self.assertEqual(self.state.read_bytes(), before)

    def test_load_entries_expands_package_from_shim(self):
        entries = deploy.load_entries(ROOT / "templates", {"deployment": {"managed_files": [
            {"source": "../agent_hub.py", "destination": ".agenthub/agent_hub.py"},
            {"source": "project.example.json", "destination": ".agenthub/project.json"},
        ]}})
        destinations = {e["destination"] for e in entries}
        self.assertIn(".agenthub/agent_hub.py", destinations)
        self.assertIn(".agenthub/agenthub/__init__.py", destinations)
        self.assertIn(".agenthub/agenthub/schemas/task-contract.v2.schema.json", destinations)
        self.assertIn(".agenthub/project.json", destinations)

    def test_ssh_uses_one_scp_call_and_a_short_worker_command(self):
        entries = [
            {"stage": "00-README.md", "source": ROOT / "README.md"},
            {"stage": "01-LICENSE", "source": ROOT / "LICENSE"},
        ]
        for shell in ("posix_sh", "windows_cmd"):
            with self.subTest(shell=shell):
                remote = {"ssh_host": "fixture", "shell": shell, "ssh_options": ["BatchMode=yes"]}
                with mock.patch.object(deploy.subprocess, "run") as run:
                    run.return_value = subprocess.CompletedProcess([], 0, b'{"stage":"ok"}', b"")
                    deploy.call_worker({**self.request, "operation": "prepare"}, remote, False)
                    deploy.transfer(entries, "/fixture/staging", remote, False)
                ssh, scp = run.call_args_list
                self.assertIn("-T", ssh.args[0])
                self.assertIn(b'"operation": "prepare"', ssh.kwargs["input"])
                self.assertLess(len(ssh.args[0][-1]), 200)
                self.assertEqual(scp.args[0][0], "scp")
                self.assertEqual(scp.args[0][-1], "fixture:/fixture/staging/")
                self.assertTrue(scp.args[0][-2].endswith("01-LICENSE"))
                if shell == "posix_sh" and os.name != "nt":
                    authority = subprocess.run(
                        ssh.args[0][-1], shell=True, input=ssh.kwargs["input"],
                        capture_output=True, check=True,
                    )
                    self.assertTrue(Path(json.loads(authority.stdout)["stage"]).is_dir())


if __name__ == "__main__":
    unittest.main()
