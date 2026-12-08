"""Task Contract 2.0 validation, identity authorization, gates, artifacts, and dependencies."""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from . import db, git_ops
from .arguments import JSON_OPTIONS, split_command
from .config import has_executor_role, max_contract_bytes, session_policy, task_limit
from .constants import (
    CONTRACT_FIELDS,
    GATE_COMPARE,
    GATE_OPERATORS,
    MAX_CONTRACT_BYTES,
    MAX_LEASE_MINUTES,
    PERMISSIONS,
    SESSION_PATTERN,
)
from .errors import HubError
from .i18n import tr


def session_value(raw: str | None) -> str | None:
    """A window identifier declared by the caller; workflow metadata, not a credential."""
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    if not SESSION_PATTERN.fullmatch(value):
        raise HubError("input.invalid", tr("err.session.format"))
    return value


def lease_seconds_argument(minutes: int | None) -> int:
    if minutes is None:
        return 0
    if type(minutes) is not int or not 0 <= minutes <= MAX_LEASE_MINUTES:
        raise HubError("input.invalid", tr("err.lease.range", max_minutes=MAX_LEASE_MINUTES))
    return minutes * 60


def lease_state(row: sqlite3.Row) -> dict[str, Any]:
    seconds = row["lease_seconds"] if "lease_seconds" in row.keys() else 0
    last = row["last_heartbeat_at"] if "last_heartbeat_at" in row.keys() else None
    expires_at: str | None = None
    remaining: int | None = None
    expired = False
    if seconds and last:
        try:
            heartbeat = dt.datetime.fromisoformat(last)
            if heartbeat.utcoffset() is not None:
                expiry = heartbeat.astimezone(dt.timezone.utc) + dt.timedelta(seconds=seconds)
                expires_at = expiry.isoformat()
                delta = (expiry - dt.datetime.now(dt.timezone.utc)).total_seconds()
                remaining = math.ceil(delta)
                expired = delta <= 0
        except (TypeError, ValueError, OverflowError):
            expires_at = None
    return {
        "last_heartbeat_at": last,
        "lease_seconds": seconds,
        "expires_at": expires_at,
        "remaining_seconds": remaining,
        "expired": expired,
    }


def resolve_json_file(raw: str, label: str) -> str:
    if not raw.startswith("@"):
        return raw
    try:
        contents = Path(raw[1:]).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise HubError("input.invalid", tr("err.input.read_at", label=label, exc=exc)) from exc
    if contents.startswith("@"):
        raise HubError("input.invalid", tr("err.input.json_object", label=label))
    return contents


def read_json_argument(raw: str, label: str, limit: int = MAX_CONTRACT_BYTES) -> dict[str, Any]:
    raw = resolve_json_file(raw, label)
    if len(raw.encode("utf-8")) > limit:
        raise HubError("contract.budget", tr("err.input.budget", label=label, limit=limit))
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise HubError("input.invalid", tr("err.input.json_or_at", label=label, exc=exc)) from exc
    if not isinstance(value, dict):
        raise HubError("input.invalid", tr("err.input.json_object", label=label))
    return value


def expand_at_files(argv: list[str], *, allow_files: bool = True) -> list[str]:
    if not argv:
        return []
    command = split_command(argv)
    return argv[:len(argv) - len(command)] + expand_command_files(command, allow_files=allow_files)


