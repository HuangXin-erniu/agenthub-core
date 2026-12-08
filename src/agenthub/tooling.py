"""Onboarding scaffolding (init-project), diagnostics (doctor), and schema tooling."""
from __future__ import annotations

import json
import os
import re
import shlex
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from . import config as config_mod
from . import contracts, db, git_ops, rpc, schemas
from .constants import CANONICAL_CONFIG_KEYS, SCHEMA_VERSION, SUPPORTED_LANGS
from .errors import HubError
from .i18n import normalize_lang, tr

_CLOUD_SYNC_MARKERS = ("onedrive", "dropbox", "icloud", "google drive", "baidunetdisk", "nutstore")


def do_schema(
    subcommand: str,
    name: str | None = None,
    file_arg: str | None = None,
) -> dict[str, Any]:
    if subcommand == "list":
        return {"schemas": schemas.list_schemas()}
    if not name:
        raise HubError("input.invalid", tr("err.schema.unknown", name="", available=", ".join(sorted(schemas.SCHEMA_FILES))))
    canonical = schemas.resolve_schema_name(name)
    if subcommand == "show":
        return {"name": canonical, "schema": schemas.load_schema(canonical)}
    if subcommand == "validate":
        if not file_arg:
            raise HubError("input.invalid", tr("err.input.json_object", label="schema file"))
        payload = contracts.read_json_argument(
            file_arg if file_arg.startswith("@") else f"@{file_arg}",
            canonical,
            limit=1_048_576,
        )
        return schemas.validate_document(canonical, payload)
    raise HubError("input.invalid", tr("err.input.unknown_command", command=subcommand))


def _posix_local_wrapper(config_file: Path, device: str) -> str:
    return "\n".join([
        "#!/bin/sh",
        "set -eu",
        f'CONFIG="${{AGENTHUB_CONFIG:-{config_file.resolve()}}}"',
        f'DEVICE="${{AGENTHUB_DEVICE:-{device}}}"',
        'if command -v agenthub >/dev/null 2>&1; then',
        '  exec agenthub --local --config "$CONFIG" --device "$DEVICE" "$@"',
        "fi",
        'exec "${AGENTHUB_PYTHON:-python3}" -m agenthub --local --config "$CONFIG" --device "$DEVICE" "$@"',
        "",
    ])


def _windows_local_wrapper(config_file: Path, device: str) -> str:
    return "\r\n".join([
        "@echo off",
        "setlocal",
        f'if not defined AGENTHUB_CONFIG set "AGENTHUB_CONFIG={config_file.resolve()}"',
        f'if not defined AGENTHUB_DEVICE set "AGENTHUB_DEVICE={device}"',
        "where agenthub >nul 2>nul",
        "if errorlevel 1 goto module",
        'agenthub --local --config "%AGENTHUB_CONFIG%" --device "%AGENTHUB_DEVICE%" %*',
        "exit /b %ERRORLEVEL%",
        ":module",
        'python -m agenthub --local --config "%AGENTHUB_CONFIG%" --device "%AGENTHUB_DEVICE%" %*',
        "exit /b %ERRORLEVEL%",
        "",
    ])


def _posix_remote_launcher(project_root: str, python_rel: str, core_rel: str, config_rel: str, state_rel: str) -> str:
    return "\n".join([
        "#!/bin/sh",
        "set -eu",
        f"DEFAULT_ROOT={shlex.quote(project_root)}",
        'AUTHORITY_ROOT="${AGENTHUB_AUTHORITY_ROOT:-$DEFAULT_ROOT}"',
        f'PYTHON="$AUTHORITY_ROOT/{python_rel}"',
        f'CORE="$AUTHORITY_ROOT/{core_rel}"',
        f'CONFIG="$AUTHORITY_ROOT/{config_rel}"',
        f"STATE={shlex.quote(state_rel)}",
        'exec "$PYTHON" "$CORE" --local --config "$CONFIG" --state "$STATE" "$@"',
        "",
    ])


