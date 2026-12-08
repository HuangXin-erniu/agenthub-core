"""JSON envelope, ACI compact serialization, and localized human-readable text rendering."""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any

from .errors import HubError
from .i18n import tr


@dataclass(frozen=True)
class RenderOptions:
    text_mode: bool = False
    compact: bool = False
    lang: str = "en"


def _task_text(task: dict[str, Any] | None, lang: str | None = None) -> str:
    if not task:
        return tr("text.no_task", lang)
    contract = task.get("contract", {}) if isinstance(task.get("contract"), dict) else {}
    lines = [
        f"[{task['status']}] {task['id']} {task['title']} (P{task['priority']}) "
        f"assignee={task['assignee']} claimed_by={task.get('claimed_by') or '-'}"
    ]
    if contract.get("objective"):
        lines.append(f"  objective: {contract['objective']}")
    if contract.get("acceptance"):
        lines.append("  acceptance: " + " | ".join(str(item) for item in contract["acceptance"]))
    if contract.get("allowed_paths"):
        lines.append("  allowed: " + ", ".join(str(item) for item in contract["allowed_paths"]))
    if task.get("active_device"):
        lines.append(f"  device: {task['active_device']} session={task.get('claim_session') or '-'}")
    if task.get("worktree_path"):
        lines.append(f"  worktree: {task['worktree_path']}")
    chain = task.get("chain")
    if isinstance(chain, dict):
        lines.append("  " + tr("text.chain_step", lang, chain_id=chain["id"], position=chain["position"]))
        previous = chain.get("previous")
        if previous:
            lines.append("  " + tr("text.chain_previous", lang, task_id=previous["task_id"], commit=previous["commit"]))
            if previous.get("summary"):
                lines.append(f"  {previous['summary']}")
    checkpoint = task.get("checkpoint")
    if isinstance(checkpoint, dict):
        lines.append(f"  checkpoint: {checkpoint['summary']}")
        lines.append(f"  next step: {checkpoint['next_step']}")
    return "\n".join(lines)


