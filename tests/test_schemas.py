from __future__ import annotations

import json
import unittest

from support import HubFixture, hub


class SchemaTests(HubFixture):
    def test_schema_list_and_show_work_without_project_config(self):
        listed = self.cli("schema", "list", config=False)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        data = json.loads(listed.stdout)["data"]
        names = {item["name"] for item in data["schemas"]}
        self.assertEqual(names, {"task-contract", "project-config", "checkpoint", "submission", "cli-envelope"})

        raw = self.cli("schema", "show", "task-contract", "--raw", config=False)
        self.assertEqual(raw.returncode, 0, raw.stderr)
        schema = json.loads(raw.stdout)
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(schema["title"], "AgentHub Task Contract 2.0")

    def test_schema_validate_matches_runtime_contract_and_config(self):
        contract_file = self.root / "contract.json"
        contract_file.write_text(json.dumps(self.packet()), encoding="utf-8")
        res = self.cli("schema", "validate", "task-contract", "--file", str(contract_file), config=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(json.loads(res.stdout)["data"]["valid"])

        bad_contract = self.packet(artifacts=["../escape.txt"])
        contract_file.write_text(json.dumps(bad_contract), encoding="utf-8")
        bad_res = self.cli("schema", "validate", "task-contract", "--file", str(contract_file), config=False)
        self.assertEqual(bad_res.returncode, 2)
        self.assertEqual(json.loads(bad_res.stderr)["error"]["code"], "contract.invalid")

        cfg_res = self.cli("schema", "validate", "project-config", "--file", str(self.config), config=False)
        self.assertEqual(cfg_res.returncode, 0, cfg_res.stderr)

    def test_schema_validate_covers_submission_checkpoint_and_envelope(self):
        for name, valid_doc, invalid_doc in (
            (
                "checkpoint",
                {"summary": "step 1", "next_step": "step 2", "evidence": ["pytest ok"]},
                {"summary": "step 1", "extra": 1},
            ),
            (
                "submission",
                {"outcome": "completed", "summary": "ok", "commit": self.base_commit, "tests": ["t"], "evidence": ["e"]},
                {"outcome": "completed", "summary": "missing commit"},
            ),
            (
                "submission",
                {"outcome": "blocked", "summary": "stuck", "blocker": "api", "decision_needed": "choose"},
                {"outcome": "blocked", "summary": "missing blocker"},
            ),
            (
                "cli-envelope",
                {"ok": False, "error": {"code": "task.not_found", "message": "missing", "hint": "check id"}},
                {"ok": False, "error": {"code": "not.a.real.code", "message": "x"}},
            ),
        ):
            with self.subTest(schema=name):
                self.assertTrue(hub.validate_document(name, valid_doc)["valid"])
                with self.assertRaises(hub.HubError) as raised:
                    hub.validate_document(name, invalid_doc)
                self.assertEqual(raised.exception.code, "contract.invalid")

    def test_schema_validation_uses_runtime_semantics(self):
        config = self.config_value()
        config["locale"] = "zh_CN"
        self.assertTrue(hub.validate_document("project-config", config)["valid"])
        for host in ("unregistered-fixture", []):
            config["state_authority"]["host"] = host
            self.write_config(config)
            with self.assertRaises(hub.HubError) as runtime:
                hub.load_config(self.config)
            self.assertEqual(runtime.exception.code, "config.invalid")
            with self.assertRaises(hub.HubError):
                hub.validate_document("project-config", config)
        for field in ("diff_stats", "gates"):
            data = {"outcome": "blocked", "summary": "blocked", "blocker": "fixture", "decision_needed": "retry"}
            data[field] = {}
            with self.assertRaises(hub.HubError):
                hub.validate_document("submission", data)


if __name__ == "__main__":
    unittest.main()
