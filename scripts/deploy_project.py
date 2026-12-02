#!/usr/bin/env python3
"""Stage and deploy managed AgentHub files to the configured authority."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKER = Path(__file__).with_name("deploy_worker.py")
_DEFAULT_SSH_OPTIONS = ("BatchMode=yes", "StrictHostKeyChecking=yes", "ConnectTimeout=10")
_IGNORED_PKG_PARTS = {"__pycache__"}
_IGNORED_PKG_SUFFIXES = {".pyc", ".pyo"}


def _stage_name(index: int, name_hint: str) -> str:
    sanitized = name_hint.replace("/", "__").replace("\\", "__")
    if not re.fullmatch(r"[A-Za-z0-9._ -]+", sanitized):
        sanitized = hashlib.sha256(sanitized.encode("utf-8")).hexdigest()
    return f"{index:02d}-{sanitized}"


def _package_files(package_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(package_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(package_dir)
        if any(part in _IGNORED_PKG_PARTS for part in rel.parts) or path.suffix in _IGNORED_PKG_SUFFIXES:
            continue
        if not path.resolve().is_relative_to(package_dir.resolve()):
            raise ValueError(f"package file escapes the source tree: {rel}")
        files.append(path)
    return files


def load_entries(project_dir: Path, config: dict) -> list[dict[str, str | Path]]:
    raw_entries = config.get("deployment", {}).get("managed_files")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise SystemExit("project.json deployment.managed_files must be a non-empty list")
    entries: list[dict[str, str | Path]] = []
    package_dir = ROOT / "src" / "agenthub"
    for raw in raw_entries:
        source = (project_dir / raw["source"]).resolve()
        if not source.is_relative_to(ROOT):
            raise SystemExit(f"invalid managed source: {source}")
        destination = raw.get("destination")
        if (
            not isinstance(destination, str)
            or not destination.strip()
            or any(ord(char) < 32 for char in destination)
            or PurePosixPath(destination.replace("\\", "/")).is_absolute()
            or PureWindowsPath(destination).drive
            or ".." in destination.replace("\\", "/").split("/")
        ):
            raise SystemExit(f"invalid managed destination: {destination}")

        destination = PurePosixPath(destination.replace("\\", "/")).as_posix()

        if source.is_dir():
            if not package_dir.is_dir() or source != package_dir.resolve():
                raise SystemExit(f"unsupported managed directory source: {source}")
            dest_base = PurePosixPath(destination.replace("\\", "/"))
            for pkg_file in _package_files(package_dir):
                rel = pkg_file.relative_to(package_dir).as_posix()
                dest_rel = (dest_base / rel).as_posix()
                entries.append({
                    "stage": _stage_name(len(entries), f"agenthub/{rel}"),
                    "source": pkg_file,
                    "destination": dest_rel,
                    "sha256": source_hash(pkg_file),
                })
            continue

        if not source.is_file():
            raise SystemExit(f"invalid managed source: {source}")
        entries.append({
            "stage": _stage_name(len(entries), source.name),
            "source": source,
            "destination": destination,
            "sha256": source_hash(source),
        })
        # Expand sibling src/agenthub package automatically when deploying the compatibility shim.
        if source == (ROOT / "agent_hub.py").resolve() and package_dir.is_dir():
            dest_parent = PurePosixPath(destination.replace("\\", "/")).parent
            for pkg_file in _package_files(package_dir):
                rel = pkg_file.relative_to(package_dir).as_posix()
                dest_rel = (dest_parent / "agenthub" / rel).as_posix()
                entries.append({
                    "stage": _stage_name(len(entries), f"agenthub/{rel}"),
                    "source": pkg_file,
                    "destination": dest_rel,
                    "sha256": source_hash(pkg_file),
                })
    destinations = set()
    state = config.get("state_authority", {}).get("database")
    for entry in entries:
        destination = str(entry["destination"])
        path = (PureWindowsPath(destination) if config.get("remote", {}).get("shell") == "windows_cmd"
                else PurePosixPath(destination))
        if path in destinations or any(
            path.is_relative_to(other) or other.is_relative_to(path) for other in destinations
        ):
            raise ValueError(f"overlapping managed destinations: {destination}")
        destinations.add(path)
        if isinstance(state, str):
            local_state = Path(state).expanduser()
            local_source = Path(entry["source"])
            protected = [local_state, *(Path(state + suffix).expanduser() for suffix in ("-wal", "-shm", "-journal"))]
            if any(local_source == candidate.resolve() for candidate in protected):
                raise ValueError(f"SQLite state cannot be a managed source: {local_source.name}")
    return entries


def source_hash(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith((b"SQLite format 3\0", b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83",
                        b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7")):
        raise ValueError(f"SQLite state cannot be a managed source: {path.name}")
    return hashlib.sha256(data).hexdigest()


def self_check_targets(project_dir: Path, entries: list[dict[str, str | Path]]) -> tuple[str, str]:
    runtime = deployed_config = ""
    for entry in entries:
        source = Path(entry["source"])
        if source == ROOT / "agent_hub.py":
            runtime = str(entry["destination"])
        elif not runtime and source == ROOT / "src" / "agenthub" / "__init__.py":
            runtime = str(entry["destination"])
        elif source == project_dir / "project.json":
            deployed_config = str(entry["destination"])
    return runtime, deployed_config


def remote_options(remote: dict[str, Any]) -> list[str]:
    return [argument for option in remote.get("ssh_options", _DEFAULT_SSH_OPTIONS) for argument in ("-o", option)]


def call_worker(request: dict[str, Any], remote: dict[str, Any], local: bool) -> dict[str, Any]:
    source = WORKER.read_text(encoding="utf-8-sig")
    job = json.dumps(request, ensure_ascii=True)
    payload = (source + f"\nraise SystemExit(main(json.loads({job!r})))\n").encode("utf-8")
    if local:
        command = [sys.executable, "-B", "-"]
    else:
        execute = "python -B -" if remote["shell"] == "windows_cmd" else (
            "sh -c " + shlex.quote('exec "${AGENTHUB_PYTHON:-python3}" -B -')
        )
        command = ["ssh", "-T", "-o", "StdinNull=no", *remote_options(remote), "--", remote["ssh_host"], execute]
    result = subprocess.run(command, input=payload, capture_output=True, check=True)
    reply = json.loads(result.stdout)
    if not isinstance(reply, dict):
        raise ValueError("authority returned an unexpected deployment response")
    return reply


def transfer(
    entries: list[dict[str, str | Path]], stage: str, remote: dict[str, Any], local: bool
) -> None:
    if local:
        for entry in entries:
            shutil.copy2(entry["source"], Path(stage) / str(entry["stage"]))
        return
    with tempfile.TemporaryDirectory(prefix="agenthub-stage-") as temp:
        sources = []
        for entry in entries:
            path = Path(temp) / str(entry["stage"])
            shutil.copy2(entry["source"], path)
            sources.append(str(path))
        subprocess.run(
            ["scp", *remote_options(remote), "--", *sources, f"{remote['ssh_host']}:{stage}/"],
            capture_output=True, check=True,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--reset-state", action="store_true", help=argparse.SUPPRESS)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--dry-run", action="store_true")
    operation.add_argument("--verify", action="store_true")
    operation.add_argument("--rollback", action="store_true")
    parser.add_argument("--require-idle", action="store_true")
    args = parser.parse_args(argv)
    if args.reset_state:
        parser.error("--reset-state is no longer supported by deployment; maintain SQLite separately")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", args.project) or args.project in {".", ".."}:
        parser.error("invalid project identifier")

    project_dir = ROOT / "projects" / args.project
    config_path = project_dir / "project.json"
    if not config_path.is_file():
        parser.error("unknown project registration")

    action = "verify" if args.verify else "preview" if args.dry_run else "rollback" if args.rollback else "deploy"
    success_key = {"verify": "verify", "preview": "dry_run", "rollback": "rolled_back", "deploy": "deployed"}[action]
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if config.get("project_id") != args.project:
            raise ValueError("project directory and project_id mismatch")
        remote = config.get("remote", {})
        shell = remote.get("shell")
        adapters = {"posix_sh": "ssh_atomic_posix", "windows_cmd": "ssh_atomic_windows"}
        host, root = remote.get("ssh_host"), remote.get("project_root")
        if shell not in adapters or not isinstance(host, str) or not host or host.startswith("-") or not root:
            raise ValueError("remote ssh_host/project_root/shell is incomplete")
        if config.get("deployment", {}).get("adapter") != adapters[shell]:
            raise ValueError(f"deployment.adapter must be {adapters[shell]}")
        entries = load_entries(project_dir, config)
        hub, deployed_config = self_check_targets(project_dir, entries)
        launcher = str(remote.get("launcher", "")).replace("\\", "/")
        state = config["state_authority"]["database"]
        if not isinstance(state, str) or not state.strip():
            raise ValueError("authority state database must be a path")
        local = shell == "windows_cmd" and sys.platform == "win32" and host.lower() in {
            "local", "localhost", ".", "127.0.0.1"
        }
        request = {
            "root": root, "state": state, "generation": uuid.uuid4().hex,
            "launcher": launcher, "hub": hub, "config": deployed_config,
            "require_idle": args.require_idle,
            "entries": [{key: value for key, value in entry.items() if key != "source"} for entry in entries],
        }
        if action == "deploy":
            if hub and Path(ROOT / "src/agenthub/constants.py").is_file():
                version_line = re.search(r'^VERSION = "([^"]+)"', (ROOT / "src/agenthub/constants.py").read_text(
                    encoding="utf-8"
                ), re.MULTILINE)
                if version_line:
                    request["version"] = version_line.group(1)
            prepared = call_worker({**request, "operation": "prepare"}, remote, local)
            transfer(entries, prepared["stage"], remote, local)
        reply = call_worker({**request, "operation": action}, remote, local)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        error = (exc.stderr or b"").decode("utf-8", "replace").strip() if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        print(json.dumps({success_key: False, "project": args.project, "stderr": error or str(exc)}), file=sys.stderr)
        return 1

    report = {success_key: True, "project": args.project, "host": host}
    if action == "verify":
        report.update(reply, ok=all(entry["match"] for entry in reply["files"]))
    elif action == "preview":
        report.update(reply, shell=shell, files=[
            {key: str(entry[key]) for key in ("source", "destination", "sha256")} for entry in entries
        ], self_check_targets={"runtime": hub, "config": deployed_config, "launcher": launcher})
    elif action == "rollback":
        report.update(reply)
    else:
        reply.pop("restored", None)
        report.update(reply, shell=shell, files=[
            {key: entry[key] for key in ("destination", "sha256")} for entry in entries
        ])
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