def render_text(command: str, data: dict[str, Any], *, lang: str | None = None) -> str:
    if command == "status":
        lines = [
            f"AgentHub {data['version']} | {data['project']} | {tr('text.active_tasks', lang)} {len(data['tasks'])}"
        ]
        for task in data["tasks"]:
            chain = f" chain={task['chain_id']}" if task.get("chain_id") else ""
            deps = f" deps={','.join(task['depends_on'])}" if task.get("depends_on") else ""
            unmet = task.get("dependency", {}).get("unmet", [])
            blocked = f" blocked_by={','.join(item['task_id'] for item in unmet)}" if unmet else ""
            ownership = ""
            if task["status"] == "in_progress":
                ownership = f" device={task.get('active_device') or '-'} session={task.get('claim_session') or '-'}"
            lines.append(
                f"- [{task['status']}] {task['id']} {task['title']} (P{task['priority']})"
                f"{chain}{deps}{blocked} -> {task.get('claimed_by') or tr('text.unclaimed', lang)}{ownership}"
            )
        for chain_item in data.get("chain_review_queue", []):
            lines.append(f"- [review] {chain_item['id']} {chain_item['title']} (#{chain_item['tail_submission_id']})")
        return "\n".join(lines)
    if command == "context":
        lines = [
            f"{data['project']} | {data['agent']} | role={data['role_mode']} | "
            f"device={data['device']} | session={data.get('session') or '-'}"
        ]
        if data.get("focus"):
            lines.append("focus:")
            lines.append(_task_text(data["focus"], lang))
        counts = data.get("counts", {})
        lines.append("counts: " + " ".join(f"{key}={value}" for key, value in counts.items()))
        queue = data.get("review_queue", [])
        if queue:
            lines.append("review_queue:")
            for item in queue:
                mark = " self_review" if item.get("self_review") else ""
                lines.append(f"- [{item['status']}] {item['id']} {item['title']}{mark}")
        if data.get("chain_review_queue"):
            lines.append(tr("text.chain_review_queue", lang))
            for item in data["chain_review_queue"]:
                lines.append(f"- {item['id']} {item['title']} (#{item['tail_submission_id']})")
        if data.get("decisions"):
            lines.append("decisions:")
            for item in data["decisions"]:
                lines.append(f"- {item['decision_key']}: {item['summary']}")
        return "\n".join(lines)
    if command == "start":
        current = data.get("task")
        if current:
            location = current.get("worktree_path") or current.get("repository")
            lines = [f"{current['id']} {current['goal']}", str(location)]
            if data["status"] == "planning":
                lines.append(tr("text.work.planning", lang))
            return "\n".join(lines + [tr("text.work.next_action", lang) + " " + " ".join(data["next_action"])])
        if data["status"] == "waiting":
            return "\n".join(
                [tr("text.work.waiting", lang)] +
                [f"- {item['task_id']} {item['reason']}" for item in data.get("blocked", [])]
            )
        return tr("text.no_task", lang)
    if command in {"next", "claim"}:
        lines = [_task_text(data.get("task"), lang)]
        if data.get("concurrency"):
            lines.append(
                f"concurrency: active={data['concurrency']['active']} limit={data['concurrency']['limit']}"
            )
        if data.get("excluded"):
            lines.append("excluded: " + ", ".join(item["task_id"] for item in data["excluded"]))
        if data.get("blocked_reason"):
            lines.append(str(data["blocked_reason"]))
        return "\n".join(lines)
    if command == "show":
        lines = [_task_text(data["task"], lang)]
        lines.append(f"submissions: {len(data.get('submissions', []))}")
        for item in data.get("submissions", []):
            lines.append(f"- #{item['submission_id']} {item['outcome']} by {item['agent']} at {item['created_at']}")
        return "\n".join(lines)
    if command == "post":
        action = tr("text.preview_ok", lang) if data.get("dry_run") else tr("text.posted", lang)
        lines = [f"{action} {data['id']}"]
        lines.extend(f"warning: {item['message']}" for item in data.get("warnings", []))
        return "\n".join(lines)
    if command == "release":
        return f"{tr('text.released', lang)} {data['task_id']} -> ready"
    if command == "handoff":
        handoff_text = (
            f"{tr('text.handed_off', lang)} {data['task_id']}: {data['from_device']} -> {data['to_device']} "
            f"session={data['session'] or '-'}"
        )
        if data.get("work"):
            handoff_text += f" work={data['work']}"
        return handoff_text
    if command == "checkpoint":
        return f"{tr('text.checkpoint_saved', lang)} {data['task_id']} generation={data['generation']}"
    if command == "heartbeat":
        lease = data.get("lease", {})
        return (
            f"heartbeat {data['task_id']} session={data['session']} "
            f"expires_at={lease.get('expires_at') or '-'} expired={lease.get('expired')}"
        )
    if command == "submit":
        lines = [f"{tr('text.submitted', lang)} {data['task_id']} -> {data['status']} submission={data['submission_id']}"]
        continuation = data.get("chain")
        if continuation:
            if continuation["next_task_id"]:
                lines.append(tr("text.chain_next", lang, task_id=continuation["next_task_id"], agent=continuation["next_assignee"]))
            else:
                lines.append(tr("text.chain_wait", lang, chain_id=continuation["id"], status=continuation["status"]))
        return "\n".join(lines)
    if command == "chain":
        if "steps" in data and "dry_run" in data:
            action = tr("text.preview_ok", lang) if data["dry_run"] else tr("text.posted", lang)
            lines = [f"{action} {data['id']} | " + " -> ".join(data["steps"])]
        elif isinstance(data.get("chain"), dict):
            chain_data = data["chain"]
            lines = [
                f"[{chain_data['status']}] {chain_data['id']} {chain_data['title']}",
                f"{chain_data['base_commit']}..{chain_data['head']} submission={chain_data['tail_submission_id'] or '-'}",
            ]
            for step in chain_data["steps"]:
                lines.append(f"- [{step['status']}] {step['id']} {step['title']} ({step['assignee']})")
                result = step.get("result") or {}
                if result.get("summary"):
                    lines.append(f"  {result['summary']}")
                if result.get("evidence"):
                    lines.append("  " + tr("text.chain_evidence", lang) + " " + " | ".join(result["evidence"]))
                if result.get("tests"):
                    lines.append("  " + tr("text.chain_tests", lang) + " " + " | ".join(result["tests"]))
        else:
            lines = [tr("text.chain_wait", lang, chain_id=data["id"], status=data["status"])]
            if data.get("next_task_id"):
                lines.append(tr("text.chain_next", lang, task_id=data["next_task_id"], agent=data["next_assignee"]))
        lines.extend(f"warning: {item['message']}" for item in data.get("warnings", []))
        return "\n".join(lines)
    if command == "review":
        return f"{tr('text.reviewed', lang)} {data['task_id']} -> {data['status']}"
    if command == "close":
        lines = [
            f"{tr('text.closed', lang)} {data['task_id']}; "
            f"{tr('text.target', lang)} {data['target_branch']}@{data['merge_commit']} ({data.get('merge_strategy', 'ancestor')})"
        ]
        lines.extend(f"warning: {item['message']}" for item in data.get("warnings", []))
        return "\n".join(lines)
    if command == "cancel":
        lines = [f"{tr('text.cancelled', lang)} {data['task_id']}"]
        lines.extend(f"warning: {item['message']}" for item in data.get("warnings", []))
        return "\n".join(lines)
    if command == "supersede":
        lines = [f"{tr('text.superseded', lang)} {data['old_task']} -> {data['new_task']}"]
        lines.extend(f"warning: {item['message']}" for item in data.get("warnings", []))
        return "\n".join(lines)
    if command == "prune":
        lines = [
            f"prune applied={data['applied']} removed={data['removed']} skipped={data['skipped']}"
        ]
        for item in data.get("candidates", []):
            lines.append(
                f"- {item['action']} {item['path']}" + (f" ({item['reason']})" if item.get("reason") else "")
            )
        return "\n".join(lines)
    if command == "decision":
        return f"{tr('text.decided', lang)} {data['key']}"
    if command == "audit":
        return "\n".join(
            f"- {item['occurred_at']} {item['action']} {item['entity_id']} by {item['agent_id']}"
            for item in data.get("events", [])
        )
    if command == "schema":
        if "schemas" in data:
            return "\n".join(f"- {item['name']}: {item['title']} ({item['file']})" for item in data["schemas"])
        if "valid" in data:
            return f"schema {data['schema']} valid={data['valid']}"
        return json.dumps(data.get("schema", data), ensure_ascii=False, indent=2)
    if command == "doctor":
        summary = data["summary"]
        lines = [
            f"doctor {data['project']} ok={data['ok']} "
            f"pass={summary['pass']} warn={summary['warn']} fail={summary['fail']}"
        ]
        for item in data.get("checks", []):
            line = f"- [{item['status']}] {item['id']}: {item['message']}"
            if item.get("remediation"):
                line += f" | fix: {item['remediation']}"
            lines.append(line)
        return "\n".join(lines)
    if command == "init-project":
        lines = [f"init-project {data['project_id']} mode={data['mode']} dir={data['directory']} dry_run={data['dry_run']}"]
        lines.extend(f"- {path}" for path in data.get("files", []))
        return "\n".join(lines)
    return json.dumps(data, ensure_ascii=False, indent=2)


def _dump_json(payload: Any, compact: bool) -> str:
    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def emit_success(command: str, data: dict[str, Any], options: RenderOptions) -> None:
    if command == "schema" and data.pop("_raw_schema", False):
        print(_dump_json(data["schema"], options.compact))
        return
    if options.text_mode:
        print(render_text(command, data, lang=options.lang))
        return
    print(_dump_json({"ok": True, "data": data}, options.compact))


def emit_error(error: HubError, options: RenderOptions) -> None:
    if options.text_mode:
        print(f"[AgentHub] {error.code}: {error.message}", file=sys.stderr)
        if error.hint:
            print(f"Hint: {error.hint}", file=sys.stderr)
        return
    err_obj: dict[str, Any] = {"code": error.code, "message": error.message}
    if error.hint:
        err_obj["hint"] = error.hint
    if error.details:
        err_obj["details"] = error.details
    print(_dump_json({"ok": False, "error": err_obj}, options.compact), file=sys.stderr)
