"""Window-bound execution, planning, and concise Agent task packets."""
from __future__ import annotations

import datetime as dt
import sqlite3
import time
from collections.abc import Iterable
from typing import Any, cast
from uuid import uuid4

from . import chains, contracts, db, git_ops, lifecycle, queries, scheduling
from .config import task_limit
from .errors import HubError
from .i18n import tr

_PLANNING_MINUTES = 30


def _new_id() -> str:
    return uuid4().hex


def _clear_planning_draft(conn: sqlite3.Connection, task_id: str) -> None:
    """Drop a planning window's proposed scope when its planning lease ends."""
    conn.execute(
        "UPDATE task_dispatch SET scope_json=NULL,work_id=NULL,planning_session=NULL,"
        "planning_device=NULL,planning_until=NULL WHERE task_id=?",
        (task_id,),
    )


def _bind(
    conn: sqlite3.Connection, task_id: str, work_id: str, session: str | None, device: str | None,
) -> None:
    deadline = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=_PLANNING_MINUTES)).isoformat() if session else None
    conn.execute(
        "INSERT INTO task_dispatch(task_id,work_id,planning_session,planning_device,planning_until) VALUES(?,?,?,?,?) "
        "ON CONFLICT(task_id) DO UPDATE SET work_id=excluded.work_id,planning_session=excluded.planning_session,"
        "planning_device=excluded.planning_device,planning_until=excluded.planning_until",
        (task_id, work_id, session, device, deadline),
    )


def _owned_work(
    conn: sqlite3.Connection, work_id: str, agent: str, device: str, session: str | None, *, planning: bool = False,
    at: str | None = None,
) -> tuple[sqlite3.Row, str]:
    dispatch = conn.execute("SELECT * FROM task_dispatch WHERE work_id=?", (work_id,)).fetchone()
    if dispatch is not None:
        row = db.load_task(conn, dispatch["task_id"])
        if row["status"] == "in_progress" and row["claimed_by"] == agent:
            owner, owner_device = row["claim_session"], row["active_device"]
        elif (
            planning and row["status"] == "ready" and row["assignee"] == agent
        ):
            owner, owner_device = scheduling.planning_owner(dispatch, at=at) or (None, None)
        else:
            owner, owner_device = None, None
        if owner and owner_device == device and session in (None, owner):
            return row, str(owner)
    raise HubError("work.inactive", tr("err.work.inactive"), hint=tr("hint.work.start"))


def _scope_packet(conn: sqlite3.Connection, row: sqlite3.Row, *, prior: bool) -> dict[str, Any]:
    contract = contracts.task_contract(row)
    packet: dict[str, Any] = {
        "id": row["task_id"], "title": row["title"], "goal": contract["objective"],
        "acceptance": contract["acceptance"], "paths": scheduling.paths_for_task(conn, row, contract),
    }
    if contract.get("forbidden_paths"):
        packet["forbidden_paths"] = contract["forbidden_paths"]
    if contract.get("instructions") != [contract["objective"]]:
        packet["instructions"] = contract["instructions"]
    for key in ("gates", "artifacts"):
        if contract.get(key):
            packet[key] = contract[key]
    if prior:
        chain = chains.step_context(conn, row["task_id"])
        if chain is not None:
            packet["chain"] = chain
    return packet


def _working(conn: sqlite3.Connection, row: sqlite3.Row, work_id: str, *, resumed: bool = False) -> dict[str, Any]:
    task = _scope_packet(conn, row, prior=True)
    task.update(worktree_path=row["worktree_path"], branch=row["branch"], base_commit=row["base_commit"])
    checkpoint = queries.latest_checkpoint(conn, row["task_id"], row["claim_generation"]) if resumed else None
    checkpoint = checkpoint or queries.previous_checkpoint(conn, row["task_id"], row["claim_generation"])
    if checkpoint:
        task["checkpoint"] = checkpoint
    return {"status": "working", "work": work_id, "session": row["claim_session"], "task": task,
            "next_action": ["--agent", row["claimed_by"], "submit", "--work", work_id]}


def _planning(
    conn: sqlite3.Connection, config: dict[str, Any], row: sqlite3.Row, work_id: str, session: str,
) -> dict[str, Any]:
    dispatch = db.dispatch_row(conn, row["task_id"])
    assert dispatch is not None
    task = _scope_packet(conn, row, prior=False)
    task.update(repository=config["execution"]["repository"],
                base_commit=scheduling.branch_head(config, dispatch["target_branch"]),
                target_branch=dispatch["target_branch"])
    return {"status": "planning", "work": work_id, "session": session, "task": task,
            "next_action": ["--agent", row["assignee"], "start", "--work", work_id, "--path", "<repository-relative path>"]}


