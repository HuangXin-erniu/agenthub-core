from __future__ import annotations

import contextlib
import json
import sqlite3
import unittest
from unittest import mock

from support import HubFixture, git, hub


class HarnessGitTests(HubFixture):
    def _approve_task(self, task_id: str = "T-1", path: str = "README.md", text: str = "base\nchange\n") -> str:
        self.claim(task_id)
        commit = self.commit_work(task_id, path=path, text=text, message=f"work {task_id}")
        result = {
            "outcome": "completed",
            "summary": f"done {task_id}",
            "commit": commit,
            "tests": ["unit"],
            "evidence": [f"commit:{commit}"],
        }
        self.call("--device", "authority", "submit", "worker_a", task_id, "--result", json.dumps(result))
        self.call("--device", "client_primary", "review", "admin_agent", task_id, "--action", "approve", "--note", "ok")
        return commit

    def test_submit_records_mechanical_diff_stats_and_rejects_client_spoof(self):
        self.decide()
        self.post()
        self.claim("T-1")
        commit = self.commit_work("T-1", path="README.md", text="base\nline1\nline2\n")
        spoofed = {
            "outcome": "completed",
            "summary": "done",
            "commit": commit,
            "tests": ["unit"],
            "evidence": [f"commit:{commit}"],
            "diff_stats": {"files_changed": 99, "insertions": 0, "deletions": 0, "files": []},
        }
        with self.assertRaises(hub.HubError) as raised:
            self.call("--device", "authority", "submit", "worker_a", "T-1", "--result", json.dumps(spoofed))
        self.assertEqual(raised.exception.code, "contract.invalid")

        valid = {k: v for k, v in spoofed.items() if k != "diff_stats"}
        self.call("--device", "authority", "submit", "worker_a", "T-1", "--result", json.dumps(valid))
        shown = self.call("--device", "client_primary", "show", "admin_agent", "T-1")
        stats = shown["submissions"][0]["result"]["diff_stats"]
        self.assertEqual(stats["files_changed"], 1)
        self.assertEqual(stats["insertions"], 2)
        self.assertEqual(stats["deletions"], 0)
        self.assertEqual(stats["files"][0]["path"], "README.md")

    def test_close_squash_exact_patch_and_allow_diverged(self):
        self.decide()
        self.post()
        self._approve_task("T-1", text="base\nsquash line\n")

        # Squash merge onto main (not an ancestor of task commit!)
        git(self.repo, "merge", "--squash", "agenthub/T-1")
        git(self.repo, "commit", "-qm", "squash T-1")
        squash_commit = git(self.repo, "rev-parse", "HEAD")

        # Default ancestor strategy rejects squash commit with hint
        with self.assertRaises(hub.HubError) as raised:
            self.call(
                "--device", "client_primary", "close", "admin_agent", "T-1",
                "--merge-commit", squash_commit, "--target-branch", "main", "--note", "squash",
            )
        self.assertEqual(raised.exception.code, "git.error")
        self.assertIn("squash", raised.exception.hint or "")

        closed = self.call(
            "--device", "client_primary", "close", "admin_agent", "T-1",
            "--merge-commit", squash_commit, "--target-branch", "main",
            "--merge-strategy", "squash", "--note", "squash ok",
        )
        self.assertEqual(closed["merge_strategy"], "squash")
        self.assertTrue(closed["patch_verified"])
        self.assertEqual(closed["warnings"], [])

        # Now test diverged squash merge requiring --allow-diverged
        new_base = git(self.repo, "rev-parse", "HEAD")
        self.post(self.packet("T-2", base_commit=new_base, allowed_paths=["README.md"]))
        self._approve_task("T-2", text="base\nsquash line\nsecond feature\n")
        (self.repo / "README.md").write_text("base\nsquash line\nsecond feature adjusted\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-qm", "diverged squash T-2")
        diverged_commit = git(self.repo, "rev-parse", "HEAD")

        with self.assertRaises(hub.HubError) as div_err:
            self.call(
                "--device", "client_primary", "close", "admin_agent", "T-2",
                "--merge-commit", diverged_commit, "--target-branch", "main",
                "--merge-strategy", "squash", "--note", "squash diverged",
            )
        self.assertEqual(div_err.exception.code, "git.error")
        self.assertIn("--allow-diverged", div_err.exception.hint or "")

        closed_div = self.call(
            "--device", "client_primary", "close", "admin_agent", "T-2",
            "--merge-commit", diverged_commit, "--target-branch", "main",
            "--merge-strategy", "squash", "--allow-diverged", "--note", "conflict resolved",
        )
        self.assertFalse(closed_div["patch_verified"])
        audit = self.call("--device", "client_primary", "audit", "admin_agent", "--entity", "T-2", "--action", "task.close")
        detail = audit["events"][0]["detail"]
        self.assertEqual(detail["merge_strategy"], "squash")
        self.assertTrue(detail["diverged"])
        self.assertTrue(detail["allow_diverged"])

    def test_close_rebase_verifies_cherry_patch_ids(self):
        self.decide()
        self.post(self.packet("T-R1", allowed_paths=["README.md", "other.txt"]))
        self._approve_task("T-R1", path="other.txt", text="new file\n")

        # Advance main independently so rebase produces a new commit hash with identical patch-id
        (self.repo / "README.md").write_text("base\nmain advance\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-qm", "advance main")
        git(self.repo, "cherry-pick", "agenthub/T-R1")
        rebased_head = git(self.repo, "rev-parse", "HEAD")

        closed = self.call(
            "--device", "client_primary", "close", "admin_agent", "T-R1",
            "--merge-commit", rebased_head, "--target-branch", "main",
            "--merge-strategy", "rebase", "--note", "rebased",
        )
        self.assertEqual(closed["merge_strategy"], "rebase")
        self.assertTrue(closed["patch_verified"])

    def test_prune_retry_reclaims_branch_after_verified_squash(self):
        self.decide()
        self.post()
        self._approve_task()
        git(self.repo, "merge", "--squash", "agenthub/T-1")
        git(self.repo, "commit", "-qm", "squash T-1")
        head = git(self.repo, "rev-parse", "HEAD")
        with mock.patch("agenthub.git_ops.remove_verified_branch", return_value=False):
            result = self.call("--device", "client_primary", "close", "admin_agent", "T-1",
                               "--merge-commit", head, "--target-branch", "main",
                               "--merge-strategy", "squash", "--note", "verified")
        self.assertEqual(result["warnings"][0]["code"], "cleanup.pending")
        self.assertFalse(self.worktree("T-1").exists())
        unrelated = self.worktrees / "unregistered"
        git(self.repo, "worktree", "add", "--detach", str(unrelated))
        report = self.call("--device", "client_primary", "prune", "admin_agent", "--apply")
        self.assertEqual(report["removed"], 1)
        self.assertTrue(unrelated.is_dir())
        self.assertNotIn("refs/heads/agenthub/T-1", git(self.repo, "show-ref"))

    def test_rebase_rejects_approved_effect_reverted_on_target(self):
        self.decide()
        self.post()
        self._approve_task()
        git(self.repo, "cherry-pick", "agenthub/T-1")
        integrated = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "revert", "--no-edit", integrated)
        head = git(self.repo, "rev-parse", "HEAD")
        error = self.call_error(
            "--device", "client_primary", "close", "admin_agent", "T-1",
            "--merge-commit", head, "--target-branch", "main", "--merge-strategy", "rebase", "--note", "reverted",
        )
        self.assertEqual(error.code, "git.error")
        self.assertTrue(self.worktree("T-1").is_dir())

    def test_close_requires_approval_that_belongs_to_the_task(self):
        self.decide()
        self.post()
        approved = self._approve_task()
        self.post(self.packet("T-2"))
        self._approve_task("T-2", text="base\nother task\n")
        git(self.repo, "merge", "--ff-only", "agenthub/T-1")
        with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
            other = conn.execute("SELECT approved_submission_id FROM tasks WHERE task_id='T-2'").fetchone()[0]
        for bad_id in (other, None):
            with contextlib.closing(sqlite3.connect(self.state)) as conn, conn:
                conn.execute("UPDATE tasks SET approved_submission_id=? WHERE task_id='T-1'", (bad_id,))
            error = self.call_error(
                "--device", "client_primary", "close", "admin_agent", "T-1",
                "--merge-commit", approved, "--target-branch", "main", "--note", "approval missing",
            )
            self.assertEqual(error.code, "task.state")
            self.assertTrue(self.worktree("T-1").exists())


if __name__ == "__main__":
    unittest.main()
