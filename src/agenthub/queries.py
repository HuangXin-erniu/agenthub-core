"""Read-only task, workbench, and audit queries with ACI view projections."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, cast

from . import contracts, db, git_ops
from .config import (
    agent_roles,
    has_executor_role,
    has_review_role,
    self_review_policy,
    session_policy,
    task_limit,
)
from .constants import MAX_SUBMISSIONS, VERSION, VIEW_MODES
from .errors import HubError
from .i18n import tr


def _validate_view(view: str) -> str:
    if view not in VIEW_MODES:
        raise HubError("input.invalid", tr("err.input.view_mode", view=view))
    return view


def latest_submission(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM submissions WHERE task_id=? ORDER BY submission_id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return cast(sqlite3.Row | None, row)


def approved_submission(conn: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row | None:
    submission_id = row["approved_submission_id"]
    if not submission_id:
        return None
    found = conn.execute(
        "SELECT * FROM submissions WHERE submission_id=? AND task_id=? AND outcome='completed'",
        (submission_id, row["task_id"]),
    ).fetchone()
    return cast(sqlite3.Row | None, found)


def submission_result(row: sqlite3.Row) -> dict[str, Any] | None:
    result = db.load_state_json(row["result_json"], f"submissions[{row['submission_id']}].result")
    return result if isinstance(result, dict) else None


def current_submission(conn: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row | None:
    if row["status"] in {"approved", "closed"}:
        return approved_submission(conn, row)
    return latest_submission(conn, str(row["task_id"]))


def current_result(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any] | None:
    submission = current_submission(conn, row)
    return submission_result(submission) if submission else None


def latest_checkpoint(
    conn: sqlite3.Connection, task_id: str, generation: int | None = None
) -> dict[str, Any] | None:
    statement = "SELECT * FROM checkpoints WHERE task_id=?"
    params: list[Any] = [task_id]
    if generation is not None:
        statement += " AND generation=?"
        params.append(generation)
    row = conn.execute(statement + " ORDER BY checkpoint_id DESC LIMIT 1", params).fetchone()
    if not row:
        return None
    return {
        "summary": row["summary"],
        "next_step": row["next_step"],
        "evidence": db.load_state_json(row["evidence_json"], f"checkpoints[{row['checkpoint_id']}].evidence"),
        "device": row["device"],
        "generation": row["generation"],
        "created_at": row["created_at"],
    }


def previous_checkpoint(conn: sqlite3.Connection, task_id: str, generation: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM checkpoints WHERE task_id=? AND generation!=? ORDER BY checkpoint_id DESC LIMIT 1",
        (task_id, generation),
    ).fetchone()
    if not row:
        return None
    return {
        "summary": row["summary"],
        "next_step": row["next_step"],
        "evidence": db.load_state_json(row["evidence_json"], f"checkpoints[{row['checkpoint_id']}].evidence"),
        "device": row["device"],
        "generation": row["generation"],
        "created_at": row["created_at"],
        "note": tr("note.previous_checkpoint"),
    }


def latest_review(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT action,detail_json,occurred_at,agent_id FROM events WHERE entity_id=? "
        "AND (action='task.review.approve' OR action='task.review.rework') "
        "ORDER BY event_id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if not row:
        return None
    detail = db.load_state_json(row["detail_json"], f"events[{task_id}].review.detail")
    if not isinstance(detail, dict):
        detail = {}
    return {
        "action": "approve" if "approve" in row["action"] else "rework",
        "note": detail.get("note", ""),
        "agent": row["agent_id"],
        "self_review": bool(detail.get("self_review", False)),
        "submission_id": detail.get("submission_id"),
        "occurred_at": row["occurred_at"],
    }


def task_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    lease = contracts.lease_state(row)
    contract = contracts.task_contract(row)
    summary: dict[str, Any] = {
        "id": row["task_id"],
        "title": row["title"],
        "priority": row["priority"],
        "status": row["status"],
        "assignee": row["assignee"],
        "decision_key": row["decision_key"],
        "claimed_by": row["claimed_by"],
        "active_device": row["active_device"],
        "claim_session": row["claim_session"],
        "claim_generation": row["claim_generation"],
        "lease_expired": lease["expired"],
        "lease": lease,
        "chain_id": row["chain_id"],
        "depends_on": contract.get("depends_on", []),
        "supersedes": row["supersedes"],
        "superseded_by": row["superseded_by"],
        "branch": row["branch"],
        "base_commit": row["base_commit"],
        "updated_at": row["updated_at"],
    }
    result = current_result(conn, row)
    computed = result.get("gates") if isinstance(result, dict) else None
    if isinstance(computed, list) and computed:
        passed = sum(1 for gate in computed if isinstance(gate, dict) and gate.get("passed") is True)
        summary["gate_status"] = {"total": len(computed), "passed": passed}
    return summary


def _summarize_task_summary(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        key: summary[key]
        for key in (
            "id",
            "title",
            "priority",
            "status",
            "assignee",
            "decision_key",
            "claimed_by",
            "active_device",
            "claim_session",
            "depends_on",
            "dependency",
            "gate_status",
            "updated_at",
        )
        if key in summary
    }


def review_queue_entry(row: sqlite3.Row, agent: str) -> dict[str, Any]:
    """A compact action item; the full task stays available through `show`."""
    return {
        "id": row["task_id"],
        "title": row["title"],
        "priority": row["priority"],
        "status": row["status"],
        "assignee": row["assignee"],
        "claimed_by": row["claimed_by"],
        "claim_session": row["claim_session"],
        "decision_key": row["decision_key"],
        "self_review": bool(row["claimed_by"] and row["claimed_by"] == agent),
        "updated_at": row["updated_at"],
    }


def task_packet(
    conn: sqlite3.Connection, row: sqlite3.Row, config: dict[str, Any], session: str | None = None
) -> dict[str, Any]:
    generation = row["claim_generation"]
    contract = contracts.task_contract(row)
    packet: dict[str, Any] = task_summary(conn, row) | {
        "contract": contract,
        "worktree_path": row["worktree_path"],
        "ownership": {
            "session": row["claim_session"],
            "mine": bool(session and row["claim_session"] == session),
            "session_policy": session_policy(config),
        },
        "checkpoint": latest_checkpoint(conn, row["task_id"], generation),
        "latest_review": latest_review(conn, row["task_id"]),
        "dependents": contracts.dependents_of(conn, row["task_id"]),
        "result": current_result(conn, row),
    }
    dependencies = contracts.dependency_state(conn, row)
    dependencies["stale_base"] = contracts.dependency_freshness(conn, config, row, dependencies)
    packet["dependencies"] = dependencies
    if config.get("execution", {}).get("artifact_root"):
        packet["artifact_root"] = config["execution"]["artifact_root"]
    older = previous_checkpoint(conn, row["task_id"], generation)
    if older:
        packet["previous_checkpoint"] = older
    if Path(row["worktree_path"]).exists():
        try:
            packet["worktree"] = {
                "head": git_ops.git(config, "rev-parse", "HEAD", cwd=row["worktree_path"]),
                "dirty_entries": len(
                    git_ops.git(config, "status", "--porcelain", cwd=row["worktree_path"]).splitlines()
                ),
            }
        except (HubError, OSError) as exc:
            packet["worktree"] = {"error": str(exc)}
    return packet


def _summarize_packet(packet: dict[str, Any]) -> dict[str, Any]:
    raw_contract = packet.get("contract")
    contract: dict[str, Any] = raw_contract if isinstance(raw_contract, dict) else {}
    compact_contract = {
        key: contract[key]
        for key in (
            "id",
            "title",
            "objective",
            "acceptance",
            "allowed_paths",
            "forbidden_paths",
            "gates",
            "artifacts",
        )
        if key in contract
    }
    checkpoint = packet.get("checkpoint")
    compact_checkpoint = (
        {"summary": checkpoint["summary"], "next_step": checkpoint["next_step"]}
        if isinstance(checkpoint, dict)
        else None
    )
    projected: dict[str, Any] = {
        "id": packet["id"],
        "title": packet["title"],
        "priority": packet["priority"],
        "status": packet["status"],
        "assignee": packet["assignee"],
        "claimed_by": packet.get("claimed_by"),
        "active_device": packet.get("active_device"),
        "claim_session": packet.get("claim_session"),
        "worktree_path": packet.get("worktree_path"),
        "ownership": packet.get("ownership"),
        "checkpoint": compact_checkpoint,
        "contract": compact_contract,
        "dependencies": {
            "satisfied": packet.get("dependencies", {}).get("satisfied", True),
            "unmet": packet.get("dependencies", {}).get("unmet", []),
        },
    }
    if "gate_status" in packet:
        projected["gate_status"] = packet["gate_status"]
    if "device_access" in packet:
        projected["device_access"] = packet["device_access"]
    if "latest_review" in packet and packet["latest_review"] is not None:
        projected["latest_review"] = packet["latest_review"]
    return projected


def submission_history(
    conn: sqlite3.Connection, task_id: str, limit: int = 3, *, summary_only: bool = False
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    rows = conn.execute(
        "SELECT submission_id,agent_id,device,outcome,result_json,created_at FROM submissions "
        "WHERE task_id=? ORDER BY submission_id DESC LIMIT ?",
        (task_id, limit),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        parsed = db.load_state_json(row["result_json"], f"submissions[{row['submission_id']}].result")
        if summary_only and isinstance(parsed, dict):
            projected_result: Any = {
                key: parsed[key]
                for key in ("outcome", "summary", "commit", "blocker", "decision_needed", "diff_stats")
                if key in parsed
            }
        else:
            projected_result = parsed
        items.append({
            "submission_id": row["submission_id"],
            "agent": row["agent_id"],
            "device": row["device"],
            "outcome": row["outcome"],
            "result": projected_result,
            "created_at": row["created_at"],
        })
    return items


def _status_counts(conn: sqlite3.Connection, info: dict[str, Any], agent: str) -> dict[str, int]:
    clauses = ["status IN ('ready','in_progress','blocked','review','approved')"]
    params: list[Any] = []
    if has_executor_role(info) and not has_review_role(info):
        clauses.append("assignee=?")
        params.append(agent)
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks WHERE " + " AND ".join(clauses) + " GROUP BY status",
        params,
    ).fetchall()
    counts = {status: 0 for status in ("ready", "in_progress", "blocked", "review", "approved")}
    for row in rows:
        counts[row["status"]] = row["n"]
    return counts


def do_status(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    all_tasks: bool,
    mine: bool = False,
    assignee: str | None = None,
    decision: str | None = None,
    view: str = "full",
) -> dict[str, Any]:
    _validate_view(view)
    info = contracts.identity(config, agent, device, "status")
    if assignee is not None and assignee not in config["agents"]:
        raise HubError("identity.unknown", tr("err.identity.unknown_agent", agent=assignee))
    if not has_review_role(info):
        if assignee is not None and assignee != agent:
            raise HubError("identity.permission", tr("err.identity.status_scope"))
        target: str | None = agent
    else:
        target = agent if mine else assignee
    if decision is not None and not conn.execute(
        "SELECT 1 FROM decisions WHERE decision_key=?", (decision,)
    ).fetchone():
        raise HubError("contract.invalid", tr("err.contract.unknown_decision", decision=decision))
    clauses: list[str] = []
    params: list[Any] = []
    if not all_tasks:
        clauses.append("status NOT IN ('closed','cancelled')")
    if target:
        clauses.append("assignee=?")
        params.append(target)
    if decision is not None:
        clauses.append("decision_key=?")
        params.append(decision)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM tasks {where} ORDER BY priority ASC, created_at ASC, task_id ASC", params
    ).fetchall()
    tasks: list[dict[str, Any]] = []
    for row in rows:
        summary = task_summary(conn, row)
        state = contracts.dependency_state(conn, row)
        summary["dependency"] = {"satisfied": state["satisfied"], "unmet": state["unmet"]}
        tasks.append(_summarize_task_summary(summary) if view == "summary" else summary)
    return {
        "project": config["project_id"],
        "version": VERSION,
        "repository": git_ops.repository_snapshot(config),
        "filter": {"assignee": target, "decision": decision},
        "tasks": tasks,
    }


def executor_task_row(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    session: str | None,
    available: bool = False,
) -> tuple[sqlite3.Row | None, list[dict[str, Any]]]:
    """Pick one task for a window without ever handing it another window's claim."""

    def dependency_exclusion(candidate: sqlite3.Row, state: dict[str, Any]) -> dict[str, Any]:
        return {
            "task_id": candidate["task_id"],
            "session": candidate["claim_session"],
            "status": candidate["status"],
            "reason": "dependencies_unmet",
            "dependencies": state["unmet"],
        }

    if available:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE assignee=? AND status='ready' AND claimed_by IS NULL "
            "ORDER BY priority,created_at,task_id",
            (agent,),
        ).fetchall()
        excluded: list[dict[str, Any]] = []
        for row in rows:
            state = contracts.dependency_state(conn, row)
            if not state["satisfied"]:
                excluded.append(dependency_exclusion(row, state))
                continue
            return row, excluded[:10]
        return None, excluded[:10]
    if session:
        row = conn.execute(
            "SELECT * FROM tasks WHERE assignee=? AND claim_session=? "
            "AND status IN ('in_progress','blocked','review') "
            "ORDER BY CASE status WHEN 'in_progress' THEN 0 WHEN 'blocked' THEN 1 ELSE 2 END,"
            "priority,created_at,task_id LIMIT 1",
            (agent, session),
        ).fetchone()
        if row:
            return row, []
        rows = conn.execute(
            "SELECT * FROM tasks WHERE assignee=? AND status='ready' AND claimed_by IS NULL "
            "ORDER BY priority,created_at,task_id",
            (agent,),
        ).fetchall()
        excluded = []
        for row in rows:
            state = contracts.dependency_state(conn, row)
            if not state["satisfied"]:
                excluded.append(dependency_exclusion(row, state))
                continue
            return row, excluded[:10]
        return None, excluded[:10]
    rows = conn.execute(
        "SELECT * FROM tasks WHERE assignee=? AND status IN ('in_progress','blocked','review','ready') "
        "ORDER BY CASE status WHEN 'in_progress' THEN 0 WHEN 'blocked' THEN 1 WHEN 'review' THEN 2 ELSE 3 END,"
        "priority,created_at,task_id",
        (agent,),
    ).fetchall()
    excluded = []
    required = session_policy(config) == "required"
    for row in rows:
        if row["claim_session"]:
            excluded.append({
                "task_id": row["task_id"],
                "session": row["claim_session"],
                "status": row["status"],
                "reason": "session_owned",
            })
            continue
        if required and row["status"] != "ready":
            excluded.append({
                "task_id": row["task_id"],
                "session": None,
                "status": row["status"],
                "reason": "session_required",
            })
            continue
        if row["status"] == "ready":
            state = contracts.dependency_state(conn, row)
            if not state["satisfied"]:
                excluded.append(dependency_exclusion(row, state))
                continue
        return row, excluded[:10]
    return None, excluded[:10]


