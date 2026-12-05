from __future__ import annotations

import json
import sqlite3
import unittest
from unittest import mock

from support import HubFixture, git, hub


class SessionTests(HubFixture):
    def post(self, task_id: str = "T-1", assignee: str = "worker_a") -> dict:
        return super().post(self.packet(task_id, assignee))

    def call_session(self, session: str, *args: str, device: str = "authority") -> dict:
        return self.call("--device", device, "--session", session, *args)

    def status_task(self, task_id: str = "T-1") -> dict:
        status = self.call("--device", "authority", "status", "worker_a")
        return next(task for task in status["tasks"] if task["id"] == task_id)

    def execute_state(self, statement: str, params: tuple = ()) -> None:
        conn = sqlite3.connect(self.state)
        try:
            conn.execute(statement, params)
            conn.commit()
        finally:
            conn.close()

    def test_next_never_returns_another_sessions_task(self):
        self.decide()
        self.post("T-1")
        self.post("T-2")
        self.claim("T-1", session="p00-download")
        anonymous = self.call("--device", "authority", "next", "worker_a")
        self.assertEqual(anonymous["task"]["id"], "T-2")
        self.assertEqual(anonymous["excluded"][0]["task_id"], "T-1")
        self.assertEqual(anonymous["excluded"][0]["session"], "p00-download")
        owned = self.call_session("p00-download", "next", "worker_a")
        self.assertEqual(owned["task"]["id"], "T-1")
        self.assertTrue(owned["task"]["ownership"]["mine"])
        other = self.call_session("p02-forecast", "next", "worker_a")
        self.assertEqual(other["task"]["id"], "T-2")

    def test_wrong_session_cannot_mutate_a_claim(self):
        self.decide()
        self.post()
        self.claim("T-1", session="p00-download")
        progress = json.dumps({"summary": "half", "next_step": "finish", "evidence": []})
        for args in (
            ("checkpoint", "worker_a", "T-1", "--progress", progress),
            ("submit", "worker_a", "T-1", "--result", json.dumps({
                "outcome": "blocked", "summary": "x", "blocker": "x", "decision_needed": "x"})),
            ("release", "worker_a", "T-1", "--reason", "wrong window"),
            ("handoff", "worker_a", "T-1", "--to-device", "client_primary", "--note", "wrong window"),
        ):
            with self.assertRaises(hub.HubError) as raised:
                self.call_session("p02-forecast", *args)
            self.assertEqual(raised.exception.code, "task.session")
        self.call_session("p00-download", "checkpoint", "worker_a", "T-1", "--progress", progress)
        shown = self.call("--device", "authority", "show", "worker_a", "T-1")
        self.assertEqual(shown["task"]["checkpoint"]["summary"], "half")

    def test_resume_text_and_handoff_keep_the_original_session_and_worktree(self):
        self.decide()
        self.post()
        session = "resume-window"
        claimed = self.claim("T-1", session=session)["task"]
        progress = json.dumps({"summary": "first step done", "next_step": "finish second step"})
        self.call_session(session, "checkpoint", "worker_a", "T-1", "--progress", progress)

        status = self.call_text("--device", "authority", "status", "worker_a", "--mine")
        self.assertIn(f"device=authority session={session}", status)
        for command in (("show", "worker_a", "T-1"), ("next", "worker_a"), ("context", "worker_a")):
            view = self.call_text("--device", "authority", "--session", session, *command)
            self.assertIn(f"worktree: {claimed['worktree_path']}", view)
            self.assertIn("checkpoint: first step done", view)
            self.assertIn("next step: finish second step", view)

        handoff = self.call_session(session, "handoff", "worker_a", "T-1",
                                    "--to-device", "client_secondary", "--note", "continue there")
        self.assertEqual(handoff, {"task_id": "T-1", "from_device": "authority",
                                  "to_device": "client_secondary", "session": session})
        self.assertIn(f"client_secondary session={session}", hub.render_text("handoff", handoff))
        resumed = self.call_session(session, "next", "worker_a", device=handoff["to_device"])["task"]
        self.assertEqual(resumed["worktree_path"], claimed["worktree_path"])
        self.assertEqual(resumed["claim_generation"], claimed["claim_generation"])
        self.assertEqual(resumed["checkpoint"]["next_step"], "finish second step")

        release_args = ("release", "worker_a", "T-1", "--reason", "old device")
        error = self.call_error("--device", "authority", "--session", session, *release_args)
        self.assertEqual(error.code, "task.state")
        commit = self.commit_work("T-1")
        result = json.dumps({"outcome": "completed", "summary": "done", "commit": commit,
                             "tests": ["unit"], "evidence": [f"commit:{commit}"]})
        submit = ("submit", "worker_a", "T-1", "--result", result)
        error = self.call_error("--device", "authority", "--session", session, *submit)
        self.assertEqual(error.code, "task.state")
        error = self.call_error("--device", handoff["to_device"], "--session", "other-window", *submit)
        self.assertEqual(error.code, "task.session")
        completed = self.call_session(session, *submit, device=handoff["to_device"])
        self.assertEqual(completed["status"], "review")

    def test_heartbeat_binds_legacy_claim_and_tracks_lease(self):
        self.decide()
        self.post()
        self.claim("T-1")
        self.call_session("p00-download", "heartbeat", "admin_agent", "T-1",
                          "--lease-minutes", "10", device="client_primary")
        task = self.status_task()
        self.assertEqual(task["claim_session"], "p00-download")
        self.assertEqual(task["lease"]["lease_seconds"], 600)
        self.assertFalse(task["lease_expired"])
        self.call_session("p00-download", "heartbeat", "worker_a", "T-1")
        with self.assertRaises(hub.HubError) as raised:
            self.call_session("p02-forecast", "heartbeat", "worker_a", "T-1")
        self.assertEqual(raised.exception.code, "task.session")
        with self.assertRaises(hub.HubError) as raised:
            self.call_session("p00-download", "heartbeat", "worker_a", "T-1", device="client_secondary")
        self.assertEqual(raised.exception.code, "task.state")
        old = (hub.dt.datetime.now(hub.dt.timezone.utc) - hub.dt.timedelta(hours=2)).replace(microsecond=0).isoformat()
        self.execute_state("UPDATE tasks SET last_heartbeat_at=? WHERE task_id='T-1'", (old,))
        task = self.status_task()
        self.assertTrue(task["lease_expired"])
        self.assertEqual(task["status"], "in_progress")

    def test_required_policy_rejects_sessionless_claims_and_mutations(self):
        self.configure(session_policy="required")
        self.decide()
        self.post("T-1")
        self.post("T-2")
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "claim", "worker_a", "T-1")
        self.assertEqual(raised.exception.code, "task.session")
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "claim", "worker_a")
        self.assertEqual(raised.exception.code, "task.session")
        self.claim("T-1", session="p02-forecast")
        anonymous = self.call("--device", "authority", "next", "worker_a")
        self.assertEqual(anonymous["task"]["id"], "T-2")
        self.assertTrue(anonymous["session_required"])
        self.assertEqual(anonymous["excluded"][0]["task_id"], "T-1")
        progress = json.dumps({"summary": "half", "next_step": "finish", "evidence": []})
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "checkpoint", "worker_a", "T-1", "--progress", progress)
        self.assertEqual(raised.exception.code, "task.session")

    def test_required_policy_accepts_a_heartbeat_binding_for_an_old_claim(self):
        self.decide()
        self.post()
        self.claim("T-1")
        self.configure(session_policy="required")
        progress = json.dumps({"summary": "half", "next_step": "finish", "evidence": []})
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "checkpoint", "worker_a", "T-1", "--progress", progress)
        self.assertEqual(raised.exception.code, "task.session")
        self.call_session("p00-download", "heartbeat", "worker_a", "T-1")
        self.call_session("p00-download", "checkpoint", "worker_a", "T-1", "--progress", progress)

    def test_reclaim_moves_the_old_checkpoint_to_previous(self):
        self.decide()
        self.post()
        self.claim("T-1", session="p00-download")
        progress = json.dumps({"summary": "first round", "next_step": "finish", "evidence": []})
        self.call_session("p00-download", "checkpoint", "worker_a", "T-1", "--progress", progress)
        self.call_session("p00-download", "release", "worker_a", "T-1", "--reason", "window closed")
        self.claim("T-1", session="p02-forecast")
        shown = self.call("--device", "authority", "show", "worker_a", "T-1")["task"]
        self.assertIsNone(shown["checkpoint"])
        self.assertEqual(shown["previous_checkpoint"]["summary"], "first round")
        progress = json.dumps({"summary": "second round", "next_step": "finish", "evidence": []})
        self.call_session("p02-forecast", "checkpoint", "worker_a", "T-1", "--progress", progress)
        shown = self.call("--device", "authority", "show", "worker_a", "T-1")["task"]
        self.assertEqual(shown["checkpoint"]["summary"], "second round")
        self.assertEqual(shown["previous_checkpoint"]["summary"], "first round")

    def test_admin_release_can_require_an_expired_lease(self):
        self.decide()
        self.post()
        self.claim("T-1", session="p00-download", lease_minutes=10)
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "client_primary", "release", "admin_agent", "T-1",
                      "--reason", "stale", "--if-expired")
        self.assertEqual(raised.exception.code, "task.state")
        old = (hub.dt.datetime.now(hub.dt.timezone.utc) - hub.dt.timedelta(hours=2)).replace(microsecond=0).isoformat()
        self.execute_state("UPDATE tasks SET last_heartbeat_at=? WHERE task_id='T-1'", (old,))
        self.call("--device", "client_primary", "release", "admin_agent", "T-1",
                  "--reason", "stale", "--if-expired")
        shown = self.call("--device", "client_primary", "show", "admin_agent", "T-1")["task"]
        self.assertEqual(shown["status"], "ready")
        self.assertIsNone(shown["claim_session"])

    def test_task_ids_cannot_escape_the_worktree_root(self):
        self.decide()
        for task_id in ("../escape", "a/b", ".", "..", ".hidden"):
            with self.assertRaises(hub.HubError) as raised:
                self.post(self.packet(task_id))
            self.assertEqual(raised.exception.code, "contract.invalid")

    def test_corrupt_contract_json_is_reported(self):
        self.decide()
        self.post()
        self.claim("T-1", session="p00-download")
        self.execute_state("UPDATE tasks SET contract_json='{' WHERE task_id='T-1'")
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "show", "worker_a", "T-1")
        self.assertEqual(raised.exception.code, "state.corrupt")

    def test_invalid_config_section_type_is_rejected(self):
        value = json.loads(self.config.read_text(encoding="utf-8"))
        value["execution"] = []
        self.config.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaises(hub.HubError) as raised:
            hub.run([*self.base, "--device", "authority", "status", "worker_a"])
        self.assertEqual(raised.exception.code, "config.invalid")

    def test_invalid_session_policy_is_rejected(self):
        self.configure(session_policy="sometimes")
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "status", "worker_a")
        self.assertEqual(raised.exception.code, "config.invalid")

    def test_audit_limit_is_bounded(self):
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "client_primary", "audit", "admin_agent", "--limit", "-1")
        self.assertEqual(raised.exception.code, "input.invalid")

    def test_close_keeps_durable_state_when_cleanup_fails(self):
        self.decide()
        self.post()
        claimed = self.claim("T-1")
        worktree = self.worktree("T-1")
        (worktree / "README.md").write_text("base\nclosed\n", encoding="utf-8")
        git(worktree, "add", "README.md")
        git(worktree, "commit", "-qm", "complete")
        commit = git(worktree, "rev-parse", "HEAD")
        result = json.dumps({"outcome": "completed", "summary": "done", "commit": commit,
                             "tests": ["pass"], "evidence": [f"commit:{commit}"]})
        self.call("--device", "authority", "submit", "worker_a", "T-1", "--result", result)
        self.call("--device", "client_primary", "review", "admin_agent", "T-1", "--action", "approve", "--note", "ok")
        git(self.repo, "merge", "--ff-only", "agenthub/T-1")
        merged = git(self.repo, "rev-parse", "HEAD")
        real_git = hub.git

        def failing_cleanup(config, *args, **kwargs):
            if args[:2] == ("worktree", "remove"):
                raise hub.HubError("git.error", "simulated cleanup failure")
            return real_git(config, *args, **kwargs)

        with mock.patch("agenthub.git_ops.git", side_effect=failing_cleanup):
            result = self.call("--device", "client_primary", "close", "admin_agent", "T-1",
                               "--merge-commit", merged, "--target-branch", "main", "--note", "integrated")
        self.assertEqual(result["warnings"][0]["code"], "cleanup.pending")
        shown = self.call("--device", "client_primary", "show", "admin_agent", "T-1")["task"]
        self.assertEqual(shown["status"], "closed")
        self.assertTrue(worktree.exists())
        _ = claimed

    def test_remote_proxy_forwards_the_session_and_text_flag(self):
        config = {
            "remote": {
                "enabled": True, "shell": "posix_sh", "ssh_host": "host",
                "project_root": "/repo", "launcher": ".agenthub/agenthub.sh", "ssh_options": [],
            },
            "execution": {}, "state_authority": {},
        }
        with mock.patch.object(hub.subprocess, "run") as run:
            run.return_value.returncode = 0
            hub.proxy_to_authority(
                config, "client", ["--device", "client", "--session", "s1", "next", "worker"], "s1", True,
            )
        command = run.call_args.args[0]
        self.assertTrue(command[-1].endswith("rpc -"))
        payload = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(payload["device"], "client")
        self.assertEqual(payload["session"], "s1")
        self.assertTrue(payload["text"])
        self.assertEqual(payload["argv"], ["next", "worker"])

    def test_lease_expiry_comparison_and_unknown_timestamp(self):
        import datetime as dt

        from agenthub import contracts

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 2, 1, 0, 59, 500000, tzinfo=tz)

        row = {"lease_seconds": 60, "last_heartbeat_at": "2026-12-02T01:00:00+00:00"}
        with mock.patch.object(contracts.dt, "datetime", Clock):
            lease = contracts.lease_state(row)
        self.assertFalse(lease["expired"])
        self.assertEqual(lease["remaining_seconds"], 1)
        row["last_heartbeat_at"] = "2026-12-02T01:00:00"
        unknown = contracts.lease_state(row)
        self.assertIsNone(unknown["expires_at"])
        self.assertFalse(unknown["expired"])


if __name__ == "__main__":
    unittest.main()