def expand_command_files(argv: list[str], *, allow_files: bool = True) -> list[str]:
    command_length = 2 if argv[0] == "chain" else 1
    command = " ".join(argv[:command_length])
    option = JSON_OPTIONS.get(command)
    if option is None:
        return argv
    options = (option, "--brief") if command == "chain post" else (option,)
    # The CLI has already validated abbreviations and option values. Like argparse,
    # take the last occurrence of the option before the positional delimiter.
    spans: list[tuple[int, int]] = []
    raw = ""
    for index, argument in enumerate(argv[command_length:], start=command_length):
        if argument == "--":
            break
        flag, equals, value = argument.partition("=")
        matching = [candidate for candidate in options if candidate.startswith(flag)]
        if len(flag) <= 2 or not flag.startswith("--") or len(matching) != 1:
            continue
        end = index + (1 if equals else 2)
        if end <= len(argv):
            option = matching[0]
            spans.append((index, end))
            raw = value if equals else argv[index + 1]
    if not spans:
        return argv
    if not allow_files and raw.startswith("@"):
        raise HubError("input.invalid", tr("err.input.rpc_shape"))
    raw = resolve_json_file(raw, option)
    expanded = argv.copy()
    for start, end in reversed(spans):
        expanded[start:end] = [f"{option}={raw}"] if start == spans[-1][0] else []
    return expanded


def identity(config: dict[str, Any], agent: str, device: str, action: str) -> dict[str, Any]:
    info = config["agents"].get(agent)
    if not info or not info.get("enabled", True):
        raise HubError("identity.unknown", tr("err.identity.unknown_agent", agent=agent))
    if device not in config["devices"]:
        raise HubError("identity.device", tr("err.identity.unknown_device", device=device))
    if device not in info.get("devices", []):
        raise HubError("identity.device", tr("err.identity.device_denied", agent=agent, device=device))
    roles = set(info.get("roles", []))
    allowed: set[str] = set().union(*(PERMISSIONS.get(role, set()) for role in roles))
    if action not in allowed:
        raise HubError(
            "identity.permission",
            tr("err.identity.permission", agent=agent, roles=sorted(roles), action=action),
        )
    return dict(info)


def require_session(config: dict[str, Any], row: sqlite3.Row, session: str | None, action: str) -> None:
    """Fence an executor action to the window that owns the claim."""
    bound = row["claim_session"]
    if bound:
        if session != bound:
            raise HubError(
                "task.session",
                tr(
                    "err.task.session_bound",
                    task_id=row["task_id"],
                    bound=bound,
                    session=session or "(unset)",
                    action=action,
                ),
                hint=tr("hint.session_use", bound=bound),
            )
        return
    if session_policy(config) == "required":
        executor = row["claimed_by"] or "<agent>"
        raise HubError(
            "task.session",
            tr("err.task.session_unbound", task_id=row["task_id"], executor=executor),
            hint=tr(
                "hint.session_bind",
                device=row["active_device"] or "<device>",
                agent=executor,
                task_id=row["task_id"],
            ),
        )


def active_task_ids(conn: sqlite3.Connection, agent: str) -> list[str]:
    rows = conn.execute(
        "SELECT task_id FROM tasks WHERE claimed_by=? AND status='in_progress' "
        "ORDER BY priority, created_at, task_id",
        (agent,),
    ).fetchall()
    return [str(row["task_id"]) for row in rows]


def ensure_capacity(conn: sqlite3.Connection, config: dict[str, Any], agent: str) -> None:
    limit = task_limit(config, agent)
    active = active_task_ids(conn, agent)
    if limit is not None and len(active) >= limit:
        raise HubError("task.capacity", tr("err.task.capacity", agent=agent, limit=limit))


def required_text(value: dict[str, Any], field: str, max_length: int = 4000) -> str:
    result = value.get(field)
    if not isinstance(result, str) or not result.strip():
        raise HubError("contract.invalid", tr("err.contract.required_text", field=field))
    result = result.strip()
    if len(result) > max_length:
        raise HubError("contract.invalid", tr("err.contract.text_len", field=field, max_length=max_length))
    return result


def required_list(value: dict[str, Any], field: str) -> list[str]:
    result = value.get(field)
    if not isinstance(result, list) or not result:
        raise HubError("contract.invalid", tr("err.contract.required_list", field=field))
    if len(result) > 20 or any(not isinstance(item, str) or not item.strip() for item in result):
        raise HubError("contract.invalid", tr("err.contract.list_items", field=field))
    return result