def _windows_remote_launcher(project_root: str, python_rel: str, core_rel: str, config_rel: str, state_rel: str) -> str:
    return "\r\n".join([
        "@echo off",
        "setlocal",
        f'if not defined AGENTHUB_AUTHORITY_ROOT set "AGENTHUB_AUTHORITY_ROOT={project_root}"',
        'set "ROOT=%AGENTHUB_AUTHORITY_ROOT%\\"',
        f'set "PYTHON=%ROOT%{python_rel}"',
        f'set "CORE=%ROOT%{core_rel}"',
        f'set "CONFIG=%ROOT%{config_rel}"',
        f'set "STATE={state_rel}"',
        'if not exist "%PYTHON%" (echo [AgentHub] Python not found: %PYTHON% 1>&2 & exit /b 2)',
        'if not exist "%CORE%" (echo [AgentHub] Runtime not deployed: %CORE% 1>&2 & exit /b 2)',
        '"%PYTHON%" "%CORE%" --local --config "%CONFIG%" --state "%STATE%" %*',
        "exit /b %ERRORLEVEL%",
        "",
    ])


def _agents_md(project_id: str, mode: str) -> str:
    return "\n".join([
        f"# {project_id} Control Plane",
        "",
        f"Mode: `{mode}` | Standard: `docs/SPEC.md`",
        "",
        "## Rules",
        "",
        "- Keep task contracts compact, immutable, and strictly scoped via `allowed_paths`.",
        "- Executors work exclusively inside the assigned task worktree.",
        "- Save a `checkpoint` before `handoff` when changing devices.",
        "- Never merge unapproved commits; `close` verifies integration before removing worktrees.",
        "",
    ])


def _role_md(role: str, agent_id: str) -> str:
    if role == "decider":
        return "\n".join([
            f"# Decider Instructions ({agent_id})",
            "",
            "1. Start with `context` to inspect `focus`, `review_queue`, `chain_review_queue` and recent `decisions`.",
            "2. Record strategic choices via `decision`, then validate contracts via `post --dry-run` before `post`.",
            "3. Inspect `review`/`blocked` tasks with `show` before running `review --action approve|rework`.",
            "4. After verified integration on the target branch, run `close`.",
            "5. Use `chain post` for ordered work, `chain show` and `chain review` for the final review, then `chain close` after Git integration.",
            "",
        ])
    return "\n".join([
        f"# Executor Instructions ({agent_id})",
        "",
        "1. Start with `next` (or `next --available` when using `--session <window_id>`).",
        "2. Claim work with `claim` and work only inside the returned `worktree_path`.",
        "3. Save `checkpoint` regularly; refresh long runs with `heartbeat`.",
        "4. Commit clean changes and submit evidence with `submit` (`completed` or `blocked`).",
        "5. If `submit` assigns you the next chain step, claim it in the current window. Use `next --available --wait 60` to wait for ready work.",
        "6. To move the current task to a new window, record a checkpoint and use `handoff --to-device ... --to-session ...`.",
        "",
    ])


