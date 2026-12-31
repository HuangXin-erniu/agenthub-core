from __future__ import annotations

import json
import subprocess
import sys
from contextlib import closing
from unittest import mock

from support import ROOT, HubFixture, git


class WorkTests(HubFixture):
    def prepare(self, *, unlimited=False):
        config = self.config_value()
        config["execution"]["default_executor"] = "worker_a"
        if unlimited:
            del config["execution"]["max_active_tasks_per_executor"]
        else:
            config["execution"]["max_active_tasks_per_executor"] = 3
        self.write_config(config)

    def brief(self, goal, *paths):
        options = [flag for path in paths for flag in ("--path", path)]
        return self.call(
            "--device", "client_primary", "--agent", "planner_agent", "post", "--goal", goal,
            "--acceptance", "The requested change is checked", *options,
        )["id"]

    def start_args(self, session, device="authority"):
        return ("--device", device, "--agent", "worker_a", "--session", session, "start")

    def finish(self, handle, *args, device="authority"):
        return self.call("--device", device, "--agent", "worker_a", "submit", "--work", handle, *args)

    def test_one_post_start_and_submit_with_known_scope(self):
        self.prepare()
        task_id = self.brief("Improve the README", "README.md")
        claimed = self.call(*self.start_args("window"))
        self.assertEqual(claimed["status"], "working")
        self.assertEqual(claimed["task"]["id"], task_id)
        self.assertEqual(claimed["task"]["acceptance"], ["The requested change is checked"])
        self.assertEqual(self.call(*self.start_args("window"))["work"], claimed["work"])
        self.assertEqual(self.call(*self.start_args("window"), "--work", claimed["work"])["work"], claimed["work"])
        self.commit_work(task_id)
        result = self.finish(claimed["work"])
        self.assertEqual(result["status"], "review")
        shown = self.call("--device", "client_primary", "show", "planner_agent", task_id)["task"]
        self.assertEqual(shown["result"]["commit"], git(self.worktree(task_id), "rev-parse", "HEAD"))

    def test_open_windows_plan_then_declare_non_overlapping_scopes(self):
        self.prepare()
        first, second = self.brief("Change parser docs"), self.brief("Write separate tests")
        plans = [self.call(*self.start_args(session)) for session in ("first", "second")]
        self.assertEqual([plan["task"]["id"] for plan in plans], [first, second])
        self.assertTrue(all(plan["status"] == "planning" for plan in plans))
        self.assertFalse(self.worktree(first).exists())
        self.assertFalse(self.worktree(second).exists())
        for plan, path in zip(plans, ("README.md", "tests/parser.py"), strict=True):
            claimed = self.call(*self.start_args(plan["session"]), "--work", plan["work"], "--path", path)
            self.assertEqual(claimed["status"], "working")
            self.assertEqual(claimed["task"]["paths"], [path])
            self.assertEqual(claimed["work"], plan["work"])

    def test_overlapping_brief_waits_and_starts_at_fresh_integration(self):
        self.prepare()
        a = self.brief("First README change", "README.md")
        b = self.brief("Second README change", "README.md")
        c = self.brief("Independent source change", "src/tool.py")
        first = self.call(*self.start_args("first"))
        self.assertEqual(first["task"]["id"], a)
        blocked = self.call(*self.start_args("waiting"), b)
        self.assertEqual(blocked["status"], "waiting")
        self.assertEqual(blocked["blocked"][0]["conflicts"][0]["task_id"], a)
        second = self.call(*self.start_args("second"))
        self.assertEqual(second["task"]["id"], c)
        self.assertFalse(self.worktree(b).exists())
        commit = self.commit_work(a)
        receipt = self.finish(first["work"])
        queue = self.call("--device", "client_primary", "status", "planner_agent")["review_queue"]
        self.assertEqual(queue[0]["id"], a)
        self.assertEqual(self.call(*self.start_args("waiting"), b)["status"], "waiting")
        review = ("--device", "client_primary", "--agent", "planner_agent", "review", "--task", a, "--action", "approve")
        stale = self.call_error(*review, "--submission-id", str(receipt["submission_id"] + 1))
        self.assertEqual(stale.code, "task.state")
        self.call(*review, "--submission-id", str(receipt["submission_id"]))
        git(self.repo, "merge", "--ff-only", f"agenthub/{a}")
        self.assertTrue(self.call("--device", "client_primary", "--agent", "admin_agent",
                                  "close", "--task", a)["patch_verified"])
        waiting = self.call(*self.start_args("waiting"), b)
        self.assertEqual(waiting["task"]["base_commit"], commit)
        self.assertEqual((self.worktree(b) / "README.md").read_text(encoding="utf-8"), "base\nchange\n")

    def test_legacy_claim_respects_the_current_planning_window(self):
        self.prepare()
        a = self.brief("First README change", "README.md")
        b = self.brief("Inspect the docs")
        self.call(*self.start_args("first"), a)
        plan = self.call(*self.start_args("planner"), b)
        waiting = self.call(*self.start_args("planner"), "--work", plan["work"], "--path", "README.md")
        self.assertEqual(waiting["status"], "waiting")
        c = self.brief("Independent change", "src/tool.py")
        legacy = ("--device", "authority", "--session", "legacy", "claim", "worker_a")
        self.assertEqual(self.call_error(*legacy, b).code, "task.session")
        claim = self.call(*legacy)
        self.assertEqual(claim["skipped"], [{"task_id": b, "reason": "planning.owned"}])
        self.assertEqual(claim["task"]["id"], c)
        self.assertFalse(self.worktree(b).exists())

    def test_capacity_wait_preserves_the_planning_windows_new_scope(self):
        self.prepare()
        self.configure(max_active_tasks_per_executor=1)
        task = self.brief("Plan the second change")
        plan = self.call(*self.start_args("planner"), task)
        first = self.brief("Use the only slot", "first.txt")
        active = self.call(*self.start_args("first"), first)

        def free_slot(_seconds):
            self.assertFalse(self.worktree(task).exists())
            self.call("--device", "authority", "--agent", "worker_a", "release",
                      "--work", active["work"], "--reason", "free the slot")

        with mock.patch("agenthub.work.time.sleep", side_effect=free_slot) as sleep:
            result = self.call(*self.start_args("planner"), "--work", plan["work"],
                               "--path", "second.txt", "--wait", "30")
        sleep.assert_called_once()
        self.assertEqual(result["status"], "working")
        self.assertEqual(result["work"], plan["work"])
        self.assertEqual(result["task"]["paths"], ["second.txt"])

    def test_ready_queries_respect_the_planning_session_and_device(self):
        self.prepare()
        first = self.brief("Use the shared file", "first.txt")
        draft = self.brief("Inspect the shared file")
        active = self.call(*self.start_args("first"), first)
        plan = self.call(*self.start_args("planner"), draft)
        waiting = self.call(*self.start_args("planner"), "--work", plan["work"], "--path", "first.txt")
        self.assertEqual(waiting["status"], "waiting")
        self.call(*self.start_args("first"), "--work", active["work"], "--path", "moved.txt")
        other = self.brief("Independent change", "other.txt")

        for device, session in (("authority", "other"), ("client_primary", "planner")):
            with self.subTest(device=device, session=session):
                prefix = ("--device", device, "--session", session)
                available = self.call(*prefix, "next", "worker_a", "--available")
                context = self.call(*prefix, "context", "worker_a")
                self.assertEqual(available["task"]["id"], other)
                self.assertEqual(context["focus"]["id"], other)
                self.assertEqual(available["excluded"][0]["reason"], "planning.owned")
                self.assertEqual(context["excluded"], available["excluded"])
        owned = self.call("--device", "authority", "--session", "planner", "next", "worker_a", "--available")
        self.assertEqual(owned["task"]["id"], draft)
        self.assertEqual(self.call(*self.start_args("planner"))["work"], plan["work"])

    def test_parallel_without_the_former_32_window_ceiling(self):
        self.prepare(unlimited=True)
        handles = set()
        for number in range(33):
            task_id = self.brief(f"Independent change {number}", f"file-{number}.txt")
            active = self.call(*self.start_args(f"window-{number}"))
            self.assertEqual(active["task"]["id"], task_id)
            handles.add(active["work"])
        self.assertEqual(len(handles), 33)
        self.assertEqual(self.call(*self.start_args("available"))["concurrency"], {"active": 33, "limit": None})

    def test_windows_race_for_one_brief(self):
        self.prepare()
        task = self.brief("Change one file", "README.md")

        def open_window(name):
            return subprocess.Popen(
                [sys.executable, str(ROOT / "agent_hub.py"), *self.base, *self.start_args(name)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )

        with open_window("a") as one, open_window("b") as two:
            replies = [process.communicate(timeout=60) for process in (one, two)]
        self.assertEqual((one.returncode, two.returncode), (0, 0), replies)
        states = [json.loads(out)["data"] for out, _ in replies]
        self.assertEqual(sorted(item["status"] for item in states), ["idle", "working"])
        self.assertEqual([item["task"]["id"] for item in states if item["task"]], [task])

    def test_atomic_handoff_replaces_handle_and_preserves_progress(self):
        self.prepare()
        task_id = self.brief("Edit the README", "README.md")
        active = self.call(*self.start_args("original"))
        transfer = self.call(
            "--device", "authority", "--agent", "worker_a", "handoff", "--work", active["work"],
            "--to-device", "client_secondary", "--summary", "Draft in place", "--next-step", "Verify draft",
        )
        self.assertNotEqual(transfer["work"], active["work"])
        for command, handle in (("submit", active["work"]), ("release", transfer["work"])):
            options = ("--reason", "another window") if command == "release" else ()
            denied = self.call_error("--device", "authority", "--agent", "worker_a",
                                     command, "--work", handle, *options)
            self.assertEqual(denied.code, "work.inactive")
        resumed = self.call(*self.start_args(transfer["session"], "client_secondary"), "--work", transfer["work"])
        self.assertEqual(resumed["task"]["worktree_path"], active["task"]["worktree_path"])
        self.assertEqual(resumed["task"]["checkpoint"]["next_step"], "Verify draft")
        self.commit_work(task_id)
        self.assertEqual(self.finish(transfer["work"], device="client_secondary")["status"], "review")

    def test_short_chain_reserves_future_step_paths_until_integrated(self):
        self.prepare()
        brief = {"goal": "Deliver a coherent change", "steps": [
            {"goal": "First change", "acceptance": ["The first file exists"], "paths": ["first.txt"]},
            {"goal": "Second change", "acceptance": ["The second file exists"], "paths": ["second.txt"]},
        ]}
        brief_path = self.root / "chain.json"
        brief_path.write_text(json.dumps(brief), encoding="utf-8")
        posted = self.call("--device", "client_primary", "--agent", "planner_agent", "chain", "post",
                           "--brief", "@" + str(brief_path))
        a, b = posted["steps"]
        outsider = self.brief("An overlapping standalone task", "second.txt")
        first = self.call(*self.start_args("chain"), a)
        self.assertEqual(self.call(*self.start_args("other"), outsider)["status"], "waiting")
        prior = self.commit_work(a, "first.txt")
        self.assertEqual(self.finish(first["work"])["chain"]["next_task_id"], b)
        following = self.call(*self.start_args("chain"), b)
        self.assertEqual(following["task"]["base_commit"], prior)
        self.assertEqual(following["task"]["chain"]["previous"]["commit"], prior)
        self.commit_work(b, "second.txt")
        tail = self.finish(following["work"])
        self.call("--device", "client_primary", "--agent", "planner_agent", "review",
                  "--chain", posted["id"], "--action", "approve", "--submission-id", str(tail["submission_id"]))
        git(self.repo, "merge", "--ff-only", f"agenthub/{b}")
        self.assertTrue(self.call("--device", "client_primary", "--agent", "admin_agent", "close",
                                  "--chain", posted["id"])["patch_verified"])
        self.assertEqual(self.call(*self.start_args("other"), outsider)["task"]["id"], outsider)

    def test_released_planning_draft_releases_its_proposed_scope(self):
        self.prepare()
        first = self.brief("First unspecified change")
        second = self.brief("Second unspecified change")
        first_plan = self.call(*self.start_args("first"))
        second_plan = self.call(*self.start_args("second"))
        self.assertEqual((first_plan["status"], second_plan["status"]), ("planning", "planning"))
        claimed = self.call(
            *self.start_args("first"), "--work", first_plan["work"], "--path", "README.md",
        )
        self.assertEqual((claimed["status"], claimed["task"]["id"]), ("working", first))
        waiting = self.call(
            *self.start_args("second"), "--work", second_plan["work"], "--path", "README.md",
        )
        self.assertEqual(waiting["status"], "waiting")
        released = self.call(
            "--device", "authority", "--agent", "worker_a", "release", "--work", second_plan["work"],
            "--reason", "discard the proposed plan",
        )
        self.assertEqual((released["task_id"], released["status"]), (second, "ready"))
        replanned = self.call(*self.start_args("fresh"), second)
        self.assertEqual((replanned["status"], replanned["task"]["id"]), ("planning", second))
        working = self.call(
            *self.start_args("fresh"), "--work", replanned["work"], "--path", "src/second.py",
        )
        self.assertEqual((working["status"], working["task"]["paths"]), ("working", ["src/second.py"]))

    def test_expired_planning_handle_does_not_keep_its_proposed_scope(self):
        self.prepare()
        self.brief("First unspecified change")
        second = self.brief("Second unspecified change")
        first_plan = self.call(*self.start_args("first"))
        second_plan = self.call(*self.start_args("second"))
        self.call(*self.start_args("first"), "--work", first_plan["work"], "--path", "README.md")
        waiting = self.call(
            *self.start_args("second"), "--work", second_plan["work"], "--path", "README.md",
        )
        self.assertEqual(waiting["status"], "waiting")
        with closing(self.database()) as conn:
            conn.execute(
                "UPDATE task_dispatch SET planning_until=? WHERE task_id=?",
                ("2000-01-01T00:00:00+00:00", second),
            )
            conn.commit()
        expired = self.call_error(
            *self.start_args("second"), "--work", second_plan["work"], "--path", "README.md",
        )
        self.assertEqual(expired.code, "work.inactive")
        moved = self.call(*self.start_args("first"), "--work", first_plan["work"], "--path", "src/first.py")
        self.assertEqual(moved["task"]["paths"], ["src/first.py"])
        legacy = ("--device", "authority", "--session", "legacy", "claim", "worker_a")
        self.assertEqual(self.call_error(*legacy, second).code, "task.state")
        skipped = self.call(*legacy)
        self.assertIsNone(skipped["task"])
        self.assertEqual(skipped["skipped"], [{"task_id": second, "reason": "needs_scope", "conflicts": []}])
        self.assertFalse(self.worktree(second).exists())
        replanned = self.call(*self.start_args("fresh"), second)
        self.assertEqual((replanned["status"], replanned["task"]["id"]), ("planning", second))
        working = self.call(
            *self.start_args("fresh"), "--work", replanned["work"], "--path", "src/second.py",
        )
        self.assertEqual((working["status"], working["task"]["paths"]), ("working", ["src/second.py"]))

    def test_chain_review_correction_reserves_its_additional_paths(self):
        self.prepare()
        brief = {"goal": "Deliver a coherent change", "steps": [
            {"goal": "First change", "acceptance": ["The first file exists"], "paths": ["first.txt"]},
            {"goal": "Second change", "acceptance": ["The second file exists"], "paths": ["second.txt"]},
        ]}
        brief_path = self.root / "chain.json"
        brief_path.write_text(json.dumps(brief), encoding="utf-8")
        posted = self.call(
            "--device", "client_primary", "--agent", "planner_agent", "chain", "post",
            "--brief", "@" + str(brief_path),
        )
        first, second = posted["steps"]
        active = self.call(*self.start_args("chain"), first)
        self.commit_work(first, "first.txt", "first\n")
        self.finish(active["work"])
        following = self.call(*self.start_args("chain"), second)
        commit = self.commit_work(second, "second.txt", "second\n")
        receipt = self.finish(following["work"])
        fix = {"goal": "Correct the reviewed result", "acceptance": ["Correction is verified"],
               "paths": ["third.txt"]}
        fix_path = self.root / "fix.json"
        fix_path.write_text(json.dumps(fix), encoding="utf-8")
        reviewed = self.call(
            "--device", "client_primary", "--agent", "planner_agent", "chain", "review", "planner_agent",
            posted["id"], "--action", "rework", "--submission-id", str(receipt["submission_id"]),
            "--note", "needs a correction", "--fix", "@" + str(fix_path),
        )
        fix_id = reviewed["next_task_id"]
        outsider = self.brief("Conflicting follow-up", "third.txt")
        blocked = self.call(*self.start_args("other"), outsider)
        self.assertEqual(blocked["status"], "waiting")
        self.assertEqual(blocked["blocked"][0]["conflicts"][0]["held_path"], "third.txt")
        correction = self.call(*self.start_args("chain"), fix_id)
        self.assertEqual(correction["status"], "working")
        self.assertEqual(correction["task"]["id"], fix_id)
        self.assertEqual(correction["task"]["paths"], ["third.txt"])
        self.assertEqual(correction["task"]["base_commit"], commit)

    def test_handoff_cannot_enter_a_session_holding_a_planning_draft(self):
        self.prepare()
        active_task = self.brief("Known active change", "a.txt")
        draft_task = self.brief("Unspecified second change")
        active = self.call(*self.start_args("work"), active_task)
        draft = self.call(*self.start_args("plan"))
        self.assertEqual((active["status"], draft["status"]), ("working", "planning"))
        progress = json.dumps({"summary": "halfway", "next_step": "finish"})
        self.call(
            "--device", "authority", "--agent", "worker_a", "--session", "work",
            "checkpoint", "worker_a", active_task, "--progress", progress,
        )
        denied = self.call_error(
            "--device", "authority", "--agent", "worker_a", "--session", "work",
            "handoff", "worker_a", active_task, "--to-device", "authority", "--to-session", "plan",
            "--note", "move into the planning window",
        )
        self.assertEqual(denied.code, "task.session")
        still_active = self.call(*self.start_args("work"))
        self.assertEqual((still_active["status"], still_active["task"]["id"], still_active["work"]),
                         ("working", active_task, active["work"]))
        still_planning = self.call(*self.start_args("plan"))
        self.assertEqual((still_planning["status"], still_planning["task"]["id"], still_planning["work"]),
                         ("planning", draft_task, draft["work"]))

    def test_legacy_claim_cannot_enter_a_session_holding_a_planning_draft(self):
        self.prepare()
        draft_task = self.brief("Unspecified first change")
        known_task = self.brief("Known second change", "src/second.py")
        draft = self.call(*self.start_args("plan"))
        denied = self.call_error(
            "--device", "authority", "--agent", "worker_a", "--session", "plan",
            "claim", "worker_a", known_task,
        )
        self.assertEqual(denied.code, "task.session")
        still_planning = self.call(*self.start_args("plan"))
        self.assertEqual((still_planning["status"], still_planning["task"]["id"], still_planning["work"]),
                         ("planning", draft_task, draft["work"]))
        claimed = self.call(*self.start_args("other"), known_task)
        self.assertEqual((claimed["status"], claimed["task"]["id"]), ("working", known_task))
