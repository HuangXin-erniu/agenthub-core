"""Authority-side path reservations for tasks and ordered chains."""
from __future__ import annotations

import sqlite3
from pathlib import PurePosixPath
from typing import Any

from . import contracts, db, git_ops
from .errors import HubError
from .i18n import tr


def normalize_scope(paths: list[str]) -> list[str]:
    validated = contracts.required_list({"paths": paths}, "paths")
    scope = []
    for item in validated:
        path = item.strip().replace("\\", "/")
        parts = PurePosixPath(path).parts
        if not parts or path.startswith("/") or ":" in parts[0] or ".." in parts or ".git" in parts or "\x00" in path:
            raise HubError("contract.invalid", tr("err.work.path", path=item))
        scope.append(PurePosixPath(path).as_posix())
    return list(dict.fromkeys(scope))


def paths_for_task(
    conn: sqlite3.Connection, row: sqlite3.Row, contract: dict[str, Any] | None = None,
    *, at: str | None = None,
) -> list[str] | None:
    dispatch = db.dispatch_row(conn, row["task_id"])
    if dispatch is not None:
        # A scope saved while waiting on a conflict belongs to its planning lease.
        if dispatch["scope_json"] is not None and (
            dispatch["planning_until"] is None or planning_owner(dispatch, at=at) is not None
        ):
            return contracts.required_list(
                {"paths": db.load_state_json(dispatch["scope_json"], f"scope {row['task_id']}")}, "paths"
            )
        if dispatch["target_branch"] is not None and db.chain_step(conn, row["task_id"]) is None:
            return None
    contract = contract if contract is not None else contracts.task_contract(row)
    return contracts.required_list(contract, "allowed_paths")


def planning_owner(dispatch: sqlite3.Row | None, *, at: str | None = None) -> tuple[str, str] | None:
    if dispatch is not None and (dispatch["planning_until"] or "") > (at or db.now()):
        return dispatch["planning_session"], dispatch["planning_device"]
    return None


def _chain_paths(conn: sqlite3.Connection, chain_id: str) -> list[str]:
    paths: list[str] = []
    for row in conn.execute(
        "SELECT t.* FROM tasks t JOIN task_chain_steps s USING(task_id) WHERE s.chain_id=?",
        (chain_id,),
    ):
        paths.extend(paths_for_task(conn, row) or [])
    return list(dict.fromkeys(paths))


def _held_chain_paths(conn: sqlite3.Connection, chain_id: str) -> list[str]:
    snapshot = conn.execute(
        "SELECT d.reserved_scope_json FROM task_chain_steps s JOIN task_dispatch d USING(task_id) "
        "WHERE s.chain_id=? AND s.position=1", (chain_id,),
    ).fetchone()
    if snapshot and snapshot["reserved_scope_json"] is not None:
        value = db.load_state_json(snapshot["reserved_scope_json"], f"chain reservation {chain_id}")
        if isinstance(value, list) and all(isinstance(path, str) for path in value):
            return value
        raise HubError("state.corrupt", tr("err.state.corrupt", label=chain_id, exc="invalid path reservation"))
    return _chain_paths(conn, chain_id)


def reserve_chain_paths(conn: sqlite3.Connection, step: sqlite3.Row) -> None:
    chain_id = step["chain_id"]
    first = conn.execute(
        "SELECT task_id FROM task_chain_steps WHERE chain_id=? AND position=1", (chain_id,)
    ).fetchone()
    conn.execute(
        "INSERT INTO task_dispatch(task_id,reserved_scope_json) VALUES(?,?) "
        "ON CONFLICT(task_id) DO UPDATE SET reserved_scope_json=excluded.reserved_scope_json",
        (first["task_id"], db.json_dump(_chain_paths(conn, chain_id))),
    )


def path_conflicts(
    conn: sqlite3.Connection, row: sqlite3.Row, *, scope: list[str] | None = None, legacy: bool = False,
) -> list[dict[str, str]]:
    step = db.chain_step(conn, row["task_id"])
    own_chain = step["chain_id"] if step is not None else None
    requested = _chain_paths(conn, own_chain) if own_chain else (scope if scope is not None else paths_for_task(conn, row))
    if requested is None:
        return []
    explicit_overlap = legacy and bool(contracts.task_contract(row).get("allow_path_overlap"))
    conflicts = []
    inspected_chains: set[str] = set()
    for other in conn.execute(
        "SELECT t.*, s.chain_id AS managed_chain_id, COALESCE(d.work_id,d.target_branch) AS managed_work_id "
        "FROM tasks t LEFT JOIN task_chain_steps s USING(task_id) LEFT JOIN task_dispatch d USING(task_id) "
        "WHERE t.status NOT IN ('closed','cancelled') AND t.task_id<>? "
        "AND (t.status<>'ready' OR t.claim_generation>0) ORDER BY t.priority,t.created_at,t.task_id",
        (row["task_id"],),
    ):
        group = other["managed_chain_id"]
        if group is not None:
            if group == own_chain or group in inspected_chains:
                continue
            inspected_chains.add(group)
        elif explicit_overlap and other["managed_work_id"] is None:
            continue
        held = _held_chain_paths(conn, group) if group else paths_for_task(conn, other)
        conflict = next(
            ((left, right) for left in requested for right in (held or ["**"])
             if git_ops.path_patterns_overlap(left, right)),
            None,
        )
        if conflict:
            conflicts.append({"task_id": other["task_id"], "path": conflict[0], "held_path": conflict[1]})
    return conflicts


def target_branch(config: dict[str, Any], requested: str | None = None) -> str:
    name = requested or config["execution"].get("target_branch")
    if name is None:
        name = git_ops.git(config, "symbolic-ref", "--short", "HEAD", check=False)
        if not name:
            raise HubError("config.invalid", tr("err.config.target_branch"))
    return git_ops.validate_branch_name(str(name), "target_branch")


def branch_head(config: dict[str, Any], branch: str) -> str:
    return git_ops.git(config, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")


def refresh_start_base(conn: sqlite3.Connection, config: dict[str, Any], row: sqlite3.Row) -> sqlite3.Row:
    dispatch = db.dispatch_row(conn, row["task_id"])
    if dispatch is None or dispatch["target_branch"] is None or row["claim_generation"]:
        return row
    step = db.chain_step(conn, row["task_id"])
    if step is not None and step["position"] != 1:
        return row
    head = branch_head(config, dispatch["target_branch"])
    conn.execute("UPDATE tasks SET base_commit=? WHERE task_id=?", (head, row["task_id"]))
    if step is not None:
        conn.execute("UPDATE task_chains SET base_commit=? WHERE chain_id=?", (head, step["chain_id"]))
    return db.load_task(conn, row["task_id"])
