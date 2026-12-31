from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from support import HubFixture

ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


release = load("release_checks", "scripts/check_release.py")
audit = load("publication_audit", "scripts/audit_agenthub.py")
hub = load("agenthub_runtime", "agent_hub.py")

CORE_COPY = [
    "agent_hub.py",
    "scripts/deploy_project.py",
    "scripts/deploy_worker.py",
    "scripts/smoke_project.py",
    "scripts/check_release.py",
    "scripts/audit_agenthub.py",
    "templates/project.example.json",
    "CHANGELOG.md",
]


def _copy_core_tree(dest: Path) -> None:
    for relative in CORE_COPY:
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    shutil.copytree(ROOT / "src", dest / "src")


class PublicationTests(unittest.TestCase):
    def test_repository_audit_passes(self):
        result = audit.audit(ROOT)
        self.assertTrue(result["ok"], result["findings"])

    def test_changelog_version_drift_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copyfile(ROOT / "CHANGELOG.md", root / "CHANGELOG.md")
            self.assertEqual(audit.changelog_findings(root, hub.VERSION), [])
            changelog = root / "CHANGELOG.md"
            changelog.write_text(
                changelog.read_text(encoding="utf-8").replace(f"## {hub.VERSION} —", "## 0.0.0 —", 1),
                encoding="utf-8",
            )
            self.assertIn("version:CHANGELOG.md", audit.changelog_findings(root, hub.VERSION))

    def test_changelog_requires_a_dated_release_heading(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            changelog = root / "CHANGELOG.md"
            for content in (
                f"> ## {hub.VERSION} — 2026-12-01\n".encode(),
                f"## {hub.VERSION} — pending\n".encode(),
                f"## {hub.VERSION} — 2026-02-29\n".encode(),
                f"## {hub.VERSION} — 2026-13-01\n".encode(),
                b"\xff",
            ):
                with self.subTest(content=content):
                    changelog.write_bytes(content)
                    self.assertEqual(audit.changelog_findings(root, hub.VERSION), ["version:CHANGELOG.md"])

    def test_audit_uses_the_requested_checkout_even_after_another_import(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _copy_core_tree(root)
            constants = root / "src/agenthub/constants.py"
            constants.write_text(constants.read_text(encoding="utf-8") + '\nVERSION = "0.0.0"\n', encoding="utf-8")
            original = sys.modules["agenthub"]
            result = audit.audit(root)
            self.assertIs(sys.modules["agenthub"], original)
            self.assertEqual(result["version"], "0.0.0")
            self.assertIn("version:CHANGELOG.md", result["findings"])

    def test_audit_reports_broken_python_as_findings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _copy_core_tree(root)
            shim = root / "agent_hub.py"
            for content, finding in (
                (b"return\n", "syntax:agent_hub.py"),
                (b"\xff", "syntax:agent_hub.py"),
                (b"raise ImportError('unavailable')\n", "runtime:import:agent_hub.py"),
                (b"# Incomplete entrypoint\n", "runtime:import:agent_hub.py"),
            ):
                with self.subTest(content=content):
                    shim.write_bytes(content)
                    result = audit.audit(root)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["findings"], [finding])

    def test_audit_reports_non_utf8_schema_as_unreadable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _copy_core_tree(root)
            relative = "src/agenthub/schemas/checkpoint.v1.schema.json"
            (root / relative).write_bytes(b"\xff")
            result = audit.audit(root)
            self.assertFalse(result["ok"])
            self.assertIn(f"read:{relative}", result["findings"])

    def test_private_registration_audit_accepts_generic_names_and_legacy_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _copy_core_tree(root)
            project = root / "projects" / "audit_project"
            project.mkdir(parents=True)
            for name in ("AGENTS.md", "README.md"):
                (project / name).write_text("private adapter", encoding="utf-8")
            config = {
                "schema_version": 1,
                "agenthub_version": hub.VERSION,
                "project_id": "audit_project",
                "devices": {"windows": {}},
                "agents": {"administrator": {"roles": ["administrator"], "devices": ["windows"]}},
                "state_authority": {
                    "host": "windows",
                    "database": str(root / "private-state.db"),
                    "policy": "single_authority_local",
                },
                "execution": {"repository": str(root / "repository"), "worktree_root": str(root / "worktrees")},
                "messaging_transports": [],
                "lark_workflow": "hard_disabled",
                "task_naming": {
                    "task_pattern": r"TASK-(?P<seq>\d{3})",
                    "chain_pattern": r"CHN-(?P<seq>\d{4})",
                    "seq_digits": 3,
                    "enum_description": {"PHASE": "ignored"},
                    "phase_domains": {"P00": ["GOV"]},
                    "domain_types": {"GOV": ["FIX"]},
                },
            }
            (project / "project.json").write_text(json.dumps(config), encoding="utf-8")
            result = audit.audit(root)
            self.assertTrue(result["ok"], result["findings"])
            self.assertEqual(result["projects"], 1)
            (project / ".zcode" / "plans").mkdir(parents=True)
            (project / ".zcode" / "plans" / "plan.md").write_text("local plan", encoding="utf-8")
            (project / "__pycache__").mkdir()
            (project / "__pycache__" / "cache.pyc").write_bytes(b"cache")
            (project / ".DS_Store").write_bytes(b"metadata")
            self.assertTrue(audit.audit(root)["ok"])
            (project / "unexpected.md").write_text("real mirror", encoding="utf-8")
            result = audit.audit(root)
            self.assertFalse(result["ok"])
            self.assertEqual(result["findings"], ["mirror:unexpected:projects/audit_project/unexpected.md"])
            (project / "unexpected.md").unlink()

            template_path = root / "templates/project.example.json"
            template = json.loads(template_path.read_text(encoding="utf-8"))
            template["phase_domains"] = {"P00": ["GOV"]}
            template_path.write_text(json.dumps(template), encoding="utf-8")
            findings = audit.audit(root)["findings"]
            self.assertIn("template:legacy-key:phase_domains", findings)

    def test_spec_lists_the_public_command_surface(self):
        text = (ROOT / "docs" / "SPEC.md").read_text(encoding="utf-8")
        for name in hub.PUBLIC_COMMANDS:
            self.assertIn(f"`{name}`", text)
        self.assertNotIn("| `init`", text)
        self.assertNotIn("| `claim-next`", text)
        self.assertNotIn("| `rpc`", text)

    def test_redaction_and_credential_detection(self):
        token = "ghp_" + "A" * 36
        findings = release.scan_content("fixture.txt", ("access " + token).encode())
        self.assertEqual(findings, ["github-token:fixture.txt:1"])
        self.assertNotIn(token, json.dumps(findings))
        key = "-----BEGIN " + "PRIVATE KEY-----"
        self.assertEqual(release.scan_content("fixture.txt", key.encode()), ["private-key:fixture.txt:1"])
        password = 'password = "' + "a" * 16 + '"'
        self.assertIn("assigned-secret:fixture.txt:1", release.scan_content("fixture.txt", password.encode()))

    def test_privacy_detection_and_safe_test_email(self):
        personal = "person" + "@" + "private" + ".invalid"
        findings = release.scan_content("fixture.txt", personal.encode())
        self.assertEqual(findings, ["private-email:fixture.txt:1"])
        self.assertEqual(release.scan_content("fixture.txt", b"agenthub@example.invalid"), [])
        self.assertEqual(release.scan_content("fixture.txt", b"noreply@github.com"), [])
        private_github = "person" + "@" + "github.com"
        self.assertEqual(release.scan_content("fixture.txt", private_github.encode()), ["private-email:fixture.txt:1"])
        private_path = "C:" + "\\" + "Users" + "\\" + "person"
        self.assertEqual(release.scan_content("fixture.txt", private_path.encode()), ["private-user-path:fixture.txt:1"])

    def test_manifest_rejects_extra_missing_and_symlink_files(self):
        manifest = json.dumps(["release-files.json", "README.md"]).encode()
        files = {"release-files.json": ("100644", manifest), "README.md": ("100644", b"safe")}
        self.assertEqual(release.validate_files(files), [])
        files["private.env"] = ("100644", b"safe")
        self.assertIn("path:not-allowlisted:private.env", release.validate_files(files))
        del files["private.env"]
        files["README.md"] = ("120000", b"elsewhere")
        self.assertIn("path:unsafe-mode:README.md", release.validate_files(files))
        del files["README.md"]
        self.assertIn("path:missing:README.md", release.validate_files(files))

    def test_manifest_matches_the_intended_public_surface(self):
        manifest = set(release.load_manifest((ROOT / "release-files.json").read_bytes()))
        for required in (
            ".github/ISSUE_TEMPLATE/bug_report.yml",
            ".github/ISSUE_TEMPLATE/feature_request.yml",
            ".github/pull_request_template.md",
            "agent_hub.py",
            "src/agenthub/__init__.py",
            "src/agenthub/py.typed",
            "src/agenthub/schemas/task-contract.v2.schema.json",
            "docs/QUICKSTART.md",
            "docs/SPEC.md",
            "src/agenthub/arguments.py",
            "tests/support.py",
            "tests/test_cli.py",
            "tests/test_migration.py",
            "tests/test_i18n.py",
            "tests/test_schemas.py",
            "tests/test_tooling.py",
            "tests/test_aci_output.py",
            "tests/test_harness_git.py",
        ):
            self.assertIn(required, manifest)
        self.assertNotIn("docs/CONTROL_PLANE_OPERATING_STANDARD.md", manifest)
        self.assertNotIn("tests/test_agenthub.py", manifest)
        self.assertNotIn("tests/test_contract_extensions.py", manifest)
        self.assertNotIn("tests/test_dual_role.py", manifest)

    def test_manifest_forbids_instance_registration_and_traversal(self):
        for name in ("projects/private/project.json", "../outside.txt"):
            with self.assertRaises(ValueError):
                release.load_manifest(json.dumps(["release-files.json", name]).encode())

    def test_history_scan_finds_secret_removed_from_head(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def git(*args):
                return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

            git("init", "-b", "main")
            git("config", "user.name", "AgentHub Test")
            git("config", "user.email", "agenthub@example.invalid")
            (root / "release-files.json").write_text(json.dumps(["release-files.json", "README.md"]), encoding="utf-8")
            (root / "README.md").write_text("ghp_" + "B" * 36, encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "first")
            (root / "README.md").write_text("safe", encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "clean head")
            self.assertEqual(release.validate_files(release.tree_files(root, "HEAD")), [])
            old_root = release.ROOT
            release.ROOT = root
            try:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = release.main(["--history"])
                self.assertEqual(code, 1)
                self.assertIn("github-token:README.md:1", output.getvalue())
                self.assertNotIn("ghp_" + "B" * 36, output.getvalue())
            finally:
                release.ROOT = old_root


@unittest.skipUnless(os.environ.get("AGENTHUB_TEST_WHEEL_DIR"), "requires a built wheel")
class WheelTests(HubFixture):
    def test_wheel_installs_and_upgrades_outside_the_checkout(self):
        wheel_dir = Path(os.environ["AGENTHUB_TEST_WHEEL_DIR"]).resolve()
        wheel = wheel_dir / f"agenthub_core-{hub.VERSION}-py3-none-any.whl"
        with ZipFile(wheel) as archive:
            names = set(archive.namelist())
            self.assertNotIn("agent_hub.py", names)
            self.assertIn("agenthub/__init__.py", names)
            self.assertIn("agenthub/chains.py", names)
            self.assertIn("agenthub/py.typed", names)
            self.assertIn("agenthub/schemas/task-contract.v2.schema.json", names)

        def run(*command):
            result = subprocess.run(
                command, cwd=self.root, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return result.stdout

        for previous_version in ("2.4.6", "2.5.0", "2.5.1", "2.5.2", "2.5.5"):
            with self.subTest(previous=previous_version):
                previous_source = self.root / f"source-{previous_version}"
                archive_data = release.git(ROOT, "archive", "--format=zip", f"v{previous_version}")
                with ZipFile(io.BytesIO(archive_data)) as archive:
                    archive.extractall(previous_source)
                previous_dist = self.root / f"dist-{previous_version}"
                run(sys.executable, "-m", "build", "--wheel", "--outdir", str(previous_dist), str(previous_source))
                previous_wheel = previous_dist / f"agenthub_core-{previous_version}-py3-none-any.whl"

                environment = self.root / f"installed-{previous_version}"
                scripts = environment / ("Scripts" if os.name == "nt" else "bin")
                python = scripts / ("python.exe" if os.name == "nt" else "python")
                agenthub = scripts / ("agenthub.exe" if os.name == "nt" else "agenthub")
                run(sys.executable, "-m", "venv", str(environment))
                install = (str(python), "-m", "pip", "install", "--no-index", "--no-deps")
                run(*install, str(previous_wheel))
                self.assertEqual(run(str(agenthub), "--version").strip(), f"AgentHub {previous_version}")
                state = self.root / f"state-{previous_version}.db"
                cli = (str(agenthub), "--config", str(self.config), "--state", str(state), "--device", "client_primary")
                run(*cli, "decision", "admin_agent", "--key", "upgrade", "--summary", "kept", "--rationale", "fixture")
                before = state.read_bytes()
                config_before = self.config.read_bytes()

                run(*install, "--upgrade", str(wheel))
                self.assertEqual(run(str(agenthub), "--version").strip(), f"AgentHub {hub.VERSION}")
                self.assertEqual(run(str(python), "-m", "agenthub", "--version").strip(), f"AgentHub {hub.VERSION}")
                self.assertIn("start", run(str(agenthub), "--help"))
                self.assertEqual(len(json.loads(run(str(agenthub), "schema", "list"))["data"]["schemas"]), 5)
                self.assertEqual(self.config.read_bytes(), config_before)
                self.assertEqual(state.read_bytes(), before)
                data = json.loads(run(*cli, "context", "admin_agent"))["data"]
                self.assertEqual(data["project"], "test")
                self.assertEqual(data["decisions"][0]["decision_key"], "upgrade")
                self.assertEqual((data["migration"]["from"], data["migration"]["to"]),
                                 (6 if previous_version == "2.5.5" else 5, 7))
                status = json.loads(run(*cli, "status", "admin_agent"))["data"]
                self.assertEqual(status["version"], hub.VERSION)


if __name__ == "__main__":
    unittest.main()
