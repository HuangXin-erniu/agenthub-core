"""Authority-side implementation shared by local and SSH deployments."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

STAGING = "staging"
PREVIOUS = "staging-previous"
LEGACY = "staging-v23-previous"
JOURNAL = "deploy-state.json"
LOCK = "deploy.lock"
RESERVED = {STAGING, PREVIOUS, LEGACY, JOURNAL, LOCK, "activate.ps1"}


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.sha256(source.read()).hexdigest()


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextlib.contextmanager
def deployment_lock(path: Path):
    if os.name == "nt":
        import msvcrt

        def lock(handle, acquire):
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        def lock(handle, acquire):
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)

    with path.open("a+b") as handle:
        deadline = time.monotonic() + 30
        while True:
            try:
                lock(handle, True)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError("could not acquire the authority deployment lock") from exc
                time.sleep(0.1)
        try:
            yield
        finally:
            lock(handle, False)


def safe_path(root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative).parts
    if (not parts or any(part in {".", "..", "/"} or ":" in part or "\\" in part for part in parts)
            or any(ord(char) < 32 for char in relative)):
        raise ValueError(f"invalid deployment path: {relative!r}")
    target = root.joinpath(*parts)
    if target != target.resolve():
        raise ValueError(f"deployment path may not traverse links: {relative}")
    return target


def managed_target(root: Path, state: Path, destination: str) -> Path:
    target = safe_path(root, destination)
    protected = [state, *(state.with_name(state.name + suffix) for suffix in ("-wal", "-shm", "-journal"))]
    protected.extend(root / ".agenthub" / name for name in RESERVED)
    if target == root / ".agenthub" or any(
        target == entry or target.is_relative_to(entry) or entry.is_relative_to(target) for entry in protected
    ):
        raise ValueError(f"managed destination overlaps protected deployment or SQLite state: {destination}")
    return target


def active_tasks(state: Path) -> tuple[list[dict[str, Any]] | None, str]:
    try:
        state.stat()
    except FileNotFoundError:
        return [], ""
    except OSError as exc:
        return None, f"state query failed: {exc}"
    try:
        with contextlib.closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT task_id,status,assignee,claimed_by FROM tasks WHERE status NOT IN ('closed','cancelled')"
            )
            return [dict(row) for row in rows], ""
    except sqlite3.Error as exc:
        return None, f"state query failed: {exc}"


def check_idle(inflight: list[dict[str, Any]] | None, require_idle: bool, note: str) -> None:
    if require_idle and inflight is None:
        raise RuntimeError(f"cannot confirm that the authority is idle: {note}")
    if require_idle and inflight:
        summary = ", ".join(f"{item['task_id']}({item['status']})" for item in inflight)
        raise RuntimeError(f"authority has unfinished tasks: {summary}")


def inspect_state(state: Path, request: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, str]:
    inflight, note = active_tasks(state)
    check_idle(inflight, request["require_idle"], note)
    return inflight, note


def write_temp(target: Path, data: bytes | Path, *, mode: int | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".agenthub-")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            if isinstance(data, Path):
                with data.open("rb") as source:
                    shutil.copyfileobj(source, output)
            else:
                output.write(data)
            if mode is not None:
                temp.chmod(mode)
            output.flush()
            os.fsync(output.fileno())
        temp.replace(target)
        sync_directory(target.parent)
    finally:
        temp.unlink(missing_ok=True)


def save_json(path: Path, data: Any) -> None:
    write_temp(path, json.dumps(data, ensure_ascii=True).encode("ascii"))


def snapshot(root: Path, state: Path, directory: Path, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    directory.mkdir(parents=True)
    backup = []
    for entry in entries:
        name = entry["stage"]
        target = managed_target(root, state, entry["destination"])
        if target.exists() and not target.is_file():
            raise ValueError(f"managed destination is not a regular file: {target}")
        item = {"destination": entry["destination"], "stage": name, "sha256": None, "mode": None}
        if target.exists():
            mode = stat.S_IMODE(target.stat().st_mode)
            copy = safe_path(directory, name)
            write_temp(copy, target)
            item.update(sha256=sha256(copy), mode=mode)
        backup.append(item)
    save_json(directory / "manifest.json", backup)
    sync_directory(directory.parent)
    return backup


def verify_files(directory: Path, entries: list[dict[str, Any]]) -> None:
    for entry in entries:
        expected = entry["sha256"]
        if expected is not None:
            path = safe_path(directory, entry["stage"])
            if not path.is_file() or sha256(path) != expected:
                raise ValueError(f"hash mismatch: {entry['stage']}")


def replace_files(root: Path, state: Path, directory: Path, entries: list[dict[str, Any]]) -> None:
    verify_files(directory, entries)
    for entry in entries:
        target = managed_target(root, state, entry["destination"])
        expected = entry["sha256"]
        if expected is None:
            if target.exists():
                target.unlink()
                sync_directory(target.parent)
        elif (not target.is_file() or sha256(target) != expected
              or (os.name != "nt" and stat.S_IMODE(target.stat().st_mode) != entry["mode"])):
            write_temp(target, safe_path(directory, entry["stage"]), mode=entry["mode"])


def self_check(root: Path, state: Path, hub: str, config: str, version: str | None) -> str:
    if not hub or not config:
        return "self-check skipped: runtime or configuration not identified"
    script = (
        "import importlib.util as u,pathlib as p,sys as s;"
        "hp=p.Path(s.argv[1]); package=hp.name=='__init__.py';"
        "s.path.insert(0,str(hp.parent.parent if package else hp.parent));"
        "name='agenthub' if package else 'deployed_runtime';"
        "h=u.spec_from_file_location(name,str(hp));m=u.module_from_spec(h);s.modules[name]=m;"
        "h.loader.exec_module(m);c=m.load_config(p.Path(s.argv[2]));"
        "assert not s.argv[3] or m.VERSION==s.argv[3], ('unexpected runtime version',m.VERSION,s.argv[3]);"
        "print('self-check ok',m.VERSION,c['project_id'])"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(managed_target(root, state, hub)),
         str(managed_target(root, state, config)), version or ""],
        cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if result.returncode:
        raise RuntimeError(f"activation self-check failed: {result.stderr.strip() or result.returncode}")
    return result.stdout.strip()


def legacy_snapshot(meta: Path, entries: list[dict[str, Any]], launcher: str) -> tuple[Path, list[dict[str, Any]]]:
    expected = {entry["stage"] for entry in entries}
    if len({name.partition("-")[2] for name in expected}) != len(entries):
        raise ValueError("legacy rollback file names are ambiguous")
    for name in (PREVIOUS, LEGACY):
        directory = safe_path(meta, name)
        if not directory.is_dir():
            continue
        actual = {path.name for path in directory.iterdir() if path.name != ".snapshots"}
        if not actual:
            continue
        if actual != expected:
            raise ValueError("legacy rollback files do not map completely to managed destinations")
        backup = []
        for entry in entries:
            path = safe_path(directory, entry["stage"])
            mode = 0o755 if entry["destination"] == launcher else stat.S_IMODE(path.stat().st_mode)
            backup.append({**entry, "sha256": sha256(path), "mode": mode})
        return directory, backup
    raise ValueError("no retained generation to roll back to")


def generation_path(meta: Path, identifier: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("invalid deployment generation")
    return safe_path(meta, f"{PREVIOUS}/.snapshots/{identifier}")


def recover(root: Path, state: Path, meta: Path, journal: dict[str, Any]) -> None:
    pending = journal["pending"]
    if pending:
        directory = generation_path(meta, pending)
        backup = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        replace_files(root, state, directory, backup)
        journal["pending"] = None
        save_json(meta / JOURNAL, journal)


def load_journal(meta: Path) -> dict[str, Any]:
    path = safe_path(meta, JOURNAL)
    try:
        journal = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"previous": None, "pending": None}
    if not isinstance(journal, dict):
        raise ValueError("invalid authority deployment journal")
    for key in ("previous", "pending"):
        if key not in journal or (
            journal[key] is not None
            and (not isinstance(journal[key], str) or not re.fullmatch(r"[0-9a-f]{32}", journal[key]))
        ):
            raise ValueError("invalid authority deployment journal")
    return journal


def verify(root: Path, state: Path, meta: Path, request: dict[str, Any]) -> dict[str, Any]:
    meta.mkdir(exist_ok=True)
    with deployment_lock(safe_path(meta, LOCK)):
        if load_journal(meta)["pending"]:
            raise RuntimeError("interrupted deployment needs recovery; run deploy or --rollback before --verify")
        inflight, note = inspect_state(state, request)
        files = []
        for entry in request["entries"]:
            target = managed_target(root, state, entry["destination"])
            actual = sha256(target) if target.is_file() else None
            expected = entry["sha256"]
            files.append({"path": str(target), "expected": expected, "actual": actual, "match": expected == actual})
        return {"files": files, "active_tasks": inflight, "state_note": note}


def activate(root: Path, state: Path, meta: Path, request: dict[str, Any]) -> dict[str, Any]:
    operation = request["operation"]
    identifier = request["generation"]
    incoming = safe_path(meta, f"{STAGING}/{identifier}")
    previous = generation_path(meta, identifier)
    journal_path = safe_path(meta, JOURNAL)
    with deployment_lock(safe_path(meta, LOCK)):
        journal = load_journal(meta)
        recover(root, state, meta, journal)
        inflight, note = inspect_state(state, request)
        entries = request["entries"]
        former_generation = journal["previous"]
        launcher = request["launcher"]
        if operation == "rollback":
            if former_generation:
                incoming = generation_path(meta, former_generation)
                entries = json.loads((incoming / "manifest.json").read_text(encoding="utf-8"))
            else:
                incoming, entries = legacy_snapshot(meta, entries, launcher)
        else:
            entries = [dict(entry, mode=0o755 if entry["destination"] == launcher else 0o644) for entry in entries]
        verify_files(incoming, entries)
        snapshot(root, state, previous, entries)
        journal["pending"] = identifier
        save_json(journal_path, journal)
        try:
            replace_files(root, state, incoming, entries)
            runtime_version = request.get("version") if operation == "deploy" else None
            hub, config = request["hub"], request["config"]
            if operation == "rollback" and not (
                hub and config and managed_target(root, state, hub).is_file()
                and managed_target(root, state, config).is_file()
            ):
                hub, config = "", ""
            checked = self_check(root, state, hub, config, runtime_version)
            committed = {"previous": identifier if operation == "deploy" else former_generation, "pending": None}
            save_json(journal_path, committed)
        except Exception:
            # The on-disk pending record remains authoritative if recovery also fails.
            recover(root, state, meta, journal)
            raise
        if operation == "deploy":
            garbage = [incoming]
            if former_generation:
                garbage.append(generation_path(meta, former_generation))
        else:
            garbage = [previous]
        for directory in garbage:
            with contextlib.suppress(OSError):
                shutil.rmtree(directory)
        return {
            "self_check": checked, "active_tasks": inflight, "state_note": note,
            "previous_generation": str(meta / PREVIOUS), "restored": [entry["destination"] for entry in entries],
        }


def execute(request: dict[str, Any]) -> dict[str, Any]:
    root = Path(request["root"]).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("authority project root must be a directory")
    state = (root / Path(request["state"]).expanduser()).resolve()
    meta = safe_path(root, ".agenthub")
    entries = request["entries"]
    for entry in entries:
        managed_target(root, state, entry["destination"])
    operation = request["operation"]
    if operation == "verify":
        return verify(root, state, meta, request)
    if operation == "preview":
        inflight, note = inspect_state(state, request)
        return {"files": [], "active_tasks": inflight, "state_note": note}
    if operation == "prepare":
        identifier = request["generation"]
        generation_path(meta, identifier)
        stage = safe_path(meta, f"{STAGING}/{identifier}")
        stage.mkdir(parents=True)
        return {"stage": stage.as_posix()}
    return activate(root, state, meta, request)


def main(request: dict[str, Any]) -> int:
    try:
        print(json.dumps(execute(request)))
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
