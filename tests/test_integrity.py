from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import unittest
from unittest import mock

from support import HubFixture, git, hub, init_repository


class IntegrityTests(HubFixture):
    def remote_config(self, enabled: bool = True) -> dict:
        value = self.config_value()
        value["remote"] = {
            "enabled": enabled,
            "shell": "posix_sh",
            "ssh_host": "host",
            "project_root": "/repo",
            "launcher": ".agenthub/agenthub.sh",
            "ssh_options": [],
        }
        value["deployment"] = {
            "adapter": "ssh_atomic_posix",
            "managed_files": [{"source": "agent_hub.py", "destination": ".agenthub/agent_hub.py"}],
        }
        self.write_config(value)
        return value

    def commit_file(self, task_id: str, path: str, text: str = "change\n") -> str:
        worktree = self.worktree(task_id)
        target = worktree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        git(worktree, "add", "--", path)
        git(worktree, "commit", "-qm", f"change {path}")
        return git(worktree, "rev-parse", "HEAD")

    def submit(self, task_id: str, commit: str) -> str:
        return json.dumps({"outcome": "completed", "summary": "done", "commit": commit,
                           "tests": ["unit"], "evidence": [f"commit:{commit}"]})

    def test_device_routing_matrix_and_local_override(self):
        self.remote_config(enabled=True)
        with mock.patch.object(hub.subprocess, "run") as run:
            run.return_value.returncode = 0
            code = hub.run(["--config", str(self.config), "--state", str(self.state),
                            "--device", "client_primary", "status", "admin_agent"])
            self.assertEqual(code, 0)
            self.assertEqual(run.call_count, 1)
        self.assertFalse(self.state.exists())
        self.call("--device", "authority", "status", "worker_a")
        self.assertTrue(self.state.exists())

    def test_remote_disabled_and_unknown_device(self):
        self.remote_config(enabled=False)
        self.call("--device", "client_primary", "status", "admin_agent")
        self.assertTrue(self.state.exists())
        with self.assertRaises(hub.HubError) as raised:
            hub.run(["--config", str(self.config), "--state", str(self.state),
                     "--device", "nobody", "status", "admin_agent"])
        self.assertEqual(raised.exception.code, "identity.device")

    def test_ssh_failure_never_opens_local_state(self):
        self.remote_config(enabled=True)
        with mock.patch.object(hub.subprocess, "run") as run:
            run.return_value.returncode = 255
            code = hub.run(["--config", str(self.config), "--state", str(self.state),
                            "--device", "client_primary", "status", "admin_agent"])
        self.assertEqual(code, 255)
        self.assertFalse(self.state.exists())

    def test_split_command_ignores_option_values_that_look_like_commands(self):
        self.assertEqual(hub.split_command(["--config", "post", "--device", "next", "status", "admin"]),
                         ["status", "admin"])
        self.assertEqual(hub.split_command(["--project=post", "next", "worker"]), ["next", "worker"])

    def test_path_add_modify_and_delete(self):
        self.decide()
        self.post(self.packet("T-1", allowed_paths=["README.md", "new.txt"]))
        self.claim("T-1")
        commit = self.commit_file("T-1", "new.txt", "new\n")
        self.call("--device", "authority", "submit", "worker_a", "T-1", "--result",
                  self.submit("T-1", commit))
        self.post(self.packet("T-2", allowed_paths=["README.md"]))
        self.claim("T-2")
        worktree = self.worktree("T-2")
        (worktree / "README.md").unlink()
        git(worktree, "add", "-A")
        git(worktree, "commit", "-qm", "delete")
        commit = git(worktree, "rev-parse", "HEAD")
        self.call("--device", "authority", "submit", "worker_a", "T-2", "--result",
                  self.submit("T-2", commit))

    def test_path_forbidden_overrides_allowed(self):
        self.decide()
        self.post(self.packet("T-1", allowed_paths=["*"], forbidden_paths=["README.md"]))
        self.claim("T-1")
        commit = self.commit_file("T-1", "README.md", "changed\n")
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "submit", "worker_a", "T-1", "--result",
                      self.submit("T-1", commit))
        self.assertEqual(raised.exception.code, "path.boundary")

    def test_path_rename_checks_source_and_target(self):
        self.configure(max_active_tasks_per_executor=2)
        self.decide()
        self.post(self.packet("T-1", allowed_paths=["docs/README.md"]))
        self.claim("T-1")
        worktree = self.worktree("T-1")
        (worktree / "docs").mkdir()
        git(worktree, "mv", "README.md", "docs/README.md")
        git(worktree, "commit", "-qm", "rename")
        commit = git(worktree, "rev-parse", "HEAD")
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "submit", "worker_a", "T-1", "--result",
                      self.submit("T-1", commit))
        self.assertEqual(raised.exception.code, "path.boundary")
        self.post(self.packet("T-2", allowed_paths=["README.md", "docs/README.md"]))
        self.claim("T-2")
        worktree = self.worktree("T-2")
        (worktree / "docs").mkdir()
        git(worktree, "mv", "README.md", "docs/README.md")
        git(worktree, "commit", "-qm", "rename")
        commit = git(worktree, "rev-parse", "HEAD")
        self.call("--device", "authority", "submit", "worker_a", "T-2", "--result",
                  self.submit("T-2", commit))

    def test_path_unicode_and_spaces_are_preserved(self):
        self.decide()
        name = "ünïcode file.txt"
        self.post(self.packet("T-1", allowed_paths=[name]))
        self.claim("T-1")
        commit = self.commit_file("T-1", name, "unicode\n")
        self.call("--device", "authority", "submit", "worker_a", "T-1", "--result",
                  self.submit("T-1", commit))

    def test_event_order_is_deterministic(self):
        self.decide()
        self.post(self.packet("T-1"))
        self.claim("T-1")
        events = self.events()
        ids = [event["event_id"] for event in events]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual([event["action"] for event in events],
                         ["decision.set", "task.post", "task.claim"])

    def test_supersede_rollback_keeps_old_task_ready(self):
        self.decide()
        self.post(self.packet("T-1"))
        with mock.patch("agenthub.db.record", side_effect=hub.HubError("git.error", "audit unavailable")):
            with self.assertRaises(hub.HubError):
                self.call("--device", "client_primary", "supersede", "admin_agent", "T-1",
                          "--spec", json.dumps(self.packet("T-2")), "--reason", "better")
        shown = self.call("--device", "client_primary", "show", "admin_agent", "T-1")
        self.assertEqual(shown["task"]["status"], "ready")
        conn = sqlite3.connect(self.state)
        try:
            self.assertIsNone(conn.execute("SELECT 1 FROM tasks WHERE task_id='T-2'").fetchone())
        finally:
            conn.close()

    def test_failed_insert_does_not_consume_sequence(self):
        value = json.loads(self.config.read_text(encoding="utf-8"))
        value["task_naming"] = {"task_pattern": r"TASK-(?P<seq>\d{3})",
                               "chain_pattern": r"CHN-(?P<seq>\d{4})", "seq_digits": 3}
        self.write_config(value)
        self.decide()
        self.post(self.packet("TASK-001", chain_id="CHN-0001"))
        with mock.patch("agenthub.db.record", side_effect=hub.HubError("git.error", "audit unavailable")):
            with self.assertRaises(hub.HubError):
                self.post(self.packet("TASK-002", chain_id="CHN-0002"))
        self.post(self.packet("TASK-002", chain_id="CHN-0002"))

    def test_claim_rejects_independent_git_repository_at_task_path(self):
        self.decide()
        self.post()
        path = self.worktree("T-1")
        init_repository(path)
        git(path, "switch", "-qc", "agenthub/T-1")
        error = self.call_error("--device", "authority", "claim", "worker_a", "T-1")
        self.assertEqual(error.code, "git.error")
        self.assertEqual(self.call("--device", "authority", "show", "worker_a", "T-1")["task"]["status"], "ready")

    @unittest.skipUnless(os.name == "nt", "Windows case folding")
    def test_literal_path_overlap_uses_windows_submission_rules(self):
        self.configure(max_active_tasks_per_executor=2)
        self.decide()
        self.post(self.packet("T-1", allowed_paths=["Docs/readme.md"], allow_path_overlap=False))
        self.post(self.packet("T-2", allowed_paths=["docs/README.md"], allow_path_overlap=False))
        self.claim("T-1")
        error = self.call_error("--device", "authority", "claim", "worker_a", "T-2")
        self.assertEqual(error.code, "path.overlap")

    def test_remote_at_file_is_expanded_and_sent_once_through_stdin(self):
        self.remote_config(enabled=True)
        file = self.root / "packet.json"
        payload = self.packet(objective="测" * 3000)
        file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        ignored = self.root / "unused.json"
        with mock.patch.object(hub.subprocess, "run") as run:
            run.return_value.returncode = 255
            code = hub.run(["--conf", str(self.config), "--dev=client_primary",
                            "post", "admin_agent", "--spec", f"@{ignored}", f"--sp=@{file}"])
        self.assertEqual(code, 255)
        run.assert_called_once()
        self.assertIn("-T", run.call_args.args[0])
        forwarded = json.loads(run.call_args.kwargs["input"])["argv"]
        self.assertEqual(forwarded[:2], ["post", "admin_agent"])
        self.assertEqual(len(forwarded), 3)
        self.assertEqual(json.loads(forwarded[2].split("=", 1)[1]), payload)
        self.assertFalse(self.state.exists())

    def test_local_json_option_only_reads_effective_argument(self):
        self.decide()
        file = self.root / "task packet.json"
        file.write_text(json.dumps(self.packet()), encoding="utf-8")
        posted = self.call("--device", "client_primary", "post", "admin_agent",
                           "--spec", "@missing.json", "--sp", f"@{file}")
        self.assertEqual(posted["id"], "T-1")

    def test_missing_effective_json_file_does_not_open_state(self):
        error = self.call_error("--device", "client_primary", "post", "admin_agent",
                                "--sp", f"@{self.root / 'missing.json'}")
        self.assertEqual(error.code, "input.invalid")
        self.assertFalse(self.state.exists())

    @unittest.skipUnless(os.name == "nt", "real Windows cmd launcher")
    def test_windows_launcher_with_spaces_inherits_stdin(self):
        import sys

        root = self.root / "authority path"
        root.mkdir()
        (root / "launcher script.cmd").write_text(
            f'@echo off\n"{sys.executable}" -c "import sys; print(len(sys.stdin.buffer.read()))"\n',
            encoding="utf-8",
        )
        config = {"remote": {"ssh_host": "fixture", "project_root": str(root),
                             "shell": "windows_cmd", "launcher": "launcher script.cmd"}}
        run = subprocess.run
        result = None

        def launch(command, **kwargs):
            nonlocal result
            result = run(command[-1], input=kwargs["input"], capture_output=True, check=False)
            return result

        with mock.patch.object(hub.subprocess, "run", side_effect=launch):
            code = hub.proxy_to_authority(config, "client", ["post", "admin", "z" * 9000], None, False)
        self.assertEqual(code, 0, result.stderr)
        self.assertGreater(int(result.stdout), 9000)


if __name__ == "__main__":
    unittest.main()