def do_init_project(
    project_id: str,
    target_dir: str,
    *,
    mode: str = "local",
    repo: str | None = None,
    worktree_root: str | None = None,
    state_path: str | None = None,
    authority_host: str = "authority",
    client_host: str = "workstation",
    ssh_host: str | None = None,
    shell: str | None = None,
    locale: str = "en",
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", project_id):
        raise HubError("input.invalid", tr("err.init.invalid_id", project_id=project_id))
    norm_locale = normalize_lang(locale) or "en"
    if norm_locale not in SUPPORTED_LANGS:
        raise HubError("config.invalid", tr("err.config.locale", supported=list(SUPPORTED_LANGS)))
    if mode not in {"local", "remote"}:
        raise HubError("input.invalid", tr("err.input.unknown_command", command=mode))
    if mode == "remote" and (not ssh_host or not ssh_host.strip()):
        raise HubError("input.invalid", tr("err.init.remote_args"))

    chosen_shell = shell or ("windows_cmd" if os.name == "nt" else "posix_sh")
    if chosen_shell not in {"posix_sh", "windows_cmd"}:
        raise HubError("config.invalid", tr("err.config.remote_shell"))

    out_dir = Path(target_dir).expanduser().resolve()
    if mode == "local":
        repo_path = Path(repo).expanduser().resolve() if repo else Path.cwd()
        wt_path = Path(worktree_root).expanduser().resolve() if worktree_root else out_dir / "worktrees"
        db_path = Path(state_path).expanduser().resolve() if state_path else out_dir / "state.db"
        device_id = "local"
        config_data: dict[str, Any] = {
            "schema_version": 1,
            "project_id": project_id,
            "locale": norm_locale,
            "devices": {device_id: {"kind": "execution_host", "project_access": "local"}},
            "agents": {
                "decider": {"enabled": True, "roles": ["administrator", "decider"], "devices": [device_id]},
                "executor": {"enabled": True, "roles": ["executor"], "devices": [device_id]},
            },
            "state_authority": {
                "host": device_id,
                "database": str(db_path),
                "policy": "single_authority_local",
            },
            "execution": {
                "repository": str(repo_path),
                "worktree_root": str(wt_path),
                "max_active_tasks_per_executor": 1,
                "max_contract_bytes": 16384,
                "session_policy": "optional",
            },
            "remote": {"enabled": False},
            "instructions": {
                "common": "AGENTS.md",
                "decider": "decider.md",
                "executor": "executor.md",
            },
        }
        wrapper_name = "agenthub-local.cmd" if chosen_shell == "windows_cmd" else "agenthub-local.sh"
        wrapper_body = (
            _windows_local_wrapper(out_dir / "project.json", device_id)
            if chosen_shell == "windows_cmd"
            else _posix_local_wrapper(out_dir / "project.json", device_id)
        )
        files: dict[str, str] = {
            "project.json": json.dumps(config_data, ensure_ascii=False, indent=2) + "\n",
            "AGENTS.md": _agents_md(project_id, "local"),
            "decider.md": _role_md("decider", "decider"),
            "executor.md": _role_md("executor", "executor"),
            "README.md": f"# {project_id}\n\nLocal AgentHub registration. Run `{wrapper_name}` or `agenthub --config project.json --device local status decider`.\n",
            wrapper_name: wrapper_body,
        }
        exec_files = {wrapper_name} if chosen_shell == "posix_sh" else set()
    else:
        path_type = PureWindowsPath if chosen_shell == "windows_cmd" else PurePosixPath
        authority_root = path_type(repo if repo else str(Path.cwd()))
        authority_worktrees = (
            path_type(worktree_root) if worktree_root else authority_root.with_name(f"{authority_root.name}-worktrees")
        ) if authority_root.name else path_type(worktree_root or "")
        authority_state = path_type(state_path) if state_path else authority_root / ".agenthub" / "state.db"
        if not all(path.is_absolute() for path in (authority_root, authority_worktrees, authority_state)):
            raise HubError("config.invalid", tr("err.init.authority_paths"))
        if chosen_shell == "windows_cmd" and any(
            char in str(path) for path in (authority_root, authority_worktrees, authority_state)
            for char in ('"', "%", "\r", "\n", "\0")
        ):
            raise HubError("config.invalid", tr("err.init.authority_paths"))
        launcher_rel = ".agenthub/agenthub.cmd" if chosen_shell == "windows_cmd" else ".agenthub/agenthub.sh"
        launcher_local = "agenthub.cmd" if chosen_shell == "windows_cmd" else "agenthub.sh"
        adapter = "ssh_atomic_windows" if chosen_shell == "windows_cmd" else "ssh_atomic_posix"
        runtime_source = "../../agent_hub.py"
        py_rel = "python.exe" if chosen_shell == "windows_cmd" else ".venv/bin/python"
        config_data = {
            "schema_version": 1,
            "project_id": project_id,
            "locale": norm_locale,
            "devices": {
                authority_host: {"kind": "execution_host", "project_access": "local"},
                client_host: {"kind": "client", "project_access": "ssh_to_authority"},
            },
            "agents": {
                "decider": {"enabled": True, "roles": ["administrator", "decider"], "devices": [client_host]},
                "executor": {"enabled": True, "roles": ["executor"], "devices": [authority_host, client_host]},
            },
            "state_authority": {
                "host": authority_host,
                "database": str(authority_state),
                "policy": "single_authority_local",
            },
            "execution": {
                "repository": str(authority_root),
                "worktree_root": str(authority_worktrees),
                "max_active_tasks_per_executor": 1,
                "max_contract_bytes": 16384,
                "session_policy": "optional",
            },
            "remote": {
                "enabled": True,
                "shell": chosen_shell,
                "ssh_host": str(ssh_host).strip(),
                "project_root": str(authority_root),
                "launcher": launcher_rel,
                "ssh_options": [
                    "BatchMode=yes",
                    "StrictHostKeyChecking=yes",
                    "ConnectTimeout=10",
                    "ServerAliveInterval=15",
                    "ServerAliveCountMax=2",
                ],
            },
            "instructions": {
                "common": "AGENTS.md",
                "decider": "decider.md",
                "executor": "executor.md",
            },
            "deployment": {
                "adapter": adapter,
                "managed_files": [
                    {"source": runtime_source, "destination": ".agenthub/agent_hub.py"},
                    {"source": "project.json", "destination": ".agenthub/project.json"},
                    {"source": launcher_local, "destination": launcher_rel},
                    {"source": "AGENTS.md", "destination": "AGENTS.md"},
                    {"source": "decider.md", "destination": "decider.md"},
                    {"source": "executor.md", "destination": "executor.md"},
                    {"source": "README.md", "destination": "README.md"},
                ],
            },
        }
        launcher_body = (
            _windows_remote_launcher(str(authority_root), py_rel, ".agenthub\\agent_hub.py", ".agenthub\\project.json", str(authority_state))
            if chosen_shell == "windows_cmd"
            else _posix_remote_launcher(str(authority_root), py_rel, ".agenthub/agent_hub.py", ".agenthub/project.json", str(authority_state))
        )
        files = {
            "project.json": json.dumps(config_data, ensure_ascii=False, indent=2) + "\n",
            "AGENTS.md": _agents_md(project_id, "remote"),
            "decider.md": _role_md("decider", "decider"),
            "executor.md": _role_md("executor", "executor"),
            "README.md": f"# {project_id}\n\nRemote authority registration (`{authority_host}` via SSH `{ssh_host}`).\n",
            launcher_local: launcher_body,
        }
        exec_files = {launcher_local} if chosen_shell == "posix_sh" else set()

    config_mod.validate_config(config_data, offline=mode == "remote")

    written: list[str] = []
    if not force:
        for rel in files:
            candidate = out_dir / rel
            if candidate.exists():
                raise HubError(
                    "input.invalid",
                    tr("err.init.exists", path=candidate),
                    hint=tr("hint.init_force"),
                )

    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        for rel, body in files.items():
            target = out_dir / rel
            target.write_text(body, encoding="utf-8")
            if rel in exec_files and os.name != "nt":
                target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            written.append(str(target))
    else:
        written = [str(out_dir / rel) for rel in files]

    return {
        "project_id": project_id,
        "mode": mode,
        "directory": str(out_dir),
        "dry_run": dry_run,
        "files": written,
    }


def _check(check_id: str, status: str, message: str, *, remediation: str | None = None, details: dict[str, Any] | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": check_id, "status": status, "message": message}
    if remediation:
        entry["remediation"] = remediation
    if details:
        entry["details"] = details
    return entry


def do_doctor(
    config: dict[str, Any],
    config_file: Path,
    agent: str | None,
    device: str,
    *,
    check_remote: bool = False,
    authority_rpc: bool = False,
) -> dict[str, Any]:
    """Run non-mutating environment, config, git, and database health diagnostics."""
    if agent is not None:
        contracts.identity(config, agent, device, "doctor")
    elif device not in config["devices"]:
        raise HubError("identity.device", tr("err.identity.unknown_device", device=device))

    checks: list[dict[str, Any]] = []
    checks.append(_check("config.valid", "pass", f"project {config['project_id']} config schema {config['schema_version']} valid"))

    unknown_top = sorted(set(config) - CANONICAL_CONFIG_KEYS)
    legacy_exec = [key for key in ("concurrency", "isolation") if key in config.get("execution", {})]
    if unknown_top or legacy_exec:
        checks.append(
            _check(
                "config.deprecations",
                "warn",
                f"legacy or non-canonical keys present: top={unknown_top}, execution={legacy_exec}",
                remediation="Remove obsolete registration keys per docs/PROJECT_REGISTRATION.md",
            )
        )
    else:
        checks.append(_check("config.deprecations", "pass", "only canonical Schema 1 keys present"))

    py_ok = sys.version_info >= (3, 10)
    checks.append(
        _check(
            "runtime.python",
            "pass" if py_ok else "fail",
            f"Python {sys.version.split()[0]}",
            remediation=None if py_ok else "Upgrade Python to 3.10 or later",
        )
    )

    try:
        git_ver = subprocess.run(["git", "--version"], capture_output=True, text=True, check=False)
    except OSError:
        git_ver = None
    if git_ver is not None and git_ver.returncode == 0:
        checks.append(_check("runtime.git", "pass", git_ver.stdout.strip()))
    else:
        checks.append(_check("runtime.git", "fail", "git binary not available", remediation="Install Git with worktree support"))

    repo = Path(str(config["execution"]["repository"])).expanduser().resolve()
    if git_ver is None or git_ver.returncode:
        checks.append(_check("git.repository", "fail", "Git repository check unavailable"))
    elif repo.is_dir():
        probe = subprocess.run(
            git_ops.git_argv(str(repo), "rev-parse", "--is-inside-work-tree"),
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0 and probe.stdout.strip() == "true":
            checks.append(_check("git.repository", "pass", str(repo)))
        else:
            checks.append(
                _check("git.repository", "fail", f"not a Git repository: {repo}", remediation="Point execution.repository to a valid Git checkout")
            )
    else:
        checks.append(_check("git.repository", "fail", f"repository path does not exist: {repo}", remediation="Verify execution.repository"))

    wt_root = Path(str(config["execution"]["worktree_root"])).expanduser().resolve()
    wt_lower = str(wt_root).casefold()
    if any(marker in wt_lower for marker in _CLOUD_SYNC_MARKERS):
        checks.append(
            _check(
                "git.worktree_root",
                "warn",
                f"worktree_root appears inside a cloud-synced folder: {wt_root}",
                remediation="Move worktree_root outside cloud-synchronized folders",
            )
        )
    else:
        checks.append(_check("git.worktree_root", "pass", str(wt_root)))

    db_path = Path(str(config["state_authority"]["database"])).expanduser().resolve()
    if not db_path.exists():
        checks.append(_check("state.database", "pass", f"state database not initialized yet ({db_path}); first write initializes Schema {SCHEMA_VERSION}"))
    else:
        try:
            conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=10)
            try:
                version = db.read_schema_version(conn)
                quick = conn.execute("PRAGMA quick_check").fetchone()
                integrity_ok = bool(quick and quick[0] == "ok")
                if not integrity_ok:
                    checks.append(_check("state.database", "fail", f"SQLite quick_check failed: {quick}", remediation="Restore from a verified backup"))
                elif version == SCHEMA_VERSION:
                    checks.append(_check("state.database", "pass", f"SQLite Schema {version}, quick_check=ok"))
                elif version in (4, 5):
                    checks.append(
                        _check(
                            "state.database",
                            "warn",
                            f"SQLite Schema {version} awaiting migration to Schema {SCHEMA_VERSION}",
                            remediation="Back up SQLite state before running the first write command",
                        )
                    )
                else:
                    checks.append(_check("state.database", "fail", f"unsupported SQLite schema version: {version}"))
            finally:
                conn.close()
        except (sqlite3.Error, HubError) as exc:
            checks.append(_check("state.database", "fail", f"unable to read state database: {exc}"))

    remote = config.get("remote", {})
    if remote.get("enabled"):
        launcher_rel = str(remote.get("launcher", ""))
        launcher_path = (config_file.parent / launcher_rel).resolve()
        if os.name != "nt" and remote.get("shell") == "posix_sh" and launcher_path.is_file():
            executable = os.access(launcher_path, os.X_OK)
            checks.append(
                _check(
                    "launcher.permissions",
                    "pass" if executable else "warn",
                    f"{launcher_path} executable={executable}",
                    remediation=None if executable else f"chmod +x {launcher_path}",
                )
            )
        if check_remote:
            if authority_rpc:
                checks.append(_check("remote.ssh", "pass", "SSH RPC reached the configured authority"))
            else:
                command = "cmd /d /c exit 0" if remote.get("shell") == "windows_cmd" else "true"
                try:
                    probe = subprocess.run(
                        [*rpc.ssh_argv(remote), command], capture_output=True, text=True, check=False
                    )
                except OSError as exc:
                    checks.append(_check("remote.ssh", "fail", str(exc), remediation="Install or configure OpenSSH"))
                else:
                    checks.append(_check(
                        "remote.ssh",
                        "pass" if probe.returncode == 0 else "fail",
                        f"ssh {remote['ssh_host']} exit={probe.returncode}",
                        remediation=None if probe.returncode == 0 else (probe.stderr.strip() or "Verify SSH settings"),
                    ))

    counts = {
        level: sum(1 for item in checks if item["status"] == level)
        for level in ("pass", "warn", "fail")
    }
    return {
        "ok": counts["fail"] == 0,
        "project": config["project_id"],
        "summary": counts,
        "checks": checks,
        "warnings": [],
    }