def optional_string_list(value: dict[str, Any], field: str, max_length: int = 500) -> list[str]:
    result = value.get(field, [])
    if result is None:
        return []
    if not isinstance(result, list):
        raise HubError("contract.invalid", tr("err.contract.list_type", field=field))
    if len(result) > 20:
        raise HubError("contract.invalid", tr("err.contract.list_max", field=field))
    for item in result:
        if not isinstance(item, str) or not item.strip():
            raise HubError("contract.invalid", tr("err.contract.list_item_str", field=field))
        if len(item) > max_length:
            raise HubError("contract.invalid", tr("err.contract.list_item_len", field=field, max_length=max_length))
    return result


def validate_checkpoint_fields(progress: dict[str, Any]) -> tuple[str, str, list[str]]:
    summary = required_text(progress, "summary", 1200)
    next_step = required_text(progress, "next_step", 1200)
    evidence = progress.get("evidence", [])
    if not isinstance(evidence, list) or len(evidence) > 20 or any(
        not isinstance(item, str) or not item.strip() for item in evidence
    ):
        raise HubError("contract.invalid", tr("err.contract.checkpoint_evidence"))
    return summary, next_step, evidence


def validate_submission_fields(result: dict[str, Any], *, compact: bool = False) -> tuple[str, str]:
    outcome = required_text(result, "outcome")
    if outcome not in {"completed", "blocked"}:
        raise HubError("contract.invalid", tr("err.contract.outcome"))
    required_text(result, "summary")
    if "gates" in result:
        raise HubError("contract.invalid", tr("err.contract.no_client_gates"))
    if "diff_stats" in result:
        raise HubError("contract.invalid", tr("err.contract.no_client_diff_stats"))
    commit = ""
    if outcome == "completed":
        for field in ("evidence", "tests"):
            if not compact or field in result:
                required_list(result, field)
        if not compact or "commit" in result:
            commit = required_text(result, "commit", 80)
            git_ops.validate_revision(commit, "result.commit")
    else:
        required_text(result, "blocker")
        required_text(result, "decision_needed")
    raw_gates = result.get("gate_results")
    if raw_gates is not None and (not isinstance(raw_gates, dict) or not all(finite_number(value) for value in raw_gates.values())):
        raise HubError("contract.invalid", tr("err.schema.gate_values"))
    return outcome, commit


def finite_number(value: Any) -> bool:
    if type(value) is int:
        return True
    return type(value) is float and math.isfinite(value)


def validate_depends_on(spec: dict[str, Any], task_id: str) -> list[str]:
    raw = spec.get("depends_on", [])
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HubError("contract.invalid", tr("err.contract.depends_type"))
    if len(raw) > 20:
        raise HubError("contract.invalid", tr("err.contract.depends_max"))
    result: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip() or len(item) > 120:
            raise HubError("contract.invalid", tr("err.contract.depends_item", index=index))
        item = item.strip()
        if item == task_id:
            raise HubError("contract.invalid", tr("err.contract.depends_self"))
        if item in result:
            raise HubError("contract.invalid", tr("err.contract.depends_dup", item=item))
        result.append(item)
    return result


