"""Expand compact user input into task contracts on the authority."""
from __future__ import annotations

import re
import sqlite3
from typing import Any
from uuid import uuid4

from . import contracts, db, scheduling
from .config import has_executor_role
from .errors import HubError
from .i18n import tr

_SIMPLE_NUMBER = re.compile(r"\^?([A-Za-z0-9_-]*)\(\?P<seq>\\d(?:\{([0-9]+)\}|\+)\)([A-Za-z0-9_-]*)\$?")


def _numbered_id(naming: dict[str, Any], kind: str, number: int) -> str:
    pattern = naming[f"{kind}_pattern"]
    simple = _SIMPLE_NUMBER.fullmatch(pattern.replace("[0-9]", r"\d"))
    template = naming.get(f"{kind}_template")
    digits = naming["seq_digits"]
    if simple:
        prefix, size, suffix = simple.groups()
        digits = int(size or digits)
        template = template or f"{prefix}{{seq}}{suffix}"
    if isinstance(template, str) and template:
        value = template.replace("{seq}", str(number).zfill(digits))
        if re.fullmatch(pattern, value):
            return value
    raise HubError("contract.invalid", tr("err.brief.numbering", kind=kind))


def default_executor(config: dict[str, Any], requested: str | None) -> str:
    configured = requested or config["execution"].get("default_executor")
    if configured:
        return str(configured)
    eligible = [
        agent for agent, info in config["agents"].items()
        if has_executor_role(info) and info.get("enabled", True)
    ]
    if len(eligible) == 1:
        return str(eligible[0])
    raise HubError("config.invalid", tr("err.config.default_executor"))


def _task_fields(
    conn: sqlite3.Connection, config: dict[str, Any], value: dict[str, Any], offset: int,
) -> dict[str, Any]:
    unknown = sorted(value.keys() - {"goal", "acceptance", "paths", "assignee"})
    if unknown:
        raise HubError("contract.invalid", tr("err.contract.unknown_fields", unknown=unknown))
    goal = contracts.required_text(value, "goal")
    acceptance = contracts.required_list(value, "acceptance")
    paths = scheduling.normalize_scope(value["paths"]) if value.get("paths") is not None else None
    assignee = contracts.required_text(value, "assignee", 80) if value.get("assignee") is not None else None
    naming = config.get("task_naming")
    pattern = naming["task_pattern"] if naming else r"T-(?P<seq>\d+)"
    number = max(contracts.task_sequences(conn, pattern), default=0) + offset + 1
    return {
        "id": _numbered_id(naming, "task", number) if naming else f"T-{number:04d}",
        "chain_id": _numbered_id(naming, "chain", number) if naming else "",
        "title": goal.splitlines()[0][:200], "objective": goal,
        "assignee": default_executor(config, assignee), "instructions": [goal],
        "acceptance": acceptance, "allowed_paths": paths or ["**"],
    }


def do_post(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str,
    value: dict[str, Any], target: str | None, *, dry_run: bool,
) -> dict[str, Any]:
    contracts.identity(config, agent, device, "post")
    with conn:
        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
        branch = scheduling.target_branch(config, target)
        key = f"post-{uuid4().hex}"
        fields = _task_fields(conn, config, value, 0)
        scope = fields["allowed_paths"] if value.get("paths") is not None else None
        spec = contracts.validate_contract_fields(fields | {
            "base_commit": scheduling.branch_head(config, branch), "decision_key": key,
        }, config)
        if dry_run:
            contracts.check_task_constraints(conn, config, spec, queued=True, pending_decision=key)
        else:
            stamp = db.now()
            db.save_decision(conn, agent, device, key, spec["objective"], tr("text.brief.intent"), stamp)
            contracts.insert_task(conn, config, agent, spec, stamp, queued=True)
            conn.execute(
                "INSERT INTO task_dispatch(task_id,target_branch,scope_json) VALUES(?,?,?)",
                (spec["id"], branch, db.json_dump(scope) if scope is not None else None),
            )
            db.record(conn, agent, device, "task.post", spec["id"], {
                "decision_key": key, "assignee": spec["assignee"], "scope": scope, "target_branch": branch,
            })
    return {"id": spec["id"], "status": "ready", "dry_run": dry_run, "assignee": spec["assignee"],
            "target_branch": branch, "scope": scope, "warnings": []}


def expand_step(conn: sqlite3.Connection, config: dict[str, Any], brief: dict[str, Any]) -> dict[str, Any]:
    if brief.get("paths") is None:
        raise HubError("contract.invalid", tr("err.brief.chain_scope"))
    return _task_fields(conn, config, brief, 0)


def expand_chain(
    conn: sqlite3.Connection, config: dict[str, Any], brief: dict[str, Any],
) -> dict[str, Any]:
    unknown = sorted(brief.keys() - {"goal", "steps", "assignee", "target_branch"})
    if unknown:
        raise HubError("contract.invalid", tr("err.contract.unknown_fields", unknown=unknown))
    goal = contracts.required_text(brief, "goal")
    steps = brief.get("steps")
    if not isinstance(steps, list) or not steps:
        raise HubError("contract.invalid", tr("err.chain.steps"))
    expanded = []
    for offset, step in enumerate(steps):
        if not isinstance(step, dict) or step.get("paths") is None:
            raise HubError("contract.invalid", tr("err.brief.chain_scope"))
        expanded.append(_task_fields(conn, config, {"assignee": brief.get("assignee")} | step, offset))
    target = contracts.required_text(brief, "target_branch") if brief.get("target_branch") is not None else None
    return {"id": f"CHAIN-{uuid4().hex[:12]}", "title": goal.splitlines()[0][:200], "goal": goal,
            "decision_key": f"post-{uuid4().hex}", "target_branch": scheduling.target_branch(config, target),
            "steps": expanded}
