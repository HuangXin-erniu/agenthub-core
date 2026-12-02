from __future__ import annotations

import base64
import io
import json
import os
import unittest
from unittest import mock

from support import HubFixture, hub

from agenthub import i18n


class I18nTests(HubFixture):
    def test_catalog_keys_match_between_en_and_zh_cn(self):
        en_keys = set(i18n.MESSAGES["en"])
        zh_keys = set(i18n.MESSAGES["zh-CN"])
        self.assertEqual(en_keys, zh_keys)

    def test_language_precedence_cli_env_config_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENTHUB_LANG", None)
            self.assertEqual(i18n.resolve_lang(None, None), "en")
            self.assertEqual(i18n.resolve_lang(None, {"locale": "zh-CN"}), "zh-CN")
            with mock.patch.dict(os.environ, {"AGENTHUB_LANG": "en"}):
                self.assertEqual(i18n.resolve_lang(None, {"locale": "zh-CN"}), "en")
                self.assertEqual(i18n.resolve_lang("zh-CN", {"locale": "en"}), "zh-CN")

    def test_cli_switches_between_english_and_chinese(self):
        self.decide()
        spec = json.dumps(self.packet("T-2"))
        zh = self.cli("--lang", "zh-CN", "--text", "--device", "client_primary", "post", "admin_agent", "--spec", spec, "--dry-run")
        self.assertEqual(zh.returncode, 0, zh.stderr)
        self.assertIn("预检通过 T-2", zh.stdout)

        en = self.cli("--lang", "en", "--text", "--device", "client_primary", "post", "admin_agent", "--spec", spec, "--dry-run")
        self.assertEqual(en.returncode, 0, en.stderr)
        self.assertIn("Dry-run passed T-2", en.stdout)

    def test_config_locale_sets_default_error_language(self):
        cfg = self.config_value()
        cfg["locale"] = "zh-CN"
        self.write_config(cfg)
        err = self.cli("--device", "client_primary", "show", "admin_agent", "MISSING")
        self.assertEqual(err.returncode, 2)
        payload = json.loads(err.stderr)
        self.assertEqual(payload["error"]["code"], "task.not_found")
        self.assertIn("任务不存在", payload["error"]["message"])

    def test_invalid_lang_and_locale_rejected(self):
        bad = self.cli("--lang", "fr", "schema", "list", config=False)
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(json.loads(bad.stderr)["error"]["code"], "input.invalid")

        cfg = self.config_value()
        cfg["locale"] = "fr"
        self.write_config(cfg)
        with self.assertRaises(hub.HubError) as raised:
            hub.load_config(self.config)
        self.assertEqual(raised.exception.code, "config.invalid")

    def test_rpc_forwards_lang_and_compact_and_tolerates_legacy_payload(self):
        config = {
            "remote": {
                "enabled": True,
                "shell": "posix_sh",
                "ssh_host": "host",
                "project_root": "/repo",
                "launcher": ".agenthub/agenthub.sh",
                "ssh_options": [],
            },
            "execution": {},
            "state_authority": {},
        }
        with mock.patch.object(hub.subprocess, "run") as run_mock:
            run_mock.return_value.returncode = 0
            hub.proxy_to_authority(
                config,
                "client",
                ["--device", "client", "--lang", "zh-CN", "--compact", "status", "worker"],
                None,
                False,
                lang="zh-CN",
                compact=True,
            )
        command = run_mock.call_args.args[0]
        self.assertIn("-T", command)
        self.assertTrue(command[-1].endswith("rpc -"))
        data = run_mock.call_args.kwargs["input"]
        payload = json.loads(data)
        self.assertEqual(payload["lang"], "zh-CN")
        self.assertTrue(payload["compact"])
        self.assertEqual(payload["argv"], ["status", "worker"])
        with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(data))):
            self.assertEqual(hub.rpc_argv("-"), ("client", None, False, "zh-CN", True, ["status", "worker"]))

        legacy = base64.urlsafe_b64encode(
            json.dumps({"device": "client", "session": None, "text": True, "argv": ["next", "worker"]}).encode()
        ).decode()
        self.assertEqual(hub.rpc_argv(legacy), ("client", None, True, None, False, ["next", "worker"]))


if __name__ == "__main__":
    unittest.main()