def do_context(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    session: str | None,
    view: str = "full",
) -> dict[str, Any]:
    _validate_view(view)
    info = contracts.identity(config, agent, device, "context")
    roles = agent_roles(info)
    executor = "executor" in roles
    reviewer = has_review_role(info)
    role_mode = "hybrid" if executor and reviewer else ("executor" if executor else "decider")
    limit = task_limit(config, agent) if executor else None
    active = len(contracts.active_task_ids(conn, agent)) if executor else None
    excluded: list[dict[str, Any]] = []
    focus: dict[str, Any] | None = None
    if executor:
        row, excluded = executor_task_row(conn, config, agent, session)
        if row:
            focus = task_packet(conn, row, config, session)
            if view == "summary":
                focus = _summarize_packet(focus)
    decision_rows = conn.execute(
        "SELECT decision_key,summary,rationale,decided_by,updated_at FROM decisions "
        "ORDER BY updated_at DESC LIMIT 5"
    ).fetchall()
    if view == "summary":
        decisions = [{"decision_key": row["decision_key"], "summary": row["summary"]} for row in decision_rows]
    else:
        decisions = [dict(row) for row in decision_rows]

    if role_mode == "hybrid":
        rule = tr("rule.hybrid", limit=limit, self_review=self_review_policy(config, agent))
    elif executor:
        if limit == 1:
            rule = tr("rule.executor_single")
        else:
            rule = tr("rule.executor_multi", limit=limit)
    else:
        rule = tr("rule.decider")

    payload: dict[str, Any] = {
        "project": config["project_id"],
        "agent": agent,
        "roles": info["roles"],
        "device": device,
        "role_mode": role_mode,
        "session": session,
        "session_policy": session_policy(config),
        "repository": git_ops.repository_snapshot(config),
        "operating_rule": rule,
        "focus": focus,
        "counts": _status_counts(conn, info, agent),
        "decisions": decisions,
        "excluded": excluded,
        "detail_rule": tr("rule.detail"),
        "warnings": [],
    }
    if reviewer:
        queue_rows = conn.execute(
            "SELECT * FROM tasks WHERE status IN ('blocked','review') "
            "ORDER BY priority,created_at,task_id LIMIT 25"
        ).fetchall()
        payload["review_queue"] = [review_queue_entry(queue_row, agent) for queue_row in queue_rows]
    if role_mode == "hybrid":
        payload["self_review"] = {"policy": self_review_policy(config, agent), "capable": True}
    if executor:
        payload["concurrency"] = {"active": active, "limit": limit}
        if session_policy(config) == "required" and not session:
            payload["session_required"] = True
    return payload