def _session_task(
    conn: sqlite3.Connection, agent: str, device: str, session: str, task_id: str | None, at: str,
) -> sqlite3.Row | None:
    active = conn.execute(
        "SELECT * FROM tasks WHERE claimed_by=? AND claim_session=? AND status='in_progress' "
        "ORDER BY CASE WHEN task_id=? THEN 0 ELSE 1 END,created_at,task_id", (agent, session, task_id),
    ).fetchone()
    if active:
        if active["active_device"] != device or (task_id is not None and active["task_id"] != task_id):
            raise HubError("task.session", tr("err.work.window_busy"))
        return cast(sqlite3.Row, active)
    draft = conn.execute(
        "SELECT t.*,d.planning_device FROM task_dispatch d JOIN tasks t USING(task_id) "
        "WHERE t.assignee=? AND d.planning_session=? AND t.status='ready' AND d.planning_until>? "
        "ORDER BY t.task_id LIMIT 1",
        (agent, session, at),
    ).fetchone()
    if draft and (draft["planning_device"] != device or (task_id is not None and draft["task_id"] != task_id)):
        raise HubError("task.session", tr("err.work.window_busy"))
    return cast(sqlite3.Row | None, draft)


def _set_scope(conn: sqlite3.Connection, task_id: str, paths: list[str], agent: str, device: str) -> None:
    conn.execute("UPDATE task_dispatch SET scope_json=? WHERE task_id=?", (db.json_dump(paths), task_id))
    db.record(conn, agent, device, "task.scope", task_id, {"paths": paths})


def _change_working_scope(
    conn: sqlite3.Connection, config: dict[str, Any], row: sqlite3.Row, paths: list[str], agent: str, device: str,
) -> None:
    dispatch = db.dispatch_row(conn, row["task_id"])
    if dispatch is None or dispatch["scope_json"] is None or db.chain_step(conn, row["task_id"]) is not None:
        raise HubError("task.state", tr("err.work.fixed_scope"))
    path = str(git_ops.verify_task_worktree(config, row))
    if git_ops.git(config, "status", "--porcelain", cwd=path):
        raise HubError("git.error", tr("err.git.submit_dirty"))
    head = git_ops.git(config, "rev-parse", "HEAD", cwd=path)
    outside = [item for item in git_ops.changed_paths(config, row["base_commit"], head, path)
               if not any(git_ops.path_matches(item, pattern) for pattern in paths)]
    if outside:
        raise HubError("path.boundary", tr("err.path.boundary", outside=outside, denied=[]))
    conflicts = scheduling.path_conflicts(conn, row, scope=paths)
    if conflicts:
        raise HubError("path.overlap", tr("err.work.overlap"), {"conflicts": conflicts})
    _set_scope(conn, row["task_id"], paths, agent, device)


