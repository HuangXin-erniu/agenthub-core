#!/usr/bin/env python3
"""Configuration-driven, hash-verified deployment for an AgentHub project adapter.

Deployment replaces files one by one, which is not a transaction across the file set. The
ordering below is therefore part of the contract, and every step of it exists to keep a bad
transfer or an incompatible pair from leaving the authority unusable:

  1. every staged file is hash-verified BEFORE any file is replaced;
  2. the generation being replaced is copied aside first, so it can be restored;
  3. after the swap the deployed runtime is made to load the deployed configuration, which is
     the only pair of managed files that constrain each other, and the launcher is forced
     executable — the remote proxy runs it as `./.agenthub/agenthub.sh`, and a deploy that
     landed it 0644 would take every proxied command down;
  4. if that check fails, the previous generation is restored automatically.

`--rollback` restores the retained generation on demand. One generation is kept; the next
deployment replaces it.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
STAGING_NAME = "staging"
PREVIOUS_NAME = "staging-previous"
LEGACY_PREVIOUS_NAME = "staging-v23-previous"
ACTIVATE_SCRIPT_NAME = "activate.ps1"
SELF_CHECK_PREFIX = "self-check"

_IGNORED_PKG_PARTS = {"__pycache__"}
_IGNORED_PKG_SUFFIXES = {".pyc", ".pyo"}


def run(command: list[str], capture: bool = False) -> subprocess.CompletedProcess[str] | None:
    if capture:
        return subprocess.run(
            command, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
    subprocess.run(command, check=True)
    return None


def ps_encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _stage_name(index: int, name_hint: str) -> str:
    sanitized = name_hint.replace("/", "__").replace("\\", "__")
    return f"{index:02d}-{sanitized}"


def _package_files(package_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(package_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(package_dir)
        if any(part in _IGNORED_PKG_PARTS for part in rel.parts) or path.suffix in _IGNORED_PKG_SUFFIXES:
            continue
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
            or ".." in destination.replace("\\", "/").split("/")
        ):
            raise SystemExit(f"invalid managed destination: {destination}")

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
                    "sha256": hashlib.sha256(pkg_file.read_bytes()).hexdigest(),
                })
            continue

        if not source.is_file():
            raise SystemExit(f"invalid managed source: {source}")
        entries.append({
            "stage": _stage_name(len(entries), source.name),
            "source": source,
            "destination": destination,
            "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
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
                    "sha256": hashlib.sha256(pkg_file.read_bytes()).hexdigest(),
                })
    return entries


def staging_paths(project_root: str, shell: str) -> tuple[str, str]:
    separator = "\\" if shell == "windows_cmd" else "/"
    base = project_root + separator + ".agenthub" + separator
    return base + STAGING_NAME, base + PREVIOUS_NAME


def legacy_previous_path(project_root: str, shell: str) -> str:
    separator = "\\" if shell == "windows_cmd" else "/"
    return project_root + separator + ".agenthub" + separator + LEGACY_PREVIOUS_NAME


def self_check_targets(project_dir: Path, entries: list[dict[str, str | Path]]) -> tuple[str, str]:
    """The deployed runtime and configuration, identified by their registry sources."""
    runtime = config = ""
    for entry in entries:
        source = Path(str(entry["source"]))
        if source == ROOT / "agent_hub.py":
            runtime = str(entry["destination"])
        elif not runtime and source == ROOT / "src" / "agenthub" / "__init__.py":
            runtime = str(entry["destination"])
        elif source.name == "project.json":
            config = str(entry["destination"])
    return runtime, config


def self_check_code(hub_path: str, config_path: str) -> str:
    """Import the deployed runtime and verify it can load the deployed config."""
    return (
        "import importlib.util as u,pathlib as p,sys as s;"
        f"hp=p.Path({json.dumps(hub_path)});"
        "s.path.insert(0,str(hp.parent.parent if hp.name=='__init__.py' else hp.parent));"
        "h=u.spec_from_file_location('m',str(hp));"
        "m=u.module_from_spec(h);h.loader.exec_module(m);"
        f"c=m.load_config(p.Path({json.dumps(config_path)}));"
        "print('self-check ok',m.VERSION,c['project_id'])"
    )


# ------------------------------------------------------------------ POSIX builders
def activation_script(
    root: str,
    staging: str,
    previous: str,
    entries: list[dict[str, str | Path]],
    reset_state: bool,
    state: str,
    launcher: str,
    hub: str,
    config: str,
) -> str:
    lines = ["set -eu"]
    launcher_stage = next((str(e["stage"]) for e in entries if str(e["destination"]) == launcher), "")
    lines.extend(
        f"test \"$(sha256sum {shlex.quote(staging + '/' + str(e['stage']))} | cut -d' ' -f1)\" = "
        f"{shlex.quote(str(e['sha256']))} || {{ echo 'hash mismatch: {e['stage']}' >&2; exit 1; }}"
        for e in entries
    )
    for entry in entries:
        destination = root + "/" + str(entry["destination"])
        lines.append(
            f"[ -f {shlex.quote(destination)} ] && "
            f"cp -f -- {shlex.quote(destination)} {shlex.quote(previous + '/' + str(entry['stage']))} || true"
        )
    if reset_state:
        lines.append(f"rm -f -- {shlex.quote(state)} {shlex.quote(state + '-wal')} {shlex.quote(state + '-shm')}")
    if launcher_stage:
        lines.append(f"chmod 755 -- {shlex.quote(staging + '/' + launcher_stage)}")
    dest_dirs = sorted({str(PurePosixPath(root) / PurePosixPath(str(e["destination"])).parent) for e in entries})
    for dest_dir in dest_dirs:
        lines.append(f"mkdir -p -- {shlex.quote(dest_dir)}")
    lines.extend(
        f"mv -f -- {shlex.quote(staging + '/' + str(e['stage']))} {shlex.quote(root + '/' + str(e['destination']))}"
        for e in entries
    )
    if hub and config:
        lines.append('PY="${AGENTHUB_PYTHON:-python3}"')
        lines.append('if command -v "$PY" >/dev/null 2>&1; then')
        lines.append(f"  if ! \"$PY\" -B -c {shlex.quote(self_check_code(root + '/' + hub, root + '/' + config))}; then")
        lines.append("    echo 'activation self-check failed; restoring the previous generation' >&2")
        for entry in entries:
            lines.append(
                f"    [ -f {shlex.quote(previous + '/' + str(entry['stage']))} ] && "
                f"cp -f -- {shlex.quote(previous + '/' + str(entry['stage']))} "
                f"{shlex.quote(root + '/' + str(entry['destination']))} || true"
            )
        if launcher:
            lines.append(f"    chmod 755 -- {shlex.quote(root + '/' + launcher)}")
        lines.append("    exit 1")
        lines.append("  fi")
        lines.append("else")
        lines.append(f"  echo '{SELF_CHECK_PREFIX} skipped: no python interpreter on PATH' >&2")
        lines.append("fi")
    else:
        lines.append(f"echo '{SELF_CHECK_PREFIX} skipped: runtime or configuration not identified' >&2")
    lines.append(f"rm -rf -- {shlex.quote(staging)}")
    return "\n".join(lines)


def verify_script(root: str, entries: list[dict[str, str | Path]]) -> str:
    """Read-only: print `<sha256>  <path>` for each deployed file, exactly like sha256sum."""
    return "\n".join(f"sha256sum {shlex.quote(root + '/' + str(e['destination']))}" for e in entries)


def rollback_script(
    root: str,
    previous: str,
    entries: list[dict[str, str | Path]],
    launcher: str,
    hub: str,
    config: str,
    legacy_previous: str | None = None,
) -> str:
    lines = ["set -eu"]
    if legacy_previous:
        lines.append(
            f"[ ! -d {shlex.quote(previous)} ] && [ -d {shlex.quote(legacy_previous)} ] && "
            f"mv -- {shlex.quote(legacy_previous)} {shlex.quote(previous)} || true"
        )
    lines.append(
        f"test -d {shlex.quote(previous)} || "
        "{ echo 'no retained generation to roll back to' >&2; exit 1; }"
    )
    for entry in entries:
        stage = shlex.quote(previous + "/" + str(entry["stage"]))
        destination = shlex.quote(root + "/" + str(entry["destination"]))
        lines.append(
            f"if [ -f {stage} ]; then mkdir -p -- {shlex.quote(str(PurePosixPath(root) / PurePosixPath(str(entry['destination'])).parent))}; "
            f"cp -f -- {stage} {destination}; echo 'restored {entry['destination']}'; fi"
        )
    if launcher:
        lines.append(f"chmod 755 -- {shlex.quote(root + '/' + launcher)}")
    if hub and config:
        lines.append('PY="${AGENTHUB_PYTHON:-python3}"')
        lines.append('if command -v "$PY" >/dev/null 2>&1; then')
        lines.append(f"  \"$PY\" -B -c {shlex.quote(self_check_code(root + '/' + hub, root + '/' + config))}")
        lines.append("else")
        lines.append(f"  echo '{SELF_CHECK_PREFIX} skipped: no python interpreter on PATH' >&2")
        lines.append("fi")
    return "\n".join(lines)


# ---------------------------------------------------------------- Windows builders
def ps_quote(code: str) -> str:
    """Escape Python source for embedding in a PowerShell double-quoted string."""
    return code.replace('"', '""')


def activation_script_windows(
    root: str,
    staging: str,
    previous: str,
    entries: list[dict[str, str | Path]],
    reset_state: bool,
    state: str,
    launcher: str,
    hub: str,
    config: str,
) -> str:
    lines = [
        "$ErrorActionPreference='Stop'",
        "$ProgressPreference='SilentlyContinue'",
        f"$staging='{staging}'",
        f"$previous='{previous}'",
    ]
    lines.extend(
        f"if((Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $staging '{e['stage']}')).Hash.ToLower() "
        f"-ne '{e['sha256']}') {{ throw 'hash mismatch: {e['stage']}' }}"
        for e in entries
    )
    for entry in entries:
        destination = str(PureWindowsPath(root) / PureWindowsPath(str(entry["destination"])))
        lines.append(
            f"if(Test-Path -LiteralPath '{destination}') "
            f"{{ Copy-Item -Force -LiteralPath '{destination}' -Destination (Join-Path $previous '{entry['stage']}') }}"
        )
    if reset_state:
        lines.append(f"Remove-Item -Force -ErrorAction SilentlyContinue '{state}*'")
    dest_dirs = sorted({str((PureWindowsPath(root) / PureWindowsPath(str(e["destination"]))).parent) for e in entries})
    for dest_dir in dest_dirs:
        lines.append(f"New-Item -ItemType Directory -Force -Path '{dest_dir}' | Out-Null")
    lines.extend(
        f"Move-Item -Force (Join-Path $staging '{e['stage']}') "
        f"'{PureWindowsPath(root) / PureWindowsPath(str(e['destination']))}'"
        for e in entries
    )
    if hub and config:
        hub_win = str(PureWindowsPath(root) / PureWindowsPath(hub))
        cfg_win = str(PureWindowsPath(root) / PureWindowsPath(config))
        lines.append(f"& python -B -c \"{ps_quote(self_check_code(hub_win, cfg_win))}\"")
        lines.append("if($LASTEXITCODE -ne 0) {")
        lines.append("  Write-Output 'activation self-check failed; restoring the previous generation'")
        for entry in entries:
            destination = str(PureWindowsPath(root) / PureWindowsPath(str(entry["destination"])))
            lines.append(
                f"  if(Test-Path -LiteralPath (Join-Path $previous '{entry['stage']}')) "
                f"{{ Copy-Item -Force (Join-Path $previous '{entry['stage']}') '{destination}' }}"
            )
        lines.append("  exit 1")
        lines.append("}")
    else:
        lines.append(f"Write-Output '{SELF_CHECK_PREFIX} skipped: runtime or configuration not identified'")
    lines.append("Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $staging")
    lines.append("Write-Output 'AgentHub activation complete'")
    return "\n".join(lines)


def verify_script_windows(root: str, entries: list[dict[str, str | Path]]) -> str:
    """Read-only counterpart of verify_script, printing `<destination> <hash|missing>`."""
    lines = ["$ErrorActionPreference='Stop'", "$ProgressPreference='SilentlyContinue'"]
    for entry in entries:
        destination = str(PureWindowsPath(root) / PureWindowsPath(str(entry["destination"])))
        lines.append(
            f"if(Test-Path -LiteralPath '{destination}') "
            f"{{ Write-Output (\"{entry['destination']} \" + (Get-FileHash -Algorithm SHA256 -LiteralPath '{destination}').Hash.ToLower()) }} "
            f"else {{ Write-Output \"{entry['destination']} missing\" }}"
        )
    return "\n".join(lines)


def rollback_script_windows(
    root: str,
    previous: str,
    entries: list[dict[str, str | Path]],
    launcher: str,
    hub: str,
    config: str,
    legacy_previous: str | None = None,
) -> str:
    lines = ["$ErrorActionPreference='Stop'", f"$previous='{previous}'"]
    if legacy_previous:
        lines.append(
            f"if((-not (Test-Path -LiteralPath $previous)) -and (Test-Path -LiteralPath '{legacy_previous}')) "
            f"{{ Move-Item -Force '{legacy_previous}' $previous }}"
        )
    lines.append(
        "if(-not (Test-Path -LiteralPath $previous)) { Write-Error 'no retained generation to roll back to'; exit 1 }"
    )
    for entry in entries:
        destination = str(PureWindowsPath(root) / PureWindowsPath(str(entry["destination"])))
        dest_dir = str(PureWindowsPath(destination).parent)
        lines.append(
            f"if(Test-Path -LiteralPath (Join-Path $previous '{entry['stage']}')) "
            f"{{ New-Item -ItemType Directory -Force -Path '{dest_dir}' | Out-Null; "
            f"Copy-Item -Force (Join-Path $previous '{entry['stage']}') '{destination}'; "
            f"Write-Output 'restored {entry['destination']}' }}"
        )
    if hub and config:
        hub_win = str(PureWindowsPath(root) / PureWindowsPath(hub))
        cfg_win = str(PureWindowsPath(root) / PureWindowsPath(config))
        lines.append(f"& python -B -c \"{ps_quote(self_check_code(hub_win, cfg_win))}\"")
        lines.append("if($LASTEXITCODE -ne 0) { Write-Error 'the restored generation did not pass its self-check'; exit 1 }")
    return "\n".join(lines)


# ------------------------------------------------------------------------ execution
def report_self_check(output: str) -> str:
    for line in output.splitlines():
        if line.strip().startswith(SELF_CHECK_PREFIX):
            return line.strip()
    return "no self-check line reported"


def enforce_idle(inflight: list[dict[str, object]] | None, require_idle: bool) -> str:
    if not inflight:
        return ""
    summary = ", ".join(f"{item['task_id']}({item['status']})" for item in inflight)
    if require_idle:
        raise SystemExit(
            f"{len(inflight)} task(s) are not finished: {summary}; finish them or drop --require-idle"
        )
    return summary


def report_failure(verb: str, project: str, exc: subprocess.CalledProcessError) -> int:
    print(
        json.dumps(
            {
                verb: False,
                "project": project,
                "stdout": (exc.stdout or "").strip(),
                "stderr": (exc.stderr or "").strip(),
            },
            ensure_ascii=False,
            indent=2,
        ),
        file=sys.stderr,
    )
    return 1


def active_tasks(host: str, state: str) -> tuple[list[dict[str, object]] | None, str]:
    """Read-only view of non-terminal tasks, so an operator knows what is in flight."""
    query = (
        "import json,sqlite3;"
        f"c=sqlite3.connect({json.dumps('file:' + state + '?mode=ro')},uri=True);"
        "print(json.dumps([{'task_id':r[0],'status':r[1],'assignee':r[2],'claimed_by':r[3]}"
        ' for r in c.execute("SELECT task_id,status,assignee,claimed_by FROM tasks '
        "WHERE status NOT IN ('closed','cancelled')\")]))"
    )
    script = (
        f"if [ ! -f {shlex.quote(state)} ]; then echo '[]'; exit 0; fi\n"
        'PY="${AGENTHUB_PYTHON:-python3}"\n'
        'command -v "$PY" >/dev/null 2>&1 || { echo \'[]\'; exit 0; }\n'
        f'"$PY" -B -c {shlex.quote(query)}'
    )
    result = subprocess.run(
        ["ssh", host, "sh", "-c", shlex.quote(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode:
        return None, (result.stderr.strip() or "state could not be read")
    try:
        parsed = json.loads(result.stdout.strip() or "[]")
    except ValueError:
        return None, "state query returned unreadable output"
    if not isinstance(parsed, list):
        return None, "state query returned an unexpected shape"
    return parsed, ""


def deploy_posix(
    host: str,
    root: str,
    staging: str,
    previous: str,
    entries: list[dict[str, str | Path]],
    reset_state: bool,
    state: str,
    launcher: str,
    hub: str,
    config: str,
) -> str:
    directories = sorted({str(PurePosixPath(root) / PurePosixPath(str(e["destination"])).parent) for e in entries})
    prepare = (
        "set -eu; "
        + f"rm -rf -- {shlex.quote(staging)} {shlex.quote(previous)}; "
        + "mkdir -p -- "
        + " ".join(shlex.quote(value) for value in [staging, previous, *directories])
    )
    run(["ssh", host, "sh", "-c", shlex.quote(prepare)])
    with tempfile.TemporaryDirectory(prefix="agenthub-stage-") as local_stage_raw:
        local_stage = Path(local_stage_raw)
        staged_paths: list[str] = []
        for entry in entries:
            staged_file = local_stage / str(entry["stage"])
            shutil.copy2(entry["source"], staged_file)
            staged_paths.append(str(staged_file))
        run(["scp", *staged_paths, f"{host}:{staging}/"])
    script = activation_script(root, staging, previous, entries, reset_state, state, launcher, hub, config)
    result = run(["ssh", host, "sh", "-c", shlex.quote(script)], capture=True)
    return result.stdout if result else ""


def deploy_windows(
    host: str,
    root: str,
    staging: str,
    previous: str,
    entries: list[dict[str, str | Path]],
    reset_state: bool,
    state: str,
    launcher: str,
    hub: str,
    config: str,
    local: bool,
) -> str:
    directories = sorted({str((PureWindowsPath(root) / PureWindowsPath(str(e["destination"]))).parent) for e in entries})
    prepare = (
        "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
        f"Remove-Item -Recurse -Force -ErrorAction SilentlyContinue '{staging}','{previous}'; "
        + "; ".join(f"New-Item -ItemType Directory -Force -Path '{value}' | Out-Null" for value in [staging, previous, *directories])
    )
    if local:
        run(["powershell", "-NoProfile", "-EncodedCommand", ps_encoded(prepare)])
    else:
        run(["ssh", host, "powershell", "-NoProfile", "-EncodedCommand", ps_encoded(prepare)])
    if local:
        for entry in entries:
            shutil.copy2(entry["source"], PureWindowsPath(staging) / str(entry["stage"]))
    else:
        with tempfile.TemporaryDirectory(prefix="agenthub-stage-") as local_stage_raw:
            local_stage = Path(local_stage_raw)
            staged_paths: list[str] = []
            for entry in entries:
                staged_file = local_stage / str(entry["stage"])
                shutil.copy2(entry["source"], staged_file)
                staged_paths.append(str(staged_file))
            run(["scp", *staged_paths, f"{host}:{staging.replace(chr(92), '/')}/"])
    activate = activation_script_windows(root, staging, previous, entries, reset_state, state, launcher, hub, config)
    remote_script = root + "\\.agenthub\\" + ACTIVATE_SCRIPT_NAME
    with tempfile.TemporaryDirectory(prefix="agenthub-deploy-") as temp:
        local_script = Path(temp) / ACTIVATE_SCRIPT_NAME
        local_script.write_text(activate, encoding="utf-8-sig")
        if local:
            shutil.copy2(local_script, PureWindowsPath(remote_script))
        else:
            run(["scp", str(local_script), f"{host}:{remote_script.replace(chr(92), '/')}"])
    invocation = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", remote_script]
    result = run(["ssh", host, *invocation], capture=True) if not local else run(invocation, capture=True)
    cleanup = f"Remove-Item -Force -ErrorAction SilentlyContinue '{remote_script}'"
    if local:
        run(["powershell", "-NoProfile", "-EncodedCommand", ps_encoded(cleanup)])
    else:
        run(["ssh", host, "powershell", "-NoProfile", "-EncodedCommand", ps_encoded(cleanup)])
    return result.stdout if result else ""


def verify_posix(host: str, root: str, entries: list[dict[str, str | Path]]) -> list[dict[str, object]]:
    result = subprocess.run(
        ["ssh", host, "sh", "-c", shlex.quote(verify_script(root, entries))],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    deployed_by_path: dict[str, str] = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 2:
            deployed_by_path[fields[-1]] = fields[0]
    report: list[dict[str, object]] = []
    for entry in entries:
        expected = str(entry["sha256"])
        deployed = deployed_by_path.get(root + "/" + str(entry["destination"]))
        report.append({
            "destination": str(entry["destination"]),
            "registry": expected,
            "deployed": deployed,
            "match": deployed == expected,
        })
    return report


def verify_windows(host: str, root: str, entries: list[dict[str, str | Path]], local: bool) -> list[dict[str, object]]:
    encoded = ps_encoded(verify_script_windows(root, entries))
    command = ["powershell", "-NoProfile", "-EncodedCommand", encoded]
    result = run(command, capture=True) if local else run(["ssh", host, *command], capture=True)
    deployed: dict[str, str] = {}
    for line in (result.stdout if result else "").splitlines():
        fields = line.rsplit(" ", 1)
        if len(fields) == 2:
            deployed[fields[0].strip()] = "" if fields[1].strip() == "missing" else fields[1].strip()
    report: list[dict[str, object]] = []
    for entry in entries:
        expected = str(entry["sha256"])
        found = deployed.get(str(entry["destination"]))
        report.append({
            "destination": str(entry["destination"]),
            "registry": expected,
            "deployed": found,
            "match": found == expected,
        })
    return report


def is_local_windows_target(host: str) -> bool:
    return os.name == "nt" and host.casefold() in {"windows", "localhost", "127.0.0.1", "::1"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--reset-state", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--require-idle", action="store_true")
    args = parser.parse_args(argv)
    project_dir = ROOT / "projects" / args.project
    config_path = project_dir / "project.json"
    if not config_path.is_file():
        raise SystemExit(f"unknown project registration: {args.project}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if config.get("project_id") != args.project:
        raise SystemExit("project directory and project_id mismatch")
    remote = config.get("remote", {})
    host, project_root = remote.get("ssh_host"), remote.get("project_root")
    shell = remote.get("shell")
    if not host or not project_root or shell not in {"windows_cmd", "posix_sh"}:
        raise SystemExit("remote ssh_host/project_root/shell is incomplete")
    expected_adapter = {"windows_cmd": "ssh_atomic_windows", "posix_sh": "ssh_atomic_posix"}[shell]
    if config.get("deployment", {}).get("adapter") != expected_adapter:
        raise SystemExit(f"deployment.adapter must be {expected_adapter}")
    entries = load_entries(project_dir, config)
    staging, previous = staging_paths(project_root, shell)
    legacy_prev = legacy_previous_path(project_root, shell)
    state = config["state_authority"]["database"]
    launcher = str(remote.get("launcher", ""))
    hub, deployed_config = self_check_targets(project_dir, entries)
    local_windows = is_local_windows_target(host)
    inflight, state_note = active_tasks(host, state)

    if args.verify:
        report = (
            verify_posix(host, project_root, entries)
            if shell == "posix_sh"
            else verify_windows(host, project_root, entries, local_windows)
        )
        ok = all(item["match"] for item in report)
        print(
            json.dumps(
                {
                    "verify": True,
                    "ok": ok,
                    "project": args.project,
                    "host": host,
                    "files": report,
                    "active_tasks": inflight,
                    "state_note": state_note,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if ok else 1
    if args.dry_run:
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "project": args.project,
                    "host": host,
                    "shell": shell,
                    "files": [
                        {"source": str(e["source"]), "destination": e["destination"], "sha256": e["sha256"]}
                        for e in entries
                    ],
                    "self_check_targets": {"runtime": hub, "config": deployed_config, "launcher": launcher},
                    "active_tasks": inflight,
                    "state_note": state_note,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    inflight_summary = enforce_idle(inflight, args.require_idle)
    if inflight_summary:
        print(
            json.dumps(
                {
                    "warning": "tasks are in flight; a deployment never touches the state database and these tasks continue across it",
                    "active_tasks": inflight,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    if args.rollback:
        try:
            if shell == "posix_sh":
                script = rollback_script(
                    project_root, previous, entries, launcher, hub, deployed_config, legacy_previous=legacy_prev
                )
                result = run(["ssh", host, "sh", "-c", shlex.quote(script)], capture=True)
            else:
                script = rollback_script_windows(
                    project_root, previous, entries, launcher, hub, deployed_config, legacy_previous=legacy_prev
                )
                command = ["powershell", "-NoProfile", "-EncodedCommand", ps_encoded(script)]
                result = run(command, capture=True) if local_windows else run(["ssh", host, *command], capture=True)
        except subprocess.CalledProcessError as exc:
            return report_failure("rolled_back", args.project, exc)
        output = result.stdout if result else ""
        print(
            json.dumps(
                {
                    "rolled_back": True,
                    "project": args.project,
                    "host": host,
                    "restored": [
                        line.split(" ", 1)[1] for line in output.splitlines() if line.startswith("restored ")
                    ],
                    "self_check": report_self_check(output),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    try:
        if shell == "windows_cmd":
            output = deploy_windows(
                host,
                project_root,
                staging,
                previous,
                entries,
                args.reset_state,
                state,
                launcher,
                hub,
                deployed_config,
                local_windows,
            )
        else:
            output = deploy_posix(
                host,
                project_root,
                staging,
                previous,
                entries,
                args.reset_state,
                state,
                launcher,
                hub,
                deployed_config,
            )
    except subprocess.CalledProcessError as exc:
        return report_failure("deployed", args.project, exc)
    print(
        json.dumps(
            {
                "deployed": True,
                "project": args.project,
                "host": host,
                "shell": shell,
                "files": [{"destination": e["destination"], "sha256": e["sha256"]} for e in entries],
                "previous_generation": previous,
                "self_check": report_self_check(output),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
