"""Publish, advance, and verify ordered task chains on the authority host."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, cast

from . import briefs, contracts, db, git_ops, scheduling
from .config import max_contract_bytes, self_review_policy
from .constants import MAX_CHAIN_SPEC_BYTES
from .errors import HubError
from .i18n import tr


def _load_chain(conn: sqlite3.Connection, chain_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM task_chains WHERE chain_id=?", (chain_id,)).fetchone()
    if row is None:
        raise HubError("chain.not_found", tr("err.chain.not_found", chain_id=chain_id))
    return cast(sqlite3.Row, row)


def _steps(conn: sqlite3.Connection, chain_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT t.*, s.position, s.submission_id AS checked_submission_id FROM task_chain_steps s "
        "JOIN tasks t USING(task_id) WHERE s.chain_id=? ORDER BY s.position",
        (chain_id,),
    ).fetchall()


def _set_status(conn: sqlite3.Connection, chain_id: str, status: str, stamp: str) -> None:
    conn.execute("UPDATE task_chains SET status=?,updated_at=? WHERE chain_id=?", (status, stamp, chain_id))


def _checked_result(
    conn: sqlite3.Connection, task_id: str, submission_id: int,
) -> tuple[sqlite3.Row, dict[str, Any]]:
    submission = conn.execute(
        "SELECT * FROM submissions WHERE task_id=? AND submission_id=? AND outcome='completed'",
        (task_id, submission_id),
    ).fetchone()
    if submission is not None:
        result = db.load_state_json(submission["result_json"], f"submission {submission_id}")
        if isinstance(result, dict) and isinstance(result.get("commit"), str):
            git_ops.validate_revision(result["commit"], "result.commit")
            return submission, result
    raise HubError("state.corrupt", tr("err.chain.checked_result", task_id=task_id))


def _step_contract(
    config: dict[str, Any], value: Any, decision_key: str, base: str, predecessor: str | None,
) -> dict[str, Any]:
    if not isinstance(value, dict) or {"base_commit", "decision_key", "depends_on"} & value.keys():
        raise HubError("contract.invalid", tr("err.chain.step_contract"))
    return contracts.validate_contract_fields(
        value | {"decision_key": decision_key, "base_commit": base, "depends_on": [predecessor] if predecessor else []},
        config,
    )


def _publish_step(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    chain_id: str, position: int, spec: dict[str, Any], stamp: str,
    *, queued: bool = False,
) -> list[dict[str, Any]]:
    acknowledgements = contracts.insert_task(conn, config, agent, spec, stamp, queued=queued)
    conn.execute(
        "INSERT INTO task_chain_steps(task_id,chain_id,position) VALUES(?,?,?)",
        (spec["id"], chain_id, position),
    )
    detail: dict[str, Any] = {"chain": chain_id, "position": position, "assignee": spec["assignee"]}
    if acknowledgements:
        detail["path_overlap_ack"] = acknowledgements
    db.record(conn, agent, device, "task.post", spec["id"], detail)
    return acknowledgements


def do_post(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    raw: str, *, dry_run: bool = False, brief: bool = False,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "post")
    spec = contracts.read_json_argument(raw, "chain", MAX_CHAIN_SPEC_BYTES)
    if not brief:
        unknown = sorted(spec.keys() - {"id", "title", "decision_key", "target_branch", "steps"})
        if unknown:
            raise HubError("contract.invalid", tr("err.contract.unknown_fields", unknown=unknown))

    pending: list[dict[str, Any]] = []
    acknowledgements: list[dict[str, Any]] = []
    with conn:
        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
        if brief:
            spec = briefs.expand_chain(conn, config, spec)
        chain_id = contracts.required_text(spec, "id", 120)
        title = contracts.required_text(spec, "title", 200)
        decision_key = contracts.required_text(spec, "decision_key", 160)
        target = git_ops.validate_branch_name(contracts.required_text(spec, "target_branch"), "target_branch")
        steps = spec.get("steps")
        if not isinstance(steps, list) or not steps:
            raise HubError("contract.invalid", tr("err.chain.steps"))
        if conn.execute("SELECT 1 FROM task_chains WHERE chain_id=?", (chain_id,)).fetchone():
            raise HubError("contract.invalid", tr("err.chain.duplicate", chain_id=chain_id))
        if not brief and not conn.execute("SELECT 1 FROM decisions WHERE decision_key=?", (decision_key,)).fetchone():
            raise HubError("contract.invalid", tr("err.contract.missing_decision", decision_key=decision_key))
        base = git_ops.git(config, "rev-parse", "--verify", f"refs/heads/{target}^{{commit}}")
        stamp = db.now()
        if not dry_run:
            if brief:
                db.save_decision(conn, agent, device, decision_key, spec["goal"], tr("text.brief.intent"), stamp)
            conn.execute(
                "INSERT INTO task_chains(chain_id,title,decision_key,base_commit,target_branch,status,"
                "created_by,created_at,updated_at) VALUES(?,?,?,?,?,'running',?,?,?)",
                (chain_id, title, decision_key, base, target, agent, stamp, stamp),
            )
        predecessor = None
        for position, value in enumerate(steps, 1):
            step = _step_contract(config, value, decision_key, base, predecessor)
            if step["branch"] == target:
                raise HubError("contract.invalid", tr("err.chain.step_branch", branch=target))
            if dry_run:
                acknowledgements.extend(contracts.check_task_constraints(
                    conn, config, step, pending=pending, queued=True, pending_decision=decision_key if brief else None,
                ))
            else:
                acknowledgements.extend(_publish_step(
                    conn, config, agent, device, chain_id, position, step, stamp, queued=True,
                ))
                if brief and position == 1:
                    conn.execute("INSERT INTO task_dispatch(task_id,target_branch) VALUES(?,?)", (step["id"], target))
            pending.append(step)
            predecessor = step["id"]
        task_ids = [step["id"] for step in pending]
        if not dry_run:
            db.record(conn, agent, device, "chain.post", chain_id, {
                "decision_key": decision_key, "base_commit": base, "target_branch": target, "steps": task_ids,
            })
    warnings = []
    if acknowledgements:
        warnings.append({
            "code": "path.overlap.ack", "message": tr("warn.path_overlap_ack"), "acknowledgements": acknowledgements,
        })
    return {
        "id": chain_id, "dry_run": dry_run, "base_commit": base, "target_branch": target,
        "steps": task_ids, "next_task_id": task_ids[0], "warnings": warnings,
    }


def step_context(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    step = db.chain_step(conn, task_id)
    if step is None:
        return None
    chain = _load_chain(conn, step["chain_id"])
    data = {
        "id": chain["chain_id"], "status": chain["status"], "position": step["position"],
        "checked": step["submission_id"] is not None,
    }
    if step["position"] > 1:
        previous = conn.execute(
            "SELECT task_id,submission_id FROM task_chain_steps WHERE chain_id=? AND position=?",
            (step["chain_id"], step["position"] - 1),
        ).fetchone()
        if previous and previous["submission_id"] is not None:
            _, result = _checked_result(conn, previous["task_id"], previous["submission_id"])
            data["previous"] = {"task_id": previous["task_id"]} | {
                key: result[key] for key in ("commit", "summary", "tests", "evidence") if key in result
            }
    return data


def review_queue(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        "SELECT c.chain_id AS id,c.title,c.decision_key,c.status,c.updated_at,s.submission_id AS tail_submission_id "
        "FROM task_chains c JOIN task_chain_steps s ON s.chain_id=c.chain_id "
        "AND s.position=(SELECT MAX(position) FROM task_chain_steps WHERE chain_id=c.chain_id) "
        "WHERE c.status='review' ORDER BY c.updated_at,c.chain_id LIMIT 25"
    )]


def record_submission(
    conn: sqlite3.Connection, row: sqlite3.Row, submission_id: int, outcome: str, commit: str, stamp: str,
) -> dict[str, Any] | None:
    """Record a checked step and open the next step in the submit transaction."""
    step = db.chain_step(conn, row["task_id"])
    if step is None:
        return None
    chain_id = step["chain_id"]
    if outcome == "blocked":
        _set_status(conn, chain_id, "blocked", stamp)
        return {"id": chain_id, "status": "blocked", "next_task_id": None, "next_assignee": None}

    conn.execute("UPDATE task_chain_steps SET submission_id=? WHERE task_id=?", (submission_id, row["task_id"]))
    db.clear_claim(conn, row["task_id"], "review", stamp)
    following = conn.execute(
        "SELECT t.task_id,t.assignee,t.status FROM task_chain_steps s JOIN tasks t USING(task_id) "
        "WHERE s.chain_id=? AND s.position=?",
        (chain_id, step["position"] + 1),
    ).fetchone()
    if not following:
        _set_status(conn, chain_id, "review", stamp)
        return {"id": chain_id, "status": "review", "next_task_id": None, "next_assignee": None}
    if following["status"] != "ready":
        raise HubError("state.conflict", tr("err.chain.next_state", task_id=following["task_id"]))
    conn.execute(
        "UPDATE tasks SET base_commit=?,updated_at=? WHERE task_id=?", (commit, stamp, following["task_id"])
    )
    _set_status(conn, chain_id, "running", stamp)
    return {
        "id": chain_id, "status": "running", "next_task_id": following["task_id"],
        "next_assignee": following["assignee"],
    }


def resume_blocked_step(conn: sqlite3.Connection, step: sqlite3.Row, stamp: str) -> None:
    _set_status(conn, step["chain_id"], "running", stamp)


def require_single_task(conn: sqlite3.Connection, task_id: str, command: str) -> None:
    step = db.chain_step(conn, task_id)
    if step is not None:
        raise HubError(
            "task.state", tr("err.chain.managed_task", task_id=task_id, chain_id=step["chain_id"]),
            hint=tr(f"hint.chain.{command}"),
        )


def do_show(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str, chain_id: str,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "review")
    chain = _load_chain(conn, chain_id)
    steps = []
    head = chain["base_commit"]
    tail_id = None
    head_branch = None
    for row in _steps(conn, chain_id):
        submission_id = row["checked_submission_id"]
        result = None
        if submission_id is not None:
            _, result = _checked_result(conn, row["task_id"], submission_id)
            head, tail_id, head_branch = result["commit"], submission_id, row["branch"]
        elif row["status"] == "blocked":
            blocked = conn.execute(
                "SELECT result_json FROM submissions WHERE task_id=? AND outcome='blocked' "
                "ORDER BY submission_id DESC LIMIT 1", (row["task_id"],)
            ).fetchone()
            if blocked:
                result = db.load_state_json(blocked["result_json"], f"task {row['task_id']}")
        steps.append({
            "id": row["task_id"], "title": row["title"], "position": row["position"], "assignee": row["assignee"],
            "status": row["status"], "base_commit": row["base_commit"], "submission_id": submission_id,
            "result": result,
        })
    approval = conn.execute(
        "SELECT agent_id,occurred_at,detail_json FROM events WHERE entity_id=? AND action='chain.review.approve' "
        "ORDER BY event_id DESC LIMIT 1", (chain_id,),
    ).fetchone()
    review = None
    if approval:
        detail = db.load_state_json(approval["detail_json"], f"chain {chain_id} approval")
        if not isinstance(detail, dict) or not isinstance(detail.get("diff_stats"), dict):
            raise HubError(
                "state.corrupt",
                tr("err.state.corrupt", label=f"chain {chain_id} approval", exc="missing diff stats"),
            )
        review = {"agent": approval["agent_id"], "at": approval["occurred_at"], **detail}
        stats = review["diff_stats"]
    else:
        stats = git_ops.diff_stats(config, chain["base_commit"], head, str(config["execution"]["repository"]))
    return {"chain": dict(chain) | {
        "id": chain_id, "tail_submission_id": tail_id, "head": head, "head_branch": head_branch,
        "steps": steps, "diff_stats": stats, "review": review,
    }}


def _complete_steps(
    conn: sqlite3.Connection, chain_id: str, status: str,
) -> list[tuple[sqlite3.Row, sqlite3.Row, dict[str, Any]]]:
    completed = []
    for step in _steps(conn, chain_id):
        checked = step["checked_submission_id"]
        if checked is None or step["status"] != status or (status == "approved" and step["approved_submission_id"] != checked):
            raise HubError("state.corrupt", tr("err.chain.checked_result", task_id=step["task_id"]))
        submission, result = _checked_result(conn, step["task_id"], checked)
        completed.append((step, submission, result))
    if not completed:
        raise HubError("state.corrupt", tr("err.chain.empty", chain_id=chain_id))
    return completed


def _require_status(chain: sqlite3.Row, expected: str) -> None:
    if chain["status"] != expected:
        raise HubError("chain.state", tr(
            "err.chain.state", chain_id=chain["chain_id"], status=chain["status"], expected=expected,
        ))


def do_review(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    chain_id: str, action: str, submission_id: int, note: str, fix: str | None,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "review")
    if not note.strip():
        raise HubError("input.invalid", tr("err.input.empty_review_note"))
    if (action == "rework") != (fix is not None):
        raise HubError("input.invalid", tr("err.chain.fix"))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        chain = _load_chain(conn, chain_id)
        _require_status(chain, "review")
        completed = _complete_steps(conn, chain_id, "review")
        tail, tail_submission, tail_result = completed[-1]
        if submission_id != tail_submission["submission_id"]:
            raise HubError("chain.state", tr("err.chain.review_stale", chain_id=chain_id))
        own_tasks = [step["task_id"] for step, submission, _ in completed if submission["agent_id"] == agent]
        if own_tasks and self_review_policy(config, agent) == "forbid":
            raise HubError("identity.permission", tr("err.chain.self_review", agent=agent, chain_id=chain_id))
        detail: dict[str, Any] = {
            "note": note.strip(), "self_review": bool(own_tasks), "own_tasks": own_tasks,
            "tail_submission_id": submission_id, "head": tail_result["commit"],
        }
        stamp = db.now()
        if fix is not None:
            raw = contracts.read_json_argument(fix, "chain_step", max_contract_bytes(config))
            if "goal" in raw:
                raw = briefs.expand_step(conn, config, raw)
            spec = _step_contract(config, raw, chain["decision_key"], tail_result["commit"], tail["task_id"])
            if spec["branch"] == chain["target_branch"]:
                raise HubError("contract.invalid", tr("err.chain.step_branch", branch=chain["target_branch"]))
            acknowledgements = _publish_step(
                conn, config, agent, device, chain_id, tail["position"] + 1, spec, stamp, queued=True,
            )
            conflicts = scheduling.path_conflicts(conn, tail)
            if conflicts:
                raise HubError("path.overlap", tr("err.work.overlap"), {"conflicts": conflicts})
            tail_step = db.chain_step(conn, str(tail["task_id"]))
            assert tail_step is not None
            scheduling.reserve_chain_paths(conn, tail_step)
            detail["next_task_id"] = spec["id"]
            detail["next_assignee"] = spec["assignee"]
            if acknowledgements:
                detail["path_overlap_ack"] = acknowledgements
            status = "running"
        else:
            for step, submission, _ in completed:
                db.clear_claim(conn, step["task_id"], "approved", stamp, approved_submission_id=submission["submission_id"])
            detail["submission_ids"] = {step["task_id"]: sub["submission_id"] for step, sub, _ in completed}
            detail["diff_stats"] = git_ops.diff_stats(
                config, chain["base_commit"], tail_result["commit"], str(config["execution"]["repository"]),
            )
            status = "approved"
        _set_status(conn, chain_id, status, stamp)
        db.record(conn, agent, device, f"chain.review.{action}", chain_id, detail)
    return {"id": chain_id, "status": status, **detail}


def do_close(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    chain_id: str, merge_commit: str | None, strategy: str, note: str,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "close")
    if not note.strip():
        raise HubError("input.invalid", tr("err.input.empty_close_note"))
    cleanup: list[tuple[Path | None, str, str]] = []
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        chain = _load_chain(conn, chain_id)
        _require_status(chain, "approved")
        completed = _complete_steps(conn, chain_id, "approved")
        target = git_ops.validate_branch_name(chain["target_branch"], "target_branch")
        if merge_commit is None:
            merge_commit = git_ops.git(config, "rev-parse", "--verify", f"refs/heads/{target}^{{commit}}")
        git_ops.validate_revision(merge_commit, "merge_commit")
        head = completed[-1][2]["commit"]
        merge_info = git_ops.verify_merge_strategy(config, chain["base_commit"], head, merge_commit, target, strategy, False)
        for step, _, result in completed:
            task_id = step["task_id"]
            artifacts = contracts.task_contract(step).get("artifacts", [])
            contracts.verify_artifacts(config, artifacts, f"task {task_id}")
            commit = result["commit"]
            cleanup.append((git_ops.checked_worktree_for_close(config, step, commit), step["branch"], commit))
        merged = git_ops.target_commit(config, merge_commit, target)
        detail = {
            "chain": chain_id, "chain_base_commit": chain["base_commit"], "chain_head": head,
            "target_branch": target, "merge_commit": merged, "note": note.strip(), **merge_info,
        }
        stamp = db.now()
        for step, submission, result in completed:
            task_id = step["task_id"]
            db.clear_claim(conn, task_id, "closed", stamp)
            db.record(conn, agent, device, "task.close", task_id, detail | {
                "task_commit": result["commit"], "executor": submission["agent_id"],
                "submission_id": submission["submission_id"],
                "artifacts": contracts.task_contract(step).get("artifacts", []),
            })
        _set_status(conn, chain_id, "closed", stamp)
        db.record(conn, agent, device, "chain.close", chain_id, detail)

    errors = []
    for worktree, branch, commit in cleanup:
        errors.extend(git_ops.cleanup_closed_task(config, worktree, branch, commit, target, remove_branch=True))
    warnings = []
    if errors:
        warnings.append({"code": "cleanup.pending", "message": tr("warn.cleanup_pending"), "errors": errors})
    return {"id": chain_id, "status": "closed", **detail, "warnings": warnings}


def do_cancel(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str, chain_id: str, reason: str,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "cancel")
    if not reason.strip():
        raise HubError("input.invalid", tr("err.input.empty_cancel_reason"))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        chain = _load_chain(conn, chain_id)
        if chain["status"] in {"closed", "cancelled"}:
            raise HubError("chain.state", tr("err.chain.cancel_state", chain_id=chain_id, status=chain["status"]))
        stamp = db.now()
        steps = []
        for step in _steps(conn, chain_id):
            steps.append(step["task_id"])
            db.clear_claim(
                conn, step["task_id"], "cancelled", stamp, cancelled_at=stamp, cancelled_by=agent, cancel_reason=reason.strip(),
            )
        _set_status(conn, chain_id, "cancelled", stamp)
        db.record(conn, agent, device, "chain.cancel", chain_id, {"steps": steps, "reason": reason.strip()})
    return {"id": chain_id, "status": "cancelled", "steps": steps, "reason": reason.strip()}
