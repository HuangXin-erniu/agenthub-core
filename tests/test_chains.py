from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import subprocess
import sys
from unittest.mock import patch

from support import ROOT, HubFixture, git


class ChainTests(HubFixture):
    def step(self, task_id, assignee="worker_a", **changes):
        task = self.packet(task_id, assignee, **changes)
        del task["decision_key"], task["base_commit"]
        return task

    def chain_post(self, *steps, chain_id="RUN-1", extra=()):
        spec = {
            "id": chain_id, "title": "Deliver the feature", "decision_key": "D-1",
            "target_branch": "main", "steps": list(steps),
        }
        return self.call("--device", "client_primary", "chain", "post", "planner_agent",
                         "--spec", json.dumps(spec), *extra)

    def chain_show(self, chain_id="RUN-1"):
        return self.call("--device", "client_primary", "chain", "show", "planner_agent", chain_id)["chain"]

    def chain_review(self, submission_id, agent="planner_agent", action="approve", fix=None):
        args = ["--device", "client_primary", "chain", "review", agent, "RUN-1", "--action", action,
                "--submission-id", str(submission_id), "--note", "review evidence"]
        if fix is not None:
            path = self.root / "fix.json"
            path.write_text(json.dumps(fix), encoding="utf-8")
            args.extend(["--fix", "@" + str(path)])
        return self.call(*args)

    def submit_args(self, task_id, commit, *, agent="worker_a", device="authority", session="window-a", gates=None):
        result = {
            "outcome": "completed", "commit": commit, "summary": f"{task_id} is ready",
            "tests": ["unit tests passed"], "evidence": ["check report"],
        }
        if gates is not None:
            result["gate_results"] = gates
        return ("--device", device, "--session", session, "submit", agent, task_id, "--result", json.dumps(result))

    def close_chain(self, strategy="ancestor"):
        return self.call("--device", "client_primary", "chain", "close", "admin_agent", "RUN-1",
                         "--merge-strategy", strategy, "--note", "verified integration")

    def test_single_agent_runs_three_steps_then_reviews_and_closes_once(self):
        self.add_agent("solo", ["executor", "decider"])
        self.configure(session_policy="required")
        self.decide()
        ordered = [("T-A", "a.txt"), ("T-B", "b.txt"), ("T-C", "c.txt")]
        chain = self.chain_post(*(self.step(task_id, "solo", allowed_paths=[name]) for task_id, name in ordered))
        self.assertEqual(chain["base_commit"], self.base_commit)
        previous = self.base_commit
        for index, (task_id, name) in enumerate(ordered):
            task = self.claim(task_id, "solo", session="window-a")["task"]
            self.assertEqual(task["chain"]["position"], index + 1)
            self.assertEqual(task["base_commit"], previous)
            if index:
                self.assertEqual(task["chain"]["previous"]["commit"], previous)
                self.assertTrue((self.worktree(task_id) / ordered[index - 1][1]).is_file())
            previous = self.commit_work(task_id, name, f"{task_id} completed\n")
            receipt = self.call(*self.submit_args(task_id, previous, agent="solo"))
            expected = ordered[index + 1][0] if index + 1 < len(ordered) else None
            self.assertEqual(receipt["chain"]["next_task_id"], expected)
            workspace = self.call("--device", "authority", "--session", "window-a", "context", "solo")
            self.assertEqual(workspace["review_queue"], [])
            self.assertEqual(workspace["concurrency"]["active"], 0)
            if expected:
                self.assertEqual(workspace["focus"]["id"], expected)
                self.assertEqual(workspace["chain_review_queue"], [])
                error = self.call_error("--device", "client_primary", "review", "planner_agent", task_id,
                                        "--action", "approve", "--note", "too early")
                self.assertEqual(error.code, "task.state")
            else:
                self.assertEqual([entry["id"] for entry in workspace["chain_review_queue"]], ["RUN-1"])

        data = self.chain_show()
        self.assertEqual(data["diff_stats"]["files_changed"], 3)
        self.assertEqual(data["head"], previous)
        self.assertEqual(data["head_branch"], "agenthub/T-C")
        self.assertEqual(data["steps"][0]["result"]["tests"], ["unit tests passed"])
        review = self.chain_review(data["tail_submission_id"], agent="solo")
        self.assertEqual(review["own_tasks"], ["T-A", "T-B", "T-C"])
        self.assertTrue(review["self_review"])
        error = self.call_error("--device", "client_primary", "chain", "close", "admin_agent", "RUN-1", "--note", "early")
        self.assertEqual(error.code, "git.error")
        self.assertEqual(git(self.repo, "rev-parse", "main"), self.base_commit)
        git(self.repo, "merge", "--ff-only", "agenthub/T-C")
        self.assertTrue(self.close_chain()["patch_verified"])
        self.assertEqual([step["status"] for step in self.chain_show()["steps"]], ["closed"] * 3)
        self.assertFalse(any(self.worktree(task_id).exists() for task_id in ("T-A", "T-B", "T-C")))
        actions = [event["action"] for event in self.events()]
        self.assertNotIn("task.review.approve", actions)
        self.assertEqual(actions.count("chain.review.approve"), 1)
        self.assertEqual(actions.count("chain.close"), 1)

    def test_waiting_window_sees_commit_and_cannot_double_claim(self):
        self.configure(session_policy="required")
        self.decide()
        self.chain_post(self.step("T-A"), self.step("T-B", "worker_b"))
        self.claim("T-A", device="client_primary", session="window-a")
        early = self.call_error("--device", "client_secondary", "--session", "window-b", "claim", "worker_b", "T-B")
        self.assertEqual(early.code, "dependency.unmet")
        wait_args = ["--device", "client_secondary", "--session", "window-b", "next", "worker_b", "--available", "--wait", "5"]
        with subprocess.Popen(
            [sys.executable, str(ROOT / "agent_hub.py"), *self.base, *wait_args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        ) as waiting:
            commit = self.commit_work("T-A")
            self.call(*self.submit_args("T-A", commit, device="client_primary"))
            out, err = waiting.communicate(timeout=10)
        self.assertEqual(waiting.returncode, 0, err)
        first = json.loads(out)["data"]["task"]
        self.assertEqual(first["id"], "T-B")
        self.assertEqual(first["chain"]["previous"]["tests"], ["unit tests passed"])

        def claim_process(session):
            return subprocess.Popen(
                [sys.executable, str(ROOT / "agent_hub.py"), *self.base,
                 "--device", "client_secondary", "--session", session, "claim", "worker_b", "T-B"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )

        with claim_process("window-b") as claimant, claim_process("window-c") as rival:
            responses = [proc.communicate(timeout=10) for proc in (claimant, rival)]
        self.assertEqual(sorted([claimant.returncode, rival.returncode]), [0, 2])
        winner = next(json.loads(out)["data"]["task"] for out, err in responses if out)
        self.assertEqual(winner["base_commit"], commit)
        self.assertEqual(len([e for e in self.events() if e["action"] == "task.claim" and e["entity_id"] == "T-B"]), 1)

    def test_wait_validation_and_timeout(self):
        self.decide()
        for flags in (("--wait", "1"), ("--available", "--wait", "61")):
            error = self.call_error("--device", "authority", "next", "worker_a", *flags)
            self.assertEqual(error.code, "input.invalid")
        self.assertIsNone(self.call("--device", "authority", "next", "worker_a", "--available", "--wait", "1")["task"])

    def test_independent_chains_can_run_at_the_same_time(self):
        self.decide()
        self.chain_post(self.step("T-A"))
        self.chain_post(self.step("T-B", "worker_b", allowed_paths=["b.txt"]), chain_id="RUN-2")
        first = self.claim("T-A", session="window-a")["task"]
        second = self.claim("T-B", "worker_b", device="client_secondary", session="window-b")["task"]
        self.assertEqual((first["status"], second["status"]), ("in_progress", "in_progress"))
        self.assertNotEqual(first["worktree_path"], second["worktree_path"])

    def test_wait_releases_the_snapshot_before_another_session_submits(self):
        from agenthub import cli, db

        self.decide()
        self.chain_post(self.step("T-A"), self.step("T-B", "worker_b"))
        self.claim("T-A", session="window-a")
        commit = self.commit_work("T-A")
        with contextlib.closing(db.connect(self.state)) as conn:
            def advance(_):
                self.assertFalse(conn.in_transaction)
                self.call(*self.submit_args("T-A", commit))

            with patch("agenthub.cli.time.sleep", side_effect=advance) as sleeping:
                result = cli._wait_for_next(conn, self.config_value(), "worker_b", "client_secondary", "window-b", 3)
            sleeping.assert_called_once()
        self.assertEqual(result["task"]["id"], "T-B")

    def test_ssh_expands_the_effective_chain_file_on_the_calling_device(self):
        from agenthub import rpc

        config = {"remote": {"ssh_host": "fixture", "project_root": "/fixture", "shell": "posix_sh"}}
        path = self.root / "payload.json"
        payload = json.dumps({"title": "跨设备接力"}, ensure_ascii=False)
        path.write_text(payload, encoding="utf-8")
        for command, flag in ((["chain", "post", "planner_agent"], "--spec"),
                              (["chain", "review", "planner_agent", "RUN-1"], "--fix")):
            with patch("agenthub.rpc.subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as invoke:
                rpc.proxy_to_authority(
                    config, "client_secondary", [*command, flag, "@absent.json", f"{flag}=@{path}"],
                    "window-b", False,
                )
            stream = io.TextIOWrapper(io.BytesIO(invoke.call_args.kwargs["input"]), encoding="utf-8")
            with stream, patch("agenthub.rpc.sys.stdin", stream):
                device, session, _, _, _, forwarded = rpc.rpc_argv("-")
            self.assertEqual((device, session), ("client_secondary", "window-b"))
            self.assertEqual(forwarded, [*command, f"{flag}={payload}"])

    def test_handoff_to_new_session_on_same_and_different_devices(self):
        self.configure(session_policy="required")
        self.decide()
        self.chain_post(self.step("T-A"))
        claimed = self.claim("T-A", session="window-a")["task"]
        progress = json.dumps({"summary": "done halfway", "next_step": "finish"})
        a = ("--device", "authority", "--session", "window-a")
        b = ("--device", "authority", "--session", "window-b")
        c = ("--device", "client_secondary", "--session", "window-c")
        handoff = ("handoff", "worker_a", "T-A", "--note", "shift change")
        before_checkpoint = self.call_error(*a, *handoff, "--to-device", "authority", "--to-session", "window-b")
        self.assertEqual(before_checkpoint.code, "task.state")
        self.call(*a, "checkpoint", "worker_a", "T-A", "--progress", progress)
        transferred = self.call(*a, *handoff, "--to-device", "authority", "--to-session", "window-b")
        self.assertEqual(transferred["session"], "window-b")
        for command in (
            ("heartbeat", "worker_a", "T-A"),
            ("checkpoint", "worker_a", "T-A", "--progress", progress),
            ("submit", "worker_a", "T-A", "--result", json.dumps({
                "outcome": "blocked", "summary": "blocked", "blocker": "blocked", "decision_needed": "help",
            })),
        ):
            self.assertEqual(self.call_error(*a, *command).code, "task.session")
        self.call(*b, "checkpoint", "worker_a", "T-A", "--progress", progress)
        self.call(*b, *handoff, "--to-device", "client_secondary", "--to-session", "window-c")
        resumed = self.call(*c, "next", "worker_a")["task"]
        self.assertEqual(resumed["worktree_path"], claimed["worktree_path"])
        self.assertEqual(resumed["checkpoint"]["summary"], "done halfway")
        self.assertEqual(resumed["claim_session"], "window-c")

    def test_failed_check_and_blocked_outcome_hold_the_next_step(self):
        self.decide()
        gate = {"id": "test", "metric": "passing_tests", "operator": ">=", "threshold": 1}
        self.chain_post(self.step("T-A", gates=[gate]), self.step("T-B"))
        self.claim("T-A", session="window-a")
        commit = self.commit_work("T-A")
        self.assertEqual(self.call_error(*self.submit_args("T-A", commit, gates={"test": 0})).code, "gate.failed")
        blocked = self.call("--device", "authority", "--session", "window-a", "submit", "worker_a", "T-A",
                            "--result", json.dumps({"outcome": "blocked", "summary": "blocked",
                                                    "blocker": "missing fixture", "decision_needed": "supply fixture"}))
        self.assertEqual(blocked["chain"]["status"], "blocked")
        self.assertIsNone(self.claim()["task"])
        self.assertEqual(self.chain_show()["steps"][0]["result"]["blocker"], "missing fixture")
        self.call("--device", "client_primary", "review", "planner_agent", "T-A", "--action", "rework", "--note", "ready")
        self.claim("T-A", session="window-a")
        self.assertEqual(self.call(*self.submit_args("T-A", commit, gates={"test": 1}))["chain"]["next_task_id"], "T-B")

    def test_submission_and_advancement_roll_back_together(self):
        self.decide()
        self.chain_post(self.step("T-A"), self.step("T-B"))
        self.claim("T-A", session="window-a")
        commit = self.commit_work("T-A")
        with contextlib.closing(self.database()) as conn, conn:
            conn.execute(
                "CREATE TRIGGER reject_submit BEFORE INSERT ON events WHEN NEW.action='task.submit.completed' "
                "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.call(*self.submit_args("T-A", commit))
        with contextlib.closing(self.database()) as conn, conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT base_commit FROM tasks WHERE task_id='T-B'").fetchone()[0], self.base_commit)
            conn.execute("DROP TRIGGER reject_submit")
        self.assertEqual(self.call(*self.submit_args("T-A", commit))["chain"]["next_task_id"], "T-B")

    def test_rework_appends_to_tail_and_checks_participation_on_any_step(self):
        self.add_agent("hybrid", ["executor", "decider"], self_review="forbid")
        self.decide()
        self.chain_post(self.step("T-A", "hybrid"), self.step("T-B", allowed_paths=["b.txt"]))
        self.claim("T-A", "hybrid", session="window-a")
        first = self.commit_work("T-A")
        self.call(*self.submit_args("T-A", first, agent="hybrid"))
        self.claim("T-B", session="window-a")
        second = self.commit_work("T-B", "b.txt")
        tail = self.call(*self.submit_args("T-B", second))["submission_id"]
        attempted = self.call_error(
            "--device", "client_primary", "chain", "review", "hybrid", "RUN-1",
            "--action", "approve", "--submission-id", str(tail), "--note", "self",
        )
        self.assertEqual(attempted.code, "identity.permission")
        self.chain_review(tail, action="rework", fix=self.step("T-FIX", allowed_paths=["README.md"]))
        fix = self.claim("T-FIX", session="window-a")["task"]
        self.assertEqual(fix["base_commit"], second)
        last = self.commit_work("T-FIX", text="base\ncorrected\n")
        new_tail = self.call(*self.submit_args("T-FIX", last))["submission_id"]
        stale = self.call_error(
            "--device", "client_primary", "chain", "review", "planner_agent", "RUN-1",
            "--action", "approve", "--submission-id", str(tail), "--note", "stale",
        )
        self.assertEqual(stale.code, "chain.state")
        self.assertFalse(self.chain_review(new_tail)["self_review"])
        checked = self.chain_show()["steps"]
        self.assertEqual([step["result"]["commit"] for step in checked], [first, second, last])

    def test_chain_rework_keeps_prior_reservation_when_correction_conflicts(self):
        self.decide()
        self.chain_post(self.step("T-A"))
        self.claim("T-A", session="window-a")
        tail = self.call(*self.submit_args("T-A", self.commit_work("T-A")))["submission_id"]

        self.post(self.packet("T-OTHER", "worker_b", allowed_paths=["extra.txt"], allow_path_overlap=False))
        other = self.claim("T-OTHER", "worker_b", session="window-b")["task"]
        self.call("--device", "authority", "--session", "window-b", "release", "worker_b", "T-OTHER",
                  "--reason", "resume later")

        fix = self.step("T-FIX", allowed_paths=["extra.txt"])
        error = self.call_error(
            "--device", "client_primary", "chain", "review", "planner_agent", "RUN-1",
            "--action", "rework", "--submission-id", str(tail), "--note", "review evidence",
            "--fix", json.dumps(fix),
        )
        self.assertEqual(error.code, "path.overlap")
        self.assertEqual(error.details["conflicts"], [
            {"task_id": "T-OTHER", "path": "extra.txt", "held_path": "extra.txt"},
        ])
        chain = self.chain_show()
        self.assertEqual(chain["status"], "review")
        self.assertEqual(chain["tail_submission_id"], tail)
        self.assertEqual([step["id"] for step in chain["steps"]], ["T-A"])
        resumed = self.claim("T-OTHER", "worker_b", session="window-c")["task"]
        self.assertEqual(resumed["worktree_path"], other["worktree_path"])

        self.call("--device", "client_primary", "cancel", "admin_agent", "T-OTHER", "--reason", "done for now")
        self.assertEqual(self.chain_review(tail, action="rework", fix=fix)["next_task_id"], "T-FIX")

    def test_batch_preview_and_failed_publication_leave_no_rows(self):
        value = self.config_value()
        value["task_naming"] = {"task_pattern": r"T-(?P<seq>\d{3})",
                                "chain_pattern": r"CH-(?P<seq>\d{3})", "seq_digits": 3}
        self.write_config(value)
        self.decide()
        first = self.step("T-001", chain_id="CH-001", allow_path_overlap=False)
        second = self.step("T-002", chain_id="CH-002", allow_path_overlap=False)
        self.assertTrue(self.chain_post(first, second, extra=("--dry-run",))["dry_run"])
        invalid = {"id": "RUN-1", "title": "test", "decision_key": "D-1",
                   "target_branch": "main", "steps": [first, second | {"id": "T-003"}]}
        error = self.call_error("--device", "client_primary", "chain", "post", "planner_agent",
                                "--spec", json.dumps(invalid))
        self.assertEqual(error.code, "contract.invalid")
        with contextlib.closing(self.database()) as conn:
            for table in ("tasks", "task_chains", "task_chain_steps"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.chain_post(first, second)["steps"], ["T-001", "T-002"])

    def test_squash_close_verifies_chain_patch_instead_of_each_intermediate_diff(self):
        self.decide()
        self.chain_post(self.step("T-A"), self.step("T-B"))
        for task_id, text in (("T-A", "intermediate\n"), ("T-B", "final\n")):
            self.claim(task_id, session="window-a")
            commit = self.commit_work(task_id, text=text)
            receipt = self.call(*self.submit_args(task_id, commit))
        self.chain_review(receipt["submission_id"])
        git(self.repo, "merge", "--squash", "agenthub/T-B")
        git(self.repo, "commit", "-qm", "integrate chain")
        self.assertTrue(self.close_chain("squash")["patch_verified"])
        self.assertEqual(self.chain_show()["head"], commit)

    def test_rebase_close_accepts_the_approved_patch_on_an_advanced_target(self):
        self.decide()
        self.chain_post(self.step("T-A"))
        self.claim("T-A", session="window-a")
        submitted = self.call(*self.submit_args("T-A", self.commit_work("T-A")))
        self.chain_review(submitted["submission_id"])
        git(self.repo, "commit", "--allow-empty", "-qm", "advance target")
        git(self.repo, "cherry-pick", "agenthub/T-A")
        self.assertTrue(self.close_chain("rebase")["patch_verified"])

    def test_cancel_preserves_worktrees_and_cancels_all_members(self):
        self.decide()
        self.chain_post(self.step("T-A"), self.step("T-B"))
        self.claim("T-A", session="window-a")
        worktree = self.worktree("T-A")
        (worktree / "wip.txt").write_text("local progress", encoding="utf-8")
        bad = self.call_error("--device", "client_primary", "cancel", "admin_agent", "T-A", "--reason", "stop")
        self.assertEqual(bad.code, "task.state")
        result = self.call("--device", "client_primary", "chain", "cancel", "admin_agent", "RUN-1", "--reason", "stop")
        self.assertEqual(result["steps"], ["T-A", "T-B"])
        self.assertEqual(self.chain_show()["status"], "cancelled")
        self.assertEqual((worktree / "wip.txt").read_text(encoding="utf-8"), "local progress")
        self.assertIsNone(self.claim()["task"])