def do_next(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    session: str | None,
    available: bool = False,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "next")
    row, excluded = executor_task_row(conn, config, agent, session, available)
    packet = task_packet(conn, row, config, session) if row else None
    if packet and row is not None:
        packet["device_access"] = (
            "active"
            if not row["active_device"] or row["active_device"] == device
            else f"handoff_required_from:{row['active_device']}"
        )
    payload: dict[str, Any] = {
        "task": packet,
        "concurrency": {"active": len(contracts.active_task_ids(conn, agent)), "limit": task_limit(config, agent)},
        "session": session,
        "session_policy": session_policy(config),
        "excluded": excluded,
        "warnings": [],
    }
    if session_policy(config) == "required" and not session:
        payload["session_required"] = True
    return payload


def do_show(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    session: str | None = None,
    submissions: int = 3,
    view: str = "full",
) -> dict[str, Any]:
    _validate_view(view)
    info = contracts.identity(config, agent, device, "show")
    row = db.load_task(conn, task_id)
    if has_executor_role(info) and not has_review_role(info) and row["assignee"] != agent:
        raise HubError("identity.permission", tr("err.identity.show_scope"))
    if submissions < 0 or submissions > MAX_SUBMISSIONS:
        raise HubError("input.invalid", tr("err.input.submissions_range", max_submissions=MAX_SUBMISSIONS))
    packet = task_packet(conn, row, config, session)
    return {
        "task": _summarize_packet(packet) if view == "summary" else packet,
        "submissions": submission_history(conn, task_id, submissions, summary_only=(view == "summary")),
    }


def do_audit(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    limit: int,
    entity: str | None = None,
    action: str | None = None,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "audit")
    if limit < 1 or limit > 1000:
        raise HubError("input.invalid", tr("err.input.audit_limit"))
    clauses: list[str] = []
    params: list[Any] = []
    if entity:
        clauses.append("entity_id=?")
        params.append(entity)
    if action:
        clauses.append("action=?")
        params.append(action)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM events {where} ORDER BY event_id DESC LIMIT ?", (*params, limit)
    ).fetchall()
    return {
        "events": [
            dict(row) | {"detail": db.load_state_json(row["detail_json"], f"events[{row['event_id']}].detail")}
            for row in rows
        ],
        "limit": limit,
        "warnings": [],
    }
