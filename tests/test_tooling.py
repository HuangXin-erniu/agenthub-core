from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, HubFixture, hub


def _load_audit():
    spec = importlib.util.spec_from_file_location("tooling_audit", ROOT / "scripts/audit_agenthub.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class ToolingTests(HubFixture):
    def test_init_project_local_dry_run_and_audit_compliance(self):
        project_dir = self.root / "local-proj"
        dry = self.cli(
            "init-project", "demo-local", "--dir", str(project_dir),
            "--mode", "local", "--repo", str(self.repo), "--dry-run",
            config=False,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertFalse(project_dir.exists())

        res = self.cli(
            "init-project", "demo-local", "--dir", str(project_dir),
            "--mode", "local", "--repo", str(self.repo),
            config=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        cfg = hub.load_config(project_dir / "project.json")
        self.assertEqual(cfg["project_id"], "demo-local")
        self.assertFalse(cfg["remote"]["enabled"])

        # Refuses overwrite without --force, succeeds with --force
        dup = self.cli(
            "init-project", "demo-local", "--dir", str(project_dir),
            "--mode", "local", "--repo", str(self.repo),
            config=False,
        )
        self.assertEqual(dup.returncode, 2)
        self.assertIn("hint", json.loads(dup.stderr)["error"])

        forced = self.cli(
            "init-project", "demo-local", "--dir", str(project_dir),
            "--mode", "local", "--repo", str(self.repo), "--force",
            config=False,
        )
        self.assertEqual(forced.returncode, 0, forced.stderr)

        # Verify generated local registration passes structural audit inside an isolated checkout
        audit = _load_audit()
        with tempfile.TemporaryDirectory() as iso_tmp:
            iso = Path(iso_tmp)
            for rel in ("agent_hub.py", "scripts/deploy_project.py", "scripts/deploy_worker.py", "scripts/smoke_project.py",
                        "scripts/check_release.py", "scripts/audit_agenthub.py",
                        "templates/project.example.json", "CHANGELOG.md"):
                dst = iso / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / rel, dst)
            shutil.copytree(ROOT / "src", iso / "src")
            reg = iso / "projects" / "demo-local"
            hub.do_init_project("demo-local", str(reg), mode="local", repo=str(self.repo))
            audit_res = audit.audit(iso)
            self.assertTrue(audit_res["ok"], audit_res["findings"])

    def test_init_project_remote_requires_ssh_host_and_generates_launcher(self):
        missing_ssh = self.cli(
            "init-project", "demo-remote", "--dir", str(self.root / "bad-remote"),
            "--mode", "remote", config=False,
        )
        self.assertEqual(missing_ssh.returncode, 2)

        remote_dir = self.root / "remote-proj"
        res = self.cli(
            "init-project", "demo-remote", "--dir", str(remote_dir),
            "--mode", "remote", "--ssh-host", "gpu-box", "--shell", "posix_sh",
            "--repo", "/srv/demo", config=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        cfg = hub.load_config(remote_dir / "project.json")
        self.assertEqual(cfg["execution"]["repository"], "/srv/demo")
        self.assertEqual(cfg["state_authority"]["database"], "/srv/demo/.agenthub/state.db")
        self.assertEqual(cfg["deployment"]["managed_files"][0]["source"], "../../agent_hub.py")
        self.assertTrue(cfg["remote"]["enabled"])
        self.assertEqual(cfg["deployment"]["adapter"], "ssh_atomic_posix")
        self.assertTrue((remote_dir / "agenthub.sh").is_file())

    def test_doctor_is_read_only_and_reports_warnings_and_failures(self):
        # Before DB exists: doctor must not create state.db
        res = self.cli("--device", "client_primary", "doctor", "admin_agent")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)["data"]
        self.assertTrue(data["ok"])
        self.assertFalse(self.state.exists())

        # Create schema 5 DB + legacy config key + cloud-sync heuristic path
        self.decide()
        cfg = self.config_value()
        cfg["project_name"] = "obsolete"
        cfg["execution"]["worktree_root"] = str(self.root / "OneDrive" / "worktrees")
        self.write_config(cfg)

        warn_res = self.cli("--device", "client_primary", "doctor", "admin_agent")
        self.assertEqual(warn_res.returncode, 0, warn_res.stderr)
        checks = {c["id"]: c for c in json.loads(warn_res.stdout)["data"]["checks"]}
        self.assertEqual(checks["config.deprecations"]["status"], "warn")
        self.assertEqual(checks["git.worktree_root"]["status"], "warn")
        self.assertEqual(checks["state.database"]["status"], "pass")

        # Missing repo fails cleanly
        cfg["execution"]["repository"] = str(self.root / "missing-repo")
        self.write_config(cfg)
        fail_res = self.cli("--device", "client_primary", "doctor", "admin_agent")
        self.assertEqual(fail_res.returncode, 0, fail_res.stderr)
        fail_data = json.loads(fail_res.stdout)["data"]
        self.assertFalse(fail_data["ok"])
        fail_checks = {c["id"]: c for c in fail_data["checks"]}
        self.assertEqual(fail_checks["git.repository"]["status"], "fail")

    def test_doctor_check_remote_runs_ssh_probe(self):
        cfg = self.config_value()
        cfg["remote"] = {
            "enabled": True,
            "shell": "posix_sh",
            "ssh_host": "host-alias",
            "project_root": "/repo",
            "launcher": ".agenthub/agenthub.sh",
            "ssh_options": ["BatchMode=yes"],
        }
        cfg["deployment"] = {
            "adapter": "ssh_atomic_posix",
            "managed_files": [{"source": "agent_hub.py", "destination": ".agenthub/agent_hub.py"}],
        }
        self.write_config(cfg)
        with mock.patch("agenthub.tooling.subprocess.run") as run_mock:
            def side_effect(cmd, **kwargs):
                if cmd and cmd[0] == "ssh":
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return subprocess.CompletedProcess(cmd, 0, "true\n", "")
            run_mock.side_effect = side_effect
            data = hub.do_doctor(cfg, self.config, "admin_agent", "client_primary", check_remote=True)
        checks = {c["id"]: c for c in data["checks"]}
        self.assertEqual(checks["remote.ssh"]["status"], "pass")

    def test_doctor_reports_missing_git_and_reuses_rpc_connection(self):
        cfg = self.config_value()
        cfg["remote"] = {"enabled": True, "shell": "posix_sh", "ssh_host": "fixture", "launcher": "launcher.sh"}
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("fixture git")) as run:
            data = hub.do_doctor(cfg, self.config, "admin_agent", "client_primary",
                                 check_remote=True, authority_rpc=True)
        checks = {item["id"]: item["status"] for item in data["checks"]}
        self.assertEqual(checks["runtime.git"], "fail")
        self.assertEqual(checks["remote.ssh"], "pass")
        run.assert_called_once()

    def test_python_module_entrypoint_executes(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-m", "agenthub", "--version"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), f"AgentHub {hub.VERSION}")


if __name__ == "__main__":
    unittest.main()