def validate_gates(spec: dict[str, Any]) -> list[dict[str, Any]]:
    raw = spec.get("gates", [])
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HubError("contract.invalid", tr("err.contract.gates_type"))
    if len(raw) > 20:
        raise HubError("contract.invalid", tr("err.contract.gates_max"))
    gates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HubError("contract.invalid", tr("err.contract.gates_item_obj", index=index))
        unknown = sorted(set(item) - {"id", "metric", "operator", "threshold", "source"})
        if unknown:
            raise HubError("contract.invalid", tr("err.contract.gates_unknown", index=index, unknown=unknown))
        gate_id = item.get("id")
        if not isinstance(gate_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", gate_id):
            raise HubError("contract.invalid", tr("err.contract.gates_id", index=index))
        if gate_id in seen:
            raise HubError("contract.invalid", tr("err.contract.gates_dup", gate_id=gate_id))
        seen.add(gate_id)
        metric = item.get("metric")
        if not isinstance(metric, str) or not metric.strip() or len(metric) > 200:
            raise HubError("contract.invalid", tr("err.contract.gates_metric", gate_id=gate_id))
        operator_value = item.get("operator")
        if not isinstance(operator_value, str) or operator_value not in GATE_OPERATORS:
            raise HubError("contract.invalid", tr("err.contract.gates_op", gate_id=gate_id, ops=sorted(GATE_OPERATORS)))
        threshold = item.get("threshold")
        if not finite_number(threshold):
            raise HubError("contract.invalid", tr("err.contract.gates_threshold", gate_id=gate_id))
        source = item.get("source")
        if source is not None and (not isinstance(source, str) or len(source) > 500):
            raise HubError("contract.invalid", tr("err.contract.gates_source", gate_id=gate_id))
        gate: dict[str, Any] = {
            "id": gate_id,
            "metric": metric.strip(),
            "operator": operator_value,
            "threshold": threshold,
        }
        if source is not None:
            gate["source"] = source
        gates.append(gate)
    return gates


def validate_artifacts(spec: dict[str, Any]) -> list[str]:
    raw = spec.get("artifacts", [])
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HubError("contract.invalid", tr("err.contract.artifacts_type"))
    if len(raw) > 20:
        raise HubError("contract.invalid", tr("err.contract.artifacts_max"))
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item or len(item) > 500:
            raise HubError("contract.invalid", tr("err.contract.artifacts_item", index=index))
        if "\\" in item or item.startswith("/") or re.match(r"^[A-Za-z]:", item):
            raise HubError("contract.invalid", tr("err.contract.artifacts_rel", index=index, item=item))
        if any(char in item for char in "*?["):
            raise HubError("contract.invalid", tr("err.contract.artifacts_glob", index=index, item=item))
        pure = PurePosixPath(item)
        if pure.is_absolute() or not pure.parts or any(part == ".." for part in pure.parts):
            raise HubError("contract.invalid", tr("err.contract.artifacts_dotdot", index=index, item=item))
        normalized = pure.as_posix()
        if normalized in seen:
            raise HubError("contract.invalid", tr("err.contract.artifacts_dup", normalized=normalized))
        seen.add(normalized)
        result.append(normalized)
    return result


def task_contract(row: sqlite3.Row) -> dict[str, Any]:
    contract = db.load_state_json(row["contract_json"], f"tasks[{row['task_id']}].contract")
    if not isinstance(contract, dict):
        raise HubError("state.corrupt", tr("err.state.corrupt", label=f"tasks[{row['task_id']}].contract", exc="not object"))
    return contract


def dependency_state(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    dependencies = task_contract(row).get("depends_on", [])
    if not isinstance(dependencies, list):
        raise HubError("state.corrupt", tr("err.state.corrupt", label=f"tasks[{row['task_id']}].depends_on", exc="not array"))
    items: list[dict[str, Any]] = []
    unmet: list[dict[str, Any]] = []
    step = db.chain_step(conn, row["task_id"]) if dependencies else None
    for task_id in dependencies:
        dependency = conn.execute(
            "SELECT tasks.status, s.chain_id, s.position, s.submission_id "
            "FROM tasks LEFT JOIN task_chain_steps s USING(task_id) WHERE tasks.task_id=?", (task_id,)
        ).fetchone()
        item = {"task_id": task_id, "status": dependency["status"] if dependency else "missing"}
        items.append(item)
        checked_predecessor = (
            step is not None and dependency is not None and dependency["status"] == "review"
            and dependency["chain_id"] == step["chain_id"] and dependency["position"] == step["position"] - 1
            and dependency["submission_id"] is not None
        )
        if item["status"] != "closed" and not checked_predecessor:
            unmet.append(item)
    return {"satisfied": not unmet, "items": items, "unmet": unmet}


def ready_task_candidates(
    conn: sqlite3.Connection, agent: str
) -> Iterator[tuple[sqlite3.Row, dict[str, Any]]]:
    rows = conn.execute(
        "SELECT * FROM tasks WHERE assignee=? AND status='ready' AND claimed_by IS NULL "
        "ORDER BY priority,created_at,task_id",
        (agent,),
    )
    for row in rows:
        yield row, dependency_state(conn, row)


def dependency_closure(conn: sqlite3.Connection, task_ids: list[str]) -> set[str]:
    """Every task reachable through depends_on, including the starting IDs."""
    seen: set[str] = set()
    pending = list(task_ids)
    while pending:
        task_id = pending.pop()
        if task_id in seen:
            continue
        seen.add(task_id)
        row = conn.execute("SELECT contract_json FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row:
            contract = db.load_state_json(row["contract_json"], f"tasks[{task_id}].contract")
            dependencies = contract.get("depends_on", []) if isinstance(contract, dict) else []
            if isinstance(dependencies, list):
                pending.extend(item for item in dependencies if isinstance(item, str))
    return seen


def dependency_freshness(
    conn: sqlite3.Connection, config: dict[str, Any], row: sqlite3.Row, state: dict[str, Any]
) -> list[dict[str, Any]]:
    """Report closed dependencies whose merge commit is not contained in the task base."""
    if not state["items"] or db.chain_step(conn, row["task_id"]) is not None:
        return []
    stale: list[dict[str, Any]] = []
    for item in state["items"]:
        if item["status"] != "closed":
            continue
        event = conn.execute(
            "SELECT detail_json FROM events WHERE entity_id=? AND action='task.close' "
            "ORDER BY event_id DESC LIMIT 1",
            (item["task_id"],),
        ).fetchone()
        if not event:
            continue
        detail = db.load_state_json(event["detail_json"], f"events[{item['task_id']}].close.detail")
        merge_commit = detail.get("merge_commit") if isinstance(detail, dict) else None
        if not isinstance(merge_commit, str) or not merge_commit:
            continue
        if not git_ops.git_ok(config, "merge-base", "--is-ancestor", merge_commit, row["base_commit"]):
            stale.append({"task_id": item["task_id"], "merge_commit": merge_commit})
    return stale


def claim_dependency_issue(
    conn: sqlite3.Connection, config: dict[str, Any], row: sqlite3.Row, state: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]] | None:
    if state["unmet"]:
        return "dependency.unmet", state["unmet"]
    stale = dependency_freshness(conn, config, row, state)
    if stale:
        return "dependency.stale_base", stale
    return None


def dependents_of(conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT task_id,status,contract_json FROM tasks "
        "WHERE status NOT IN ('closed','cancelled') AND task_id != ?",
        (task_id,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        contract = db.load_state_json(row["contract_json"], f"tasks[{row['task_id']}].contract")
        dependencies = contract.get("depends_on", []) if isinstance(contract, dict) else []
        if isinstance(dependencies, list) and task_id in dependencies:
            result.append({"task_id": row["task_id"], "status": row["status"]})
    return result


def evaluate_gates(gates: list[dict[str, Any]], results: Any, require_all: bool) -> list[dict[str, Any]]:
    if not gates:
        if results:
            raise HubError("contract.invalid", tr("err.contract.unexpected_gates"))
        return []
    if results is None:
        if require_all:
            raise HubError("contract.invalid", tr("err.contract.missing_gate_results"))
        return []
    if not isinstance(results, dict):
        raise HubError("contract.invalid", tr("err.contract.gate_results_obj"))
    declared = {gate["id"]: gate for gate in gates}
    unknown = sorted(set(results) - set(declared))
    if unknown:
        raise HubError("contract.invalid", tr("err.contract.gate_results_unknown", unknown=unknown))
    missing = sorted(set(declared) - set(results))
    if require_all and missing:
        raise HubError("contract.invalid", tr("err.contract.gate_results_missing", missing=missing))
    evaluated: list[dict[str, Any]] = []
    for gate in gates:
        if gate["id"] not in results:
            continue
        value = results[gate["id"]]
        if not finite_number(value):
            raise HubError("contract.invalid", tr("err.contract.gate_results_num", gate_id=gate["id"]))
        evaluated.append({
            **gate,
            "value": value,
            "passed": bool(GATE_COMPARE[gate["operator"]](value, gate["threshold"])),
        })
    return evaluated


def verify_artifacts(config: dict[str, Any], artifacts: list[str], label: str) -> None:
    if not artifacts:
        return
    root_value = config.get("execution", {}).get("artifact_root")
    if not root_value:
        raise HubError("artifact.missing", tr("err.artifact.no_root", label=label))
    root = Path(str(root_value)).expanduser().resolve()
    missing: list[str] = []
    escaped: list[str] = []
    for relative in artifacts:
        candidate = (root / relative).resolve()
        if not candidate.is_relative_to(root):
            escaped.append(relative)
        elif not candidate.exists():
            missing.append(relative)
    if escaped or missing:
        parts = []
        if missing:
            parts.append(f"missing={missing}")
        if escaped:
            parts.append(f"escaped={escaped}")
        raise HubError(
            "artifact.missing",
            tr("err.artifact.failed", label=label, root=root, parts="; ".join(parts)),
        )


def validate_task_contract(config: dict[str, Any], raw: str) -> dict[str, Any]:
    return validate_contract_fields(read_json_argument(raw, "task_contract", max_contract_bytes(config)), config)


def validate_contract_fields(spec: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
    unknown = sorted(set(spec) - CONTRACT_FIELDS)
    if unknown:
        raise HubError("contract.invalid", tr("err.contract.unknown_fields", unknown=unknown))
    task_id = required_text(spec, "id", 120)
    chain_id = spec.get("chain_id", "")
    if not isinstance(chain_id, str):
        raise HubError("contract.invalid", tr("err.contract.chain_str"))
    title = required_text(spec, "title", 200)
    objective = required_text(spec, "objective")
    assignee = required_text(spec, "assignee", 80)
    if config is not None:
        assignee_info = config["agents"].get(assignee, {})
        if not has_executor_role(assignee_info) or not assignee_info.get("enabled", True):
            raise HubError("contract.invalid", tr("err.contract.assignee_exec", assignee=assignee))
    decision_key = required_text(spec, "decision_key", 160)
    base_commit = required_text(spec, "base_commit", 80)
    git_ops.validate_revision(base_commit, "base_commit")
    instructions = required_list(spec, "instructions")
    acceptance = required_list(spec, "acceptance")
    allowed_paths = required_list(spec, "allowed_paths")
    forbidden_paths = optional_string_list(spec, "forbidden_paths")
    depends_on = validate_depends_on(spec, task_id)
    gates = validate_gates(spec)
    artifacts = validate_artifacts(spec)
    if artifacts and config is not None and not config.get("execution", {}).get("artifact_root"):
        raise HubError("contract.invalid", tr("err.contract.artifacts_no_root"))
    allow_path_overlap = spec.get("allow_path_overlap", False)
    if not isinstance(allow_path_overlap, bool):
        raise HubError("contract.invalid", tr("err.contract.overlap_bool"))
    priority = spec.get("priority", 50)
    if type(priority) is not int or not 1 <= priority <= 99:
        raise HubError("contract.invalid", tr("err.contract.priority_range"))
    naming = config.get("task_naming", {}) if config is not None else {}
    if naming:
        if not re.fullmatch(naming["task_pattern"], task_id):
            raise HubError(
                "contract.invalid",
                tr("err.contract.task_pattern", pattern=naming["task_pattern"], task_id=task_id),
            )
        if not chain_id:
            raise HubError("contract.invalid", tr("err.contract.chain_required"))
        if not re.fullmatch(naming["chain_pattern"], chain_id):
            raise HubError(
                "contract.invalid",
                tr("err.contract.chain_pattern", pattern=naming["chain_pattern"], chain_id=chain_id),
            )
    elif config is not None and not re.fullmatch(r"[A-Za-z0-9._-]+", task_id):
        raise HubError("contract.invalid", tr("err.contract.task_id_chars"))
    contract = {
        "id": task_id,
        "title": title,
        "objective": objective,
        "assignee": assignee,
        "decision_key": decision_key,
        "base_commit": base_commit,
        "instructions": instructions,
        "acceptance": acceptance,
        "allowed_paths": allowed_paths,
        "forbidden_paths": forbidden_paths,
        "depends_on": depends_on,
        "gates": gates,
        "artifacts": artifacts,
        "allow_path_overlap": allow_path_overlap,
        "priority": priority,
        "chain_id": chain_id,
    }
    if config is None:
        return contract
    limit = max_contract_bytes(config)
    if len(db.json_dump(contract).encode("utf-8")) > limit:
        raise HubError("contract.budget", tr("err.contract.budget", limit=limit))
    branch = f"agenthub/{task_id}"
    worktree_path = git_ops.task_worktree_path(config, task_id)
    return contract | {"branch": branch, "worktree_path": worktree_path}


def check_task_constraints(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    spec: dict[str, Any],
    replacing: str | None = None,
    *,
    pending: list[dict[str, Any]] | None = None,
    queued: bool = False,
    pending_decision: str | None = None,
) -> list[dict[str, Any]]:
    task_id, chain_id = spec["id"], spec["chain_id"]
    pending = pending or []
    pending_ids = [other["id"] for other in pending]
    if task_id in pending_ids or conn.execute("SELECT 1 FROM tasks WHERE task_id=?", (task_id,)).fetchone():
        raise HubError("contract.invalid", tr("err.contract.dup_task_id", task_id=task_id))
    naming = config.get("task_naming", {})
    if naming:
        conflict = conn.execute(
            "SELECT 1 FROM tasks WHERE chain_id=? AND status NOT IN ('closed','cancelled') AND task_id != ?",
            (chain_id, replacing or ""),
        ).fetchone()
        if conflict or any(other["chain_id"] == chain_id for other in pending):
            raise HubError("contract.invalid", tr("err.contract.dup_chain", chain_id=chain_id))
        match = re.fullmatch(naming["task_pattern"], task_id)
        if not match or "seq" not in match.groupdict():
            raise HubError("contract.invalid", tr("err.contract.missing_seq", task_id=task_id))
        try:
            candidate = int(match.group("seq"))
        except (TypeError, ValueError) as exc:
            raise HubError("contract.invalid", tr("err.contract.non_numeric_seq", task_id=task_id)) from exc
        existing_seqs = task_sequences(conn, naming["task_pattern"], pending_ids)
        digits = int(naming["seq_digits"])
        if candidate in existing_seqs:
            raise HubError("contract.invalid", tr("err.contract.seq_used", seq=f"{candidate:0{digits}d}"))
        expected = max(existing_seqs) + 1 if existing_seqs else 1
        if candidate != expected:
            raise HubError(
                "contract.invalid",
                tr(
                    "err.contract.seq_expected",
                    expected=f"{expected:0{digits}d}",
                    candidate=f"{candidate:0{digits}d}",
                ),
            )
    if spec["decision_key"] != pending_decision and not conn.execute(
        "SELECT 1 FROM decisions WHERE decision_key=?", (spec["decision_key"],)
    ).fetchone():
        raise HubError(
            "contract.invalid",
            tr("err.contract.missing_decision", decision_key=spec["decision_key"]),
        )
    if replacing and replacing in spec["depends_on"]:
        raise HubError("contract.invalid", tr("err.contract.supersede_self_dep", replacing=replacing))
    for dependency in spec["depends_on"]:
        if dependency in pending_ids:
            continue
        row = conn.execute("SELECT status FROM tasks WHERE task_id=?", (dependency,)).fetchone()
        if not row:
            raise HubError("dependency.unmet", tr("err.dep.missing", dependency=dependency))
        if row["status"] == "cancelled":
            raise HubError("dependency.unmet", tr("err.dep.cancelled", dependency=dependency))
    git_ops.git(config, "rev-parse", "--verify", f"{spec['base_commit']}^{{commit}}")
    if queued and not spec["allow_path_overlap"]:
        return []
    closure = dependency_closure(conn, spec["depends_on"])
    active = conn.execute(
        "SELECT task_id,chain_id,contract_json FROM tasks "
        "WHERE status NOT IN ('closed','cancelled') AND task_id != ?",
        (replacing or "",),
    ).fetchall()
    acknowledgements: list[dict[str, Any]] = []
    for other in active:
        if other["task_id"] in closure:
            continue
        if spec["chain_id"] and other["chain_id"] == spec["chain_id"]:
            continue
        other_contract = db.load_state_json(other["contract_json"], f"tasks[{other['task_id']}].contract")
        other_paths = other_contract.get("allowed_paths", []) if isinstance(other_contract, dict) else []
        overlaps = [
            {"path": left, "other_path": right}
            for left in spec["allowed_paths"]
            for right in other_paths
            if git_ops.path_patterns_overlap(left, right)
        ]
        if not overlaps:
            continue
        if not spec["allow_path_overlap"]:
            detail = ", ".join(f"{item['path']} <-> {item['other_path']}" for item in overlaps[:3])
            raise HubError(
                "path.overlap",
                tr("err.path.overlap", task_id=spec["id"], other_id=other["task_id"], detail=detail),
                hint=tr("hint.allow_overlap"),
            )
        acknowledgements.append({"task_id": other["task_id"], "overlaps": overlaps})
    return acknowledgements


def task_sequences(conn: sqlite3.Connection, pattern: str, pending: list[str] | None = None) -> set[int]:
    existing_ids = [row["task_id"] for row in conn.execute("SELECT task_id FROM tasks")]
    sequences = set()
    for task_id in existing_ids + (pending or []):
        match = re.fullmatch(pattern, task_id)
        if match and match.group("seq"):
            try:
                sequences.add(int(match.group("seq")))
            except ValueError:
                continue
    return sequences


def insert_task(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    agent: str,
    spec: dict[str, Any],
    stamp: str,
    supersedes: str | None = None,
    *,
    queued: bool = False,
) -> list[dict[str, Any]]:
    acknowledgements = check_task_constraints(conn, config, spec, replacing=supersedes, queued=queued)
    contract = {field: spec[field] for field in CONTRACT_FIELDS if field in spec}
    values = {
        "task_id": spec["id"],
        "title": spec["title"],
        "priority": spec["priority"],
        "assignee": spec["assignee"],
        "decision_key": spec["decision_key"],
        "base_commit": spec["base_commit"],
        "branch": spec["branch"],
        "worktree_path": spec["worktree_path"],
        "contract_json": db.json_dump(contract),
        "status": "ready",
        "created_by": agent,
        "created_at": stamp,
        "updated_at": stamp,
        "chain_id": spec["chain_id"],
        "supersedes": supersedes,
    }
    columns = ",".join(values)
    placeholders = ",".join("?" for _ in values)
    conn.execute(f"INSERT INTO tasks({columns}) VALUES({placeholders})", tuple(values.values()))
    return acknowledgements
