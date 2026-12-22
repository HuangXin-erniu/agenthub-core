"""Task lifecycle transitions and decision management."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, cast

from . import chains, contracts, db, git_ops, queries, scheduling
from .config import self_review_policy, session_policy, task_limit
from .constants import TERMINAL_STATUSES
from .errors import HubError
from .i18n import tr


def _session_occupied(conn: sqlite3.Connection, agent: str, session: str, *, exclude_task_id: str) -> bool:
    """Whether a session already owns active work or a live planning draft."""
    found = conn.execute(
        "SELECT 1 FROM tasks t WHERE t.claimed_by=? AND t.claim_session=? "
        "AND t.status='in_progress' AND t.task_id<>? "
        "UNION ALL "
        "SELECT 1 FROM tasks t JOIN task_dispatch d USING(task_id) "
        "WHERE t.assignee=? AND t.status='ready' AND d.planning_session=? AND d.planning_until>? "
        "AND t.task_id<>? LIMIT 1",
        (agent, session, exclude_task_id, agent, session, db.now(), exclude_task_id),
    ).fetchone()
    return found is not None


def do_post(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    raw: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "post")
    spec = contracts.validate_task_contract(config, raw)
    if dry_run:
        acknowledgements = contracts.check_task_constraints(conn, config, spec, queued=True)
        result: dict[str, Any] = {"id": spec["id"], "dry_run": True}
    else:
        conn.execute("BEGIN IMMEDIATE")
        try:
            acknowledgements = contracts.insert_task(conn, config, agent, spec, db.now(), queued=True)
            detail: dict[str, Any] = {
                key: spec[key] for key in ("title", "priority", "assignee", "decision_key", "base_commit")
            }
            if acknowledgements:
                detail["path_overlap_ack"] = acknowledgements
            db.record(conn, agent, device, "task.post", spec["id"], detail)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        result = {"id": spec["id"], "status": "ready"}
    warnings = []
    if acknowledgements:
        warnings.append({
            "code": "path.overlap.ack",
            "message": tr("warn.path_overlap_ack"),
            "acknowledgements": acknowledgements,
        })
    return result | {"warnings": warnings}


def claim_task(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    row: sqlite3.Row,
    session: str | None,
    lease_minutes: int | None,
    *,
    dependencies_checked: bool = False,
    scope_checked: bool = False,
    view: str = "full",
) -> dict[str, Any]:
    task_id = str(row["task_id"])
    if row["assignee"] != agent:
        raise HubError(
            "identity.permission",
            tr("err.identity.claim_assignee", task_id=task_id, assignee=row["assignee"], agent=agent),
        )
    if row["status"] != "ready" or row["claimed_by"]:
        raise HubError("task.state", tr("err.task.not_claimable", task_id=task_id, status=row["status"]))
    if session_policy(config) == "required" and not session:
        raise HubError("task.session", tr("err.task.session_claim_required"))
    if session and _session_occupied(conn, agent, session, exclude_task_id=task_id):
        raise HubError("task.session", tr("err.work.window_busy"))
    if not dependencies_checked:
        dependencies = contracts.dependency_state(conn, row)
        issue = contracts.claim_dependency_issue(conn, config, row, dependencies)
        if issue is not None:
            code, items = issue
            if code == "dependency.unmet":
                detail = ", ".join(f"{item['task_id']}({item['status']})" for item in items)
                raise HubError("dependency.unmet", tr("err.dep.unmet", task_id=task_id, detail=detail))
            raise HubError(
                "dependency.stale_base", tr("err.dep.stale_base", task_id=task_id), {"dependencies": items},
                hint=tr("hint.dep.stale_base"),
            )
    seconds = contracts.lease_seconds_argument(lease_minutes)
    contracts.ensure_capacity(conn, config, agent)
    if not scope_checked:
        at = db.now()
        owner = scheduling.planning_owner(db.dispatch_row(conn, task_id), at=at)
        if owner is not None and owner != (session, device):
            raise HubError("task.session", tr("err.work.window_busy"))
        scope = scheduling.paths_for_task(conn, row, at=at)
        if scope is None:
            raise HubError("task.state", tr("err.work.needs_scope"))
        conflicts = scheduling.path_conflicts(conn, row, scope=scope, legacy=True)
        if conflicts:
            raise HubError("path.overlap", tr("err.work.overlap"), {"conflicts": conflicts})
    step = db.chain_step(conn, task_id)
    if step is not None:
        scheduling.reserve_chain_paths(conn, step)
    row = scheduling.refresh_start_base(conn, config, row)
    dispatch = db.dispatch_row(conn, task_id)
    git_ops.ensure_worktree(config, row, check_base=step is not None or dispatch is not None)
    conn.execute(
        "UPDATE task_dispatch SET work_id=NULL,planning_session=NULL,planning_device=NULL,planning_until=NULL "
        "WHERE task_id=?", (task_id,),
    )
    stamp = db.now()
    conn.execute(
        "UPDATE tasks SET status='in_progress',claimed_by=?,active_device=?,claim_session=?,"
        "last_heartbeat_at=?,lease_seconds=?,claim_generation=claim_generation+1,updated_at=? WHERE task_id=?",
        (agent, device, session, stamp, seconds, stamp, task_id),
    )
    updated = db.load_task(conn, task_id)
    db.record(
        conn,
        agent,
        device,
        "task.claim",
        task_id,
        {
            "worktree": row["worktree_path"],
            "branch": row["branch"],
            "session": session,
            "lease_seconds": seconds,
            "generation": updated["claim_generation"],
        },
    )
    return queries.task_packet(conn, updated, config, session, view=view)


def do_claim(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str | None,
    session: str | None,
    lease_minutes: int | None,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "claim")
    packet: dict[str, Any] | None = None
    skipped: list[dict[str, Any]] = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        if task_id:
            packet = claim_task(conn, config, agent, device, db.load_task(conn, task_id), session, lease_minutes)
        else:
            for row, state in contracts.ready_task_candidates(conn, agent):
                issue = contracts.claim_dependency_issue(conn, config, row, state)
                if issue is not None:
                    code, items = issue
                    skipped.append({
                        "task_id": row["task_id"],
                        "reason": "dependencies_unmet" if code == "dependency.unmet" else code,
                        "dependencies": items,
                    })
                    continue
                at = db.now()
                owner = scheduling.planning_owner(db.dispatch_row(conn, row["task_id"]), at=at)
                if owner is not None and owner != (session, device):
                    skipped.append({"task_id": row["task_id"], "reason": "planning.owned"})
                    continue
                scope = scheduling.paths_for_task(conn, row, at=at)
                conflicts = scheduling.path_conflicts(conn, row, scope=scope, legacy=True) if scope is not None else []
                if scope is None or conflicts:
                    skipped.append({
                        "task_id": row["task_id"], "reason": "needs_scope" if scope is None else "path.overlap",
                        "conflicts": conflicts,
                    })
                    continue
                packet = claim_task(
                    conn, config, agent, device, row, session, lease_minutes,
                    dependencies_checked=True, scope_checked=True,
                )
                break
        active = len(contracts.active_task_ids(conn, agent))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "task": packet,
        "skipped": skipped,
        "concurrency": {"active": active, "limit": task_limit(config, agent)},
        "session": session,
        "warnings": [],
    }


def do_release(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    reason: str,
    session: str | None,
    if_expired: bool = False,
) -> dict[str, Any]:
    info = contracts.identity(config, agent, device, "release")
    if not reason.strip():
        raise HubError("input.invalid", tr("err.input.empty_release_reason"))
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        if row["status"] != "in_progress":
            raise HubError("task.state", tr("err.task.state_release", status=row["status"]))
        administrator = "administrator" in set(info.get("roles", []))
        forced = row["claimed_by"] != agent
        if forced and not administrator:
            raise HubError("identity.permission", tr("err.identity.release_owner"))
        lease = contracts.lease_state(row)
        if if_expired:
            if not administrator:
                raise HubError("identity.permission", tr("err.identity.release_expired_admin"))
            if not lease["lease_seconds"]:
                raise HubError("task.state", tr("err.task.state_no_lease"))
            if lease["expires_at"] is None:
                raise HubError("state.corrupt", tr("err.state.lease_timestamp"))
            if not lease["expired"]:
                raise HubError("task.state", tr("err.task.state_lease_active", remaining=lease["remaining_seconds"]))
        if not forced:
            contracts.require_session(config, row, session, "release")
            if row["active_device"] != device:
                raise HubError(
                    "task.state",
                    tr("err.task.state_release_device", active_device=row["active_device"]),
                    hint=tr("hint.handoff_first", active_device=row["active_device"], device=device),
                )
        db.clear_claim(conn, task_id, "ready", db.now())
        db.record(
            conn,
            agent,
            device,
            "task.release",
            task_id,
            {
                "executor": row["claimed_by"],
                "previous_status": row["status"],
                "worktree": row["worktree_path"],
                "branch": row["branch"],
                "session": row["claim_session"],
                "lease_expired": lease["expired"],
                "reason": reason.strip(),
                "forced": forced,
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"task_id": task_id, "status": "ready", "warnings": []}


def fresh_checkpoint_event(
    conn: sqlite3.Connection, task_id: str, executor: str, device: str
) -> sqlite3.Row | None:
    boundary = conn.execute(
        "SELECT event_id FROM events WHERE entity_id=? AND action IN "
        "('task.claim','task.handoff','task.handoff.force') ORDER BY event_id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    checkpoint = conn.execute(
        "SELECT event_id,detail_json FROM events WHERE entity_id=? AND action='task.checkpoint' "
        "AND agent_id=? AND device=? ORDER BY event_id DESC LIMIT 1",
        (task_id, executor, device),
    ).fetchone()
    if not boundary or not checkpoint or checkpoint["event_id"] <= boundary["event_id"]:
        return None
    return cast(sqlite3.Row, checkpoint)


def do_handoff(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    to_device: str,
    note: str,
    session: str | None,
    to_session: str | None = None,
    *,
    progress: dict[str, Any] | None = None,
    replacement_work: str | None = None,
) -> dict[str, Any]:
    info = contracts.identity(config, agent, device, "handoff")
    if not note.strip():
        raise HubError("input.invalid", tr("err.input.empty_handoff_note"))
    new_session = contracts.session_value(to_session)
    if to_session is not None and new_session is None:
        raise HubError("input.invalid", tr("err.session.format"))
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        if row["status"] != "in_progress" or not row["claimed_by"]:
            raise HubError("task.state", tr("err.task.state_handoff"))
        executor = str(row["claimed_by"])
        executor_info = config["agents"].get(executor, {})
        if to_device not in executor_info.get("devices", []):
            raise HubError(
                "identity.device",
                tr("err.identity.handoff_device", executor=executor, to_device=to_device),
            )
        forced = "administrator" in set(info.get("roles", [])) and agent != executor
        if new_session is not None and (forced or not row["claim_session"]):
            raise HubError("task.session", tr("err.task.handoff_session_owner"))
        if not forced:
            if agent != executor:
                raise HubError("identity.permission", tr("err.identity.handoff_owner"))
            if row["active_device"] != device:
                raise HubError(
                    "task.state",
                    tr("err.task.state_handoff_device", active_device=row["active_device"]),
                )
            contracts.require_session(config, row, session, "handoff")
        if new_session and _session_occupied(conn, executor, new_session, exclude_task_id=task_id):
            raise HubError("task.session", tr("err.work.window_busy"))
        if progress is not None:
            if forced:
                raise HubError("identity.permission", tr("err.identity.handoff_owner"))
            _save_checkpoint(conn, row, agent, device, *contracts.validate_checkpoint_fields(progress))
        checkpoint = fresh_checkpoint_event(conn, task_id, executor, row["active_device"] or "")
        if not forced and checkpoint is None:
            raise HubError(
                "task.state",
                tr("err.task.state_handoff_checkpoint"),
                hint=tr(
                    "hint.checkpoint_before_handoff",
                    active_device=row["active_device"] or device,
                    agent=executor,
                    task_id=task_id,
                ),
            )
        stamp = db.now()
        next_session = new_session or row["claim_session"]
        db.touch_claim(conn, task_id, stamp, active_device=to_device, claim_session=next_session)
        conn.execute("UPDATE task_dispatch SET work_id=? WHERE task_id=?", (replacement_work, task_id))
        db.record(
            conn,
            agent,
            device,
            "task.handoff.force" if forced else "task.handoff",
            task_id,
            {
                "from_device": row["active_device"],
                "to_device": to_device,
                "executor": executor,
                "session": row["claim_session"],
                "to_session": next_session,
                "note": note.strip(),
                "checkpoint_missing": checkpoint is None,
                "checkpoint_event_id": checkpoint["event_id"] if checkpoint else None,
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "task_id": task_id,
        "from_device": row["active_device"],
        "to_device": to_device,
        "session": next_session,
    }


def _save_checkpoint(
    conn: sqlite3.Connection, row: sqlite3.Row, agent: str, device: str,
    summary: str, next_step: str, evidence: list[str],
) -> int:
    task_id = row["task_id"]
    stamp = db.now()
    cursor = conn.execute(
        "INSERT INTO checkpoints(task_id,agent_id,device,summary,next_step,evidence_json,generation,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (task_id, agent, device, summary, next_step, db.json_dump(evidence), row["claim_generation"], stamp),
    )
    db.touch_claim(conn, task_id, stamp)
    db.record(conn, agent, device, "task.checkpoint", task_id, {
        "summary": summary, "next_step": next_step, "generation": row["claim_generation"],
    })
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


def do_checkpoint(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    raw: str,
    session: str | None,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "checkpoint")
    progress = contracts.read_json_argument(raw, "checkpoint")
    summary, next_step, evidence = contracts.validate_checkpoint_fields(progress)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        if row["claimed_by"] != agent or row["status"] != "in_progress":
            raise HubError("task.state", tr("err.task.state_checkpoint_owner"))
        if row["active_device"] != device:
            raise HubError(
                "task.state",
                tr("err.task.state_wrong_device", active_device=row["active_device"]),
                hint=tr("hint.handoff_first", active_device=row["active_device"], device=device),
            )
        contracts.require_session(config, row, session, "checkpoint")
        checkpoint_id = _save_checkpoint(conn, row, agent, device, summary, next_step, evidence)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"task_id": task_id, "checkpoint_id": checkpoint_id, "generation": row["claim_generation"]}


def do_heartbeat(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    session: str | None,
    lease_minutes: int | None,
    note: str = "",
) -> dict[str, Any]:
    info = contracts.identity(config, agent, device, "heartbeat")
    if not session:
        raise HubError("task.session", tr("err.task.session_heartbeat_required"))
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        if row["status"] != "in_progress":
            raise HubError("task.state", tr("err.task.state_heartbeat", status=row["status"]))
        administrator = "administrator" in set(info.get("roles", []))
        forced = administrator and agent != row["claimed_by"]
        if not forced:
            if row["claimed_by"] != agent:
                raise HubError("identity.permission", tr("err.identity.heartbeat_owner"))
            if row["active_device"] != device:
                raise HubError(
                    "task.state",
                    tr("err.task.state_wrong_device", active_device=row["active_device"]),
                    hint=tr("hint.handoff_first", active_device=row["active_device"], device=device),
                )
        if row["claim_session"] and row["claim_session"] != session:
            raise HubError(
                "task.session",
                tr("err.task.session_heartbeat_mismatch", task_id=task_id, bound=row["claim_session"], session=session),
            )
        seconds = row["lease_seconds"] if lease_minutes is None else contracts.lease_seconds_argument(lease_minutes)
        stamp = db.now()
        db.touch_claim(conn, task_id, stamp, claim_session=session, lease_seconds=seconds)
        if not row["claim_session"]:
            db.record(
                conn,
                agent,
                device,
                "task.session.bind",
                task_id,
                {
                    "session": session,
                    "executor": row["claimed_by"],
                    "forced": forced,
                    "active_device": row["active_device"],
                    "note": note.strip(),
                },
            )
        conn.commit()
        updated = db.load_task(conn, task_id)
    except Exception:
        conn.rollback()
        raise
    return {
        "task_id": task_id,
        "session": session,
        "heartbeat_at": stamp,
        "lease": contracts.lease_state(updated),
    }


def do_submit(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    raw: str | dict[str, Any],
    session: str | None,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "submit")
    result = contracts.read_json_argument(raw, "submission_result") if isinstance(raw, str) else dict(raw)
    outcome, commit = contracts.validate_submission_fields(result, compact=isinstance(raw, dict))
    target = "review" if outcome == "completed" else "blocked"
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        if row["claimed_by"] != agent or row["status"] != "in_progress":
            raise HubError("task.state", tr("err.task.state_submit_owner"))
        if row["active_device"] != device:
            raise HubError(
                "task.state",
                tr("err.task.state_wrong_device", active_device=row["active_device"]),
                hint=tr("hint.handoff_first", active_device=row["active_device"], device=device),
            )
        contracts.require_session(config, row, session, "submit")
        contract = contracts.task_contract(row)
        gate_definitions = contract.get("gates", [])
        evaluated = contracts.evaluate_gates(
            gate_definitions, result.get("gate_results"), require_all=(outcome == "completed")
        )
        if outcome == "completed":
            failed = [gate for gate in evaluated if not gate["passed"]]
            if failed:
                detail = "; ".join(
                    f"{gate['id']} ({gate['metric']}): {gate['value']} {gate['operator']} {gate['threshold']}"
                    for gate in failed
                )
                raise HubError(
                    "gate.failed",
                    tr("err.gate.failed_submit", detail=detail),
                    hint=tr("hint.submit_blocked"),
                )
        if evaluated:
            result["gates"] = evaluated
        stats_summary: dict[str, int] | None = None
        if outcome == "completed":
            worktree = str(git_ops.verify_task_worktree(config, row))
            head = git_ops.git(config, "rev-parse", "HEAD", cwd=worktree)
            observed_commit = git_ops.git(config, "rev-parse", "--verify", f"{commit}^{{commit}}", cwd=worktree) if commit else head
            if head != observed_commit:
                raise HubError("git.error", tr("err.git.submit_head", commit=commit, head=head))
            commit = observed_commit
            result["commit"] = commit
            dirty = git_ops.git(config, "status", "--porcelain", cwd=worktree)
            if dirty:
                raise HubError("git.error", tr("err.git.submit_dirty"))
            if not git_ops.git_ok(config, "merge-base", "--is-ancestor", row["base_commit"], commit, cwd=worktree):
                raise HubError("git.error", tr("err.git.submit_ancestor"))
            changed = git_ops.changed_paths(config, str(row["base_commit"]), commit, worktree)
            allowed = scheduling.paths_for_task(conn, row, contract)
            if allowed is None:
                raise HubError("task.state", tr("err.work.needs_scope"))
            forbidden = contract.get("forbidden_paths", [])
            outside = [path for path in changed if not any(git_ops.path_matches(path, pattern) for pattern in allowed)]
            denied = [path for path in changed if any(git_ops.path_matches(path, pattern) for pattern in forbidden)]
            if outside or denied:
                raise HubError("path.boundary", tr("err.path.boundary", outside=outside, denied=denied))
            contracts.verify_artifacts(config, contract.get("artifacts", []), f"task {task_id}")
            collected_stats = git_ops.diff_stats(config, str(row["base_commit"]), commit, worktree)
            result["diff_stats"] = collected_stats
            stats_summary = {
                "files_changed": int(collected_stats["files_changed"]),
                "insertions": int(collected_stats["insertions"]),
                "deletions": int(collected_stats["deletions"]),
            }
        stamp = db.now()
        cursor = conn.execute(
            "INSERT INTO submissions(task_id,agent_id,device,outcome,result_json,created_at) VALUES(?,?,?,?,?,?)",
            (task_id, agent, device, outcome, db.json_dump(result), stamp),
        )
        assert cursor.lastrowid is not None
        submission_id = int(cursor.lastrowid)
        conn.execute(
            "UPDATE tasks SET status=?,approved_submission_id=NULL,lease_seconds=0,last_heartbeat_at=?,updated_at=? "
            "WHERE task_id=?",
            (target, stamp, stamp, task_id),
        )
        event_detail: dict[str, Any] = {
            "summary": result["summary"],
            "session": row["claim_session"],
            "submission_id": submission_id,
        }
        if stats_summary is not None:
            event_detail["diff_stats"] = stats_summary
        continuation = chains.record_submission(conn, row, submission_id, outcome, commit, stamp)
        if continuation is not None:
            event_detail["chain"] = continuation
        db.record(conn, agent, device, f"task.submit.{outcome}", task_id, event_detail)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    data: dict[str, Any] = {"task_id": task_id, "status": target, "submission_id": submission_id, "warnings": []}
    if continuation is not None:
        data["chain"] = continuation
    return data


def do_review(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    action: str,
    note: str,
    expected_submission: int | None = None,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "review")
    if not note.strip():
        raise HubError("input.invalid", tr("err.input.empty_review_note"))
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        step = db.chain_step(conn, task_id)
        if step is not None and (action != "rework" or row["status"] != "blocked"):
            chains.require_single_task(conn, task_id, "review")
        submission = queries.latest_submission(conn, task_id)
        if expected_submission is not None and (
            submission is None or submission["submission_id"] != expected_submission
        ):
            raise HubError("task.state", tr("err.work.review_stale", task_id=task_id))
        if action == "approve":
            if row["status"] != "review":
                raise HubError("task.state", tr("err.task.state_approve"))
            if not submission:
                raise HubError("task.state", tr("err.task.state_approve_no_submission"))
            submitted = queries.submission_result(submission) or {}
            contract = contracts.task_contract(row)
            gate_definitions = contract.get("gates", [])
            if gate_definitions:
                evaluated = contracts.evaluate_gates(
                    gate_definitions, submitted.get("gate_results"), require_all=True
                )
                failed = [gate for gate in evaluated if not gate["passed"]]
                if failed:
                    detail = "; ".join(
                        f"{gate['id']} ({gate['metric']}): {gate['value']} {gate['operator']} {gate['threshold']}"
                        for gate in failed
                    )
                    raise HubError("gate.failed", tr("err.gate.failed_approve", detail=detail))
            target = "approved"
            submission_id: int | None = int(submission["submission_id"])
        elif action == "rework":
            if row["status"] not in {"review", "blocked"}:
                raise HubError("task.state", tr("err.task.state_rework"))
            target = "ready"
            submission_id = None
        else:
            raise HubError("input.invalid", tr("err.input.review_action"))
        self_executed = bool(row["claimed_by"] and row["claimed_by"] == agent)
        if self_executed and self_review_policy(config, agent) == "forbid":
            raise HubError(
                "identity.permission",
                tr("err.identity.self_review_forbid", agent=agent, task_id=task_id),
            )
        stamp = db.now()
        db.clear_claim(conn, task_id, target, stamp, approved_submission_id=submission_id)
        if step is not None:
            chains.resume_blocked_step(conn, step, stamp)
        db.record(
            conn,
            agent,
            device,
            f"task.review.{action}",
            task_id,
            {"note": note.strip(), "self_review": self_executed, "submission_id": submission_id},
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"task_id": task_id, "status": target, "submission_id": submission_id, "self_review": self_executed}


def do_close(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    merge_commit: str | None,
    target_branch: str | None,
    note: str,
    merge_strategy: str = "ancestor",
    allow_diverged: bool = False,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "close")
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        chains.require_single_task(conn, task_id, "close")
        if row["status"] != "approved":
            raise HubError("task.state", tr("err.task.state_close"))
        submission = queries.approved_submission(conn, row)
        if not submission:
            raise HubError("task.state", tr("err.task.state_close_no_submission"))
        result = queries.submission_result(submission) or {}
        task_commit = contracts.required_text(result, "commit", 80)
        git_ops.validate_revision(task_commit, "result.commit")
        if not note.strip():
            raise HubError("input.invalid", tr("err.input.empty_close_note"))
        dispatch = db.dispatch_row(conn, task_id)
        pinned_target = dispatch["target_branch"] if dispatch is not None else None
        if pinned_target and target_branch and target_branch != pinned_target:
            raise HubError("input.invalid", tr("err.work.close_target", branch=pinned_target))
        target_branch = scheduling.target_branch(config, pinned_target or target_branch)
        merge_commit = merge_commit or scheduling.branch_head(config, target_branch)
        git_ops.validate_revision(merge_commit, "merge_commit")
        merge_info = git_ops.verify_merge_strategy(
            config,
            str(row["base_commit"]),
            task_commit,
            merge_commit,
            target_branch,
            merge_strategy,
            allow_diverged,
        )
        contract = contracts.task_contract(row)
        contracts.verify_artifacts(config, contract.get("artifacts", []), f"task {task_id}")
        worktree = git_ops.checked_worktree_for_close(config, row, task_commit)
        branch = str(row["branch"])
        merge_commit = git_ops.target_commit(config, merge_commit, target_branch)
        db.clear_claim(conn, task_id, "closed", db.now())
        detail: dict[str, Any] = {
            "task_commit": task_commit,
            "merge_commit": merge_commit,
            "executor": submission["agent_id"],
            "target_branch": target_branch,
            "session": row["claim_session"],
            "note": note.strip(),
            "submission_id": submission["submission_id"],
            **merge_info,
        }
        artifacts = contract.get("artifacts", [])
        if artifacts:
            detail["artifacts"] = artifacts
        db.record(conn, agent, device, "task.close", task_id, detail)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    cleanup_errors = git_ops.cleanup_closed_task(
        config, worktree, branch, task_commit, target_branch, remove_branch=merge_info["patch_verified"],
    )
    warnings = []
    if cleanup_errors:
        warnings.append({
            "code": "cleanup.pending",
            "message": tr("warn.cleanup_pending"),
            "errors": cleanup_errors,
        })
    return {
        "task_id": task_id,
        "status": "closed",
        "target_branch": target_branch,
        "merge_commit": merge_commit,
        "merge_strategy": merge_info["merge_strategy"],
        "patch_verified": merge_info["patch_verified"],
        "warnings": warnings,
    }


def do_cancel(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str, task_id: str, reason: str
) -> dict[str, Any]:
    info = contracts.identity(config, agent, device, "cancel")
    if not reason.strip():
        raise HubError("input.invalid", tr("err.input.empty_cancel_reason"))
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = db.load_task(conn, task_id)
        chains.require_single_task(conn, task_id, "cancel")
        forced = row["status"] in {"in_progress", "approved"} and "administrator" in set(info.get("roles", []))
        if row["status"] not in {"ready", "blocked", "review"} and not forced:
            raise HubError("task.state", tr("err.task.state_cancel", status=row["status"]))
        stamp = db.now()
        db.clear_claim(
            conn,
            task_id,
            "cancelled",
            stamp,
            cancelled_at=stamp,
            cancelled_by=agent,
            cancel_reason=reason.strip(),
        )
        db.record(
            conn,
            agent,
            device,
            "task.cancel",
            task_id,
            {
                "reason": reason.strip(),
                "previous_status": row["status"],
                "executor": row["claimed_by"],
                "forced": forced,
            },
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    dependents = contracts.dependents_of(conn, task_id)
    warnings = []
    if dependents:
        warnings.append({
            "code": "dependency.cancelled",
            "message": tr("warn.dep_cancelled"),
            "dependents": dependents,
        })
    return {"task_id": task_id, "status": "cancelled", "warnings": warnings}


def do_prune(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str, apply_changes: bool
) -> dict[str, Any]:
    """Reclaim worktrees nothing is working in. Reports first; only --apply removes."""
    contracts.identity(config, agent, device, "prune")
    repository = Path(str(config["execution"]["repository"])).expanduser().resolve()
    root = Path(str(config["execution"]["worktree_root"])).expanduser().resolve()
    report: list[dict[str, Any]] = []
    conn.execute("BEGIN IMMEDIATE" if apply_changes else "BEGIN")
    try:
        rows = conn.execute("SELECT * FROM tasks").fetchall()
        by_path = {Path(row["worktree_path"]).absolute(): row for row in rows}
        entries = git_ops.registered_worktrees(config)
        for entry in entries:
            resolved = Path(str(entry["path"])).absolute()
            if resolved == repository:
                continue
            row = by_path.get(resolved)
            task_id = str(row["task_id"]) if row else None
            status = str(row["status"]) if row else None
            reason = None
            if row is None:
                reason = "not a registered task"
            elif status not in TERMINAL_STATUSES:
                reason = f"live task ({status})"
            elif entry.get("locked"):
                reason = "worktree is locked"
            else:
                try:
                    if git_ops.expected_worktree(config, row) != resolved or entry["branch"] != row["branch"]:
                        reason = "worktree identity differs from the task"
                    elif resolved.exists():
                        git_ops.verify_task_worktree(config, row, entries)
                        if git_ops.git(config, "status", "--porcelain", cwd=str(resolved)):
                            reason = "uncommitted changes"
                except HubError:
                    reason = "git could not verify this worktree"
            item: dict[str, Any] = {
                "path": str(resolved),
                "task_id": task_id,
                "status": status,
                "branch": entry["branch"],
                "action": "skipped" if reason else ("removed" if apply_changes else "would-remove"),
            }
            if reason:
                item["reason"] = reason
            elif apply_changes:
                try:
                    git_ops.git(config, "worktree", "remove", str(resolved))
                except (HubError, OSError) as exc:
                    item.update(action="skipped", reason=str(exc))
                else:
                    db.record(conn, agent, device, "worktree.prune", str(task_id), {
                        "path": str(resolved), "branch": entry["branch"], "task_id": task_id,
                    })
            report.append(item)

        active_branches = {entry["branch"] for entry in (
            git_ops.registered_worktrees(config) if apply_changes else entries
        )}
        for row in rows:
            branch = str(row["branch"])
            if row["status"] != "closed" or branch in active_branches or not branch.startswith("agenthub/"):
                continue
            closure = conn.execute(
                "SELECT detail_json FROM events WHERE entity_id=? AND action='task.close' ORDER BY event_id DESC LIMIT 1",
                (row["task_id"],),
            ).fetchone()
            submission = queries.approved_submission(conn, row)
            if not closure or not submission:
                continue
            detail = db.load_state_json(closure["detail_json"], f"task {row['task_id']} closure")
            if not isinstance(detail, dict) or detail.get("patch_verified") is not True:
                continue
            result = queries.submission_result(submission) or {}
            commit = result.get("commit")
            target = detail.get("target_branch")
            merged = detail.get("merge_commit")
            if not isinstance(commit, str) or not isinstance(target, str) or not isinstance(merged, str) or target == branch:
                continue
            if detail.get("task_commit") != commit:
                continue
            if git_ops.git(config, "rev-parse", "--verify", f"refs/heads/{branch}", check=False) != commit:
                continue
            if not git_ops.git_ok(config, "merge-base", "--is-ancestor", merged, f"refs/heads/{target}"):
                continue
            # Chain closure attests to its cumulative patch at the immutable merge commit.
            # A later step can replace the patch of an earlier step entirely.
            if detail.get("merge_strategy") in {"squash", "rebase"} and not detail.get("chain"):
                if not git_ops.target_contains_patch(config, str(row["base_commit"]), commit, merged):
                    continue
            item = {
                "path": str(row["worktree_path"]), "task_id": row["task_id"],
                "status": "closed", "branch": branch, "action": "would-remove",
            }
            if apply_changes:
                try:
                    removed = git_ops.remove_verified_branch(config, branch, commit, target)
                except (HubError, OSError) as exc:
                    item.update(action="skipped", reason=str(exc))
                else:
                    if removed:
                        item["action"] = "removed"
                        db.record(conn, agent, device, "worktree.prune", str(row["task_id"]), {
                            "path": item["path"], "branch": branch, "task_id": row["task_id"],
                        })
                    else:
                        item.update(action="skipped", reason="branch changed or is in use")
            report.append(item)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "applied": apply_changes,
        "worktree_root": str(root),
        "candidates": report,
        "removed": sum(1 for item in report if item["action"] == "removed"),
        "skipped": sum(1 for item in report if item["action"] == "skipped"),
        "note": tr("text.prune_note_applied") if apply_changes else tr("text.prune_note_dry"),
        "warnings": [],
    }


def do_supersede(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    task_id: str,
    new_spec: str,
    reason: str,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "supersede")
    if not reason.strip():
        raise HubError("input.invalid", tr("err.input.empty_supersede_reason"))
    spec = contracts.validate_task_contract(config, new_spec)
    new_id = str(spec["id"])
    acknowledgements: list[dict[str, Any]] = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        old_row = db.load_task(conn, task_id)
        chains.require_single_task(conn, task_id, "cancel")
        if old_row["status"] not in {"ready", "blocked", "review", "in_progress"}:
            raise HubError("task.state", tr("err.task.state_supersede", status=old_row["status"]))
        if old_row["superseded_by"]:
            raise HubError(
                "task.state",
                tr("err.task.state_already_superseded", task_id=task_id, superseded_by=old_row["superseded_by"]),
            )
        stamp = db.now()
        acknowledgements = contracts.insert_task(conn, config, agent, spec, stamp, supersedes=task_id, queued=True)
        detail: dict[str, Any] = {"new_task": new_id, "reason": reason.strip()}
        if acknowledgements:
            detail["path_overlap_ack"] = acknowledgements
        db.record(conn, agent, device, "task.supersede.new_posted", task_id, detail)
        db.clear_claim(
            conn,
            task_id,
            "cancelled",
            stamp,
            cancelled_at=stamp,
            cancelled_by=agent,
            cancel_reason=f"superseded by {new_id}: {reason.strip()}",
            superseded_by=new_id,
        )
        db.record(
            conn,
            agent,
            device,
            "task.supersede.old_cancelled",
            task_id,
            {"new_task": new_id, "reason": reason.strip(), "previous_status": old_row["status"]},
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    warnings = []
    if acknowledgements:
        warnings.append({
            "code": "path.overlap.ack",
            "message": tr("warn.path_overlap_ack"),
            "acknowledgements": acknowledgements,
        })
    dependents = contracts.dependents_of(conn, task_id)
    if dependents:
        warnings.append({
            "code": "dependency.cancelled",
            "message": tr("warn.dep_superseded"),
            "dependents": dependents,
        })
    return {"old_task": task_id, "new_task": new_id, "warnings": warnings}


def do_decision(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    device: str,
    key: str,
    summary: str,
    rationale: str,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "decision")
    if not key.strip() or not summary.strip() or not rationale.strip():
        raise HubError("input.invalid", tr("err.input.empty_decision_fields"))
    stamp = db.now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        db.save_decision(conn, agent, device, key, summary, rationale, stamp)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"key": key, "summary": summary, "warnings": []}