def _start_once(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    task_id: str | None, session: str | None, work_id: str | None, scope: list[str] | None,
) -> dict[str, Any]:
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        at = db.now()
        current = None
        if work_id:
            current, session = _owned_work(conn, work_id, agent, device, session, planning=True, at=at)
            if task_id and current["task_id"] != task_id:
                raise HubError("task.session", tr("err.work.window_busy"))
        session = session or _new_id()
        if current is None:
            current = _session_task(conn, agent, device, session, task_id, at)
        if current is not None and current["status"] == "in_progress":
            if scope is not None:
                _change_working_scope(conn, config, current, scope, agent, device)
            dispatch = db.dispatch_row(conn, current["task_id"])
            handle = dispatch["work_id"] if dispatch is not None else None
            if not handle:
                handle = _new_id()
                _bind(conn, current["task_id"], handle, None, None)
            return _working(conn, current, handle, resumed=True)

        # A proposal belongs to the verified draft even if there is no free slot.
        # Later polls resume by handle without repeating --path.
        if scope is not None:
            assert current is not None and work_id is not None
            _set_scope(conn, current["task_id"], scope, agent, device)

        active = len(contracts.active_task_ids(conn, agent))
        limit = task_limit(config, agent)
        result: dict[str, Any] = {
            "status": "idle", "session": session, "work": work_id, "task": None,
            "blocked": [], "concurrency": {"active": active, "limit": limit},
        }
        if limit is not None and active >= limit:
            return result | {"status": "waiting", "blocked_reason": "task.capacity"}

        selected = current
        if selected is None and task_id is not None:
            selected = db.load_task(conn, task_id)
        candidates: Iterable[tuple[sqlite3.Row, dict[str, Any]]]
        if selected is not None:
            if selected["assignee"] != agent:
                raise HubError("identity.permission", tr(
                    "err.identity.claim_assignee", task_id=selected["task_id"], assignee=selected["assignee"], agent=agent,
                ))
            if selected["status"] != "ready":
                raise HubError("task.state", tr("err.task.not_claimable", task_id=selected["task_id"], status=selected["status"]))
            candidates = [(selected, contracts.dependency_state(conn, selected))]
        else:
            candidates = contracts.ready_task_candidates(conn, agent)

        for row, dependency in candidates:
            task = row["task_id"]
            dispatch = db.dispatch_row(conn, task)
            owner = scheduling.planning_owner(dispatch, at=at)
            if dispatch is not None and dispatch["planning_until"] is not None and owner is None:
                _clear_planning_draft(conn, task)
                dispatch = None
            owns_plan = owner == (session, device)
            if owner is not None and not owns_plan:
                result["blocked"].append({"task_id": task, "reason": "planning.owned"})
                continue
            issue = contracts.claim_dependency_issue(conn, config, row, dependency)
            if issue is not None:
                code, items = issue
                result["blocked"].append({"task_id": task, "reason": code, "dependencies": items})
                continue
            handle = dispatch["work_id"] if owns_plan and dispatch is not None else _new_id()
            requested = scheduling.paths_for_task(conn, row, at=at)
            if requested is None:
                _bind(conn, task, handle, session, device)
                return _planning(conn, config, row, handle, session)
            conflicts = scheduling.path_conflicts(conn, row, scope=requested)
            if conflicts:
                if owns_plan:
                    _bind(conn, task, handle, session, device)
                    result["work"] = handle
                result["blocked"].append({"task_id": task, "reason": "path.overlap", "conflicts": conflicts})
                continue
            lifecycle.claim_task(
                conn, config, agent, device, row, session, None,
                dependencies_checked=True, scope_checked=True, view="summary",
            )
            _bind(conn, task, handle, None, None)
            return _working(conn, db.load_task(conn, task), handle)

        if result["blocked"]:
            result["status"] = "waiting"
        return result


def start(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    task_id: str | None, session: str | None, work_id: str | None, paths: list[str] | None, wait: int | None,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "claim")
    if paths is not None and not work_id:
        raise HubError("input.invalid", tr("err.work.scope_handle"))
    scope = scheduling.normalize_scope(paths) if paths is not None else None
    deadline = time.monotonic() + (wait or 0)
    while True:
        result = _start_once(conn, config, agent, device, task_id, session, work_id, scope)
        remaining = deadline - time.monotonic()
        if result["status"] in {"working", "planning"} or remaining <= 0:
            return result
        session, work_id, scope = result["session"], result["work"], None
        time.sleep(min(1, remaining))


def submit(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    work_id: str, session: str | None, result: str | dict[str, Any],
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "submit")
    row, owner = _owned_work(conn, work_id, agent, device, session)
    data = lifecycle.do_submit(conn, config, agent, device, row["task_id"], result, owner)
    continuation = data.get("chain")
    if continuation and continuation["next_assignee"] == agent:
        data["next_action"] = ["--agent", agent, "--session", owner, "start", continuation["next_task_id"]]
    return data


def handoff(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    work_id: str, session: str | None, to_device: str, summary: str, next_step: str,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "handoff")
    row, owner = _owned_work(conn, work_id, agent, device, session)
    new_work = _new_id()
    data = lifecycle.do_handoff(
        conn, config, agent, device, row["task_id"], to_device, summary, owner, _new_id(),
        progress={"summary": summary, "next_step": next_step}, replacement_work=new_work,
    )
    return data | {"work": new_work, "next_action": ["--agent", agent, "start", "--work", new_work]}


def release(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    work_id: str, session: str | None, reason: str,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "release")
    if not reason.strip():
        raise HubError("input.invalid", tr("err.input.empty_release_reason"))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row, owner = _owned_work(conn, work_id, agent, device, session, planning=True)
        if row["status"] == "ready":
            _clear_planning_draft(conn, row["task_id"])
            db.record(conn, agent, device, "task.plan.release", row["task_id"], {"reason": reason})
            return {"task_id": row["task_id"], "status": "ready", "warnings": []}
    return lifecycle.do_release(conn, config, agent, device, row["task_id"], reason, owner)
