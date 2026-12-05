from __future__ import annotations

import json
import unittest
from unittest import mock

from support import HubFixture


class AciOutputTests(HubFixture):
    def test_compact_outputs_single_line_lossless_json(self):
        self.decide()
        self.post()
        pretty = self.cli("--device", "client_primary", "status", "admin_agent")
        compact = self.cli("--compact", "--device", "client_primary", "status", "admin_agent")
        self.assertEqual(pretty.returncode, 0, pretty.stderr)
        self.assertEqual(compact.returncode, 0, compact.stderr)
        self.assertGreater(len(pretty.stdout.splitlines()), 1)
        self.assertEqual(len(compact.stdout.strip().splitlines()), 1)
        self.assertEqual(json.loads(pretty.stdout), json.loads(compact.stdout))

    def test_view_summary_trims_verbose_fields(self):
        self.decide()
        self.post()
        self.claim("T-1")
        self.submit_completed("T-1")

        full_ctx = self.call("--device", "client_primary", "context", "admin_agent")
        sum_ctx = self.call("--device", "client_primary", "context", "admin_agent", "--view", "summary")
        self.assertIn("rationale", full_ctx["decisions"][0])
        self.assertNotIn("rationale", sum_ctx["decisions"][0])

        full_show = self.call("--device", "client_primary", "show", "admin_agent", "T-1")
        sum_show = self.call("--device", "client_primary", "show", "admin_agent", "T-1", "--view", "summary")
        self.assertIn("evidence", full_show["submissions"][0]["result"])
        self.assertNotIn("evidence", sum_show["submissions"][0]["result"])
        self.assertIn("diff_stats", sum_show["submissions"][0]["result"])
        self.assertNotIn("base_commit", sum_show["task"])
        self.assertIn("objective", sum_show["task"]["contract"])

        sum_status = self.call("--device", "client_primary", "status", "admin_agent", "--view", "summary")
        self.assertNotIn("lease", sum_status["tasks"][0])
        self.assertIn("status", sum_status["tasks"][0])

    def test_task_summary_skips_full_view_probes(self):
        from agenthub import git_ops, queries

        self.add_agent("hybrid", ["executor", "decider"], devices=["authority"])
        self.decide()
        self.post(self.packet(assignee="hybrid"))
        self.claim_task(agent="hybrid", session="window")
        prefix = ("--device", "authority", "--session", "window")
        self.call(*prefix, "checkpoint", "hybrid", "T-1", "--progress",
                  json.dumps({"summary": "in progress", "next_step": "continue"}))
        full = self.call(*prefix, "show", "hybrid", "T-1")
        with (
            mock.patch("agenthub.contracts.dependents_of") as dependents,
            mock.patch("agenthub.contracts.dependency_freshness") as freshness,
            mock.patch("agenthub.queries.previous_checkpoint") as previous,
            mock.patch("agenthub.git_ops.git", wraps=git_ops.git) as git,
        ):
            shown = self.call(*prefix, "show", "hybrid", "T-1", "--view", "summary")
            git.assert_not_called()
            context = self.call(*prefix, "context", "hybrid", "--view", "summary")
        dependents.assert_not_called()
        freshness.assert_not_called()
        previous.assert_not_called()
        self.assertTrue(git.call_args_list)
        self.assertTrue(all("cwd" not in call.kwargs for call in git.call_args_list))
        self.assertEqual(shown["task"], queries._summarize_packet(full["task"]))
        self.assertEqual(context["focus"], shown["task"])

    def test_error_hints_surface_in_json_and_text_modes(self):
        self.decide()
        self.post()
        self.claim("T-1", session="win-a")

        # Session mismatch provides hint
        json_err = self.cli(
            "--device", "authority", "--session", "win-b",
            "checkpoint", "worker_a", "T-1",
            "--progress", json.dumps({"summary": "s", "next_step": "n"}),
        )
        self.assertEqual(json_err.returncode, 2)
        payload = json.loads(json_err.stderr)
        self.assertEqual(payload["error"]["code"], "task.session")
        self.assertIn("win-a", payload["error"]["hint"])

        text_err = self.cli(
            "--text", "--device", "authority", "--session", "win-b",
            "checkpoint", "worker_a", "T-1",
            "--progress", json.dumps({"summary": "s", "next_step": "n"}),
        )
        self.assertIn("Hint:", text_err.stderr)

        # Handoff without checkpoint provides hint
        handoff_err = self.cli(
            "--device", "authority", "--session", "win-a",
            "handoff", "worker_a", "T-1", "--to-device", "client_primary", "--note", "move",
        )
        self.assertEqual(handoff_err.returncode, 2)
        self.assertIn("checkpoint", json.loads(handoff_err.stderr)["error"]["hint"])


if __name__ == "__main__":
    unittest.main()
