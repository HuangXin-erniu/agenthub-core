"""Command-line interface parser, command dispatch, and entrypoint."""
from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from . import briefs, chains, contracts, db, lifecycle, queries, render, rpc, tooling, work
from . import config as config_mod
from .arguments import JSON_OPTIONS, add_global_options
from .constants import (
    MAX_WAIT_SECONDS,
    MERGE_STRATEGIES,
    PERMISSIONS,
    PUBLIC_COMMANDS,
    SCHEMA_VERSION,
    SUPPORTED_LANGS,
    VERSION,
    VIEW_MODES,
)
from .errors import HubError
from .i18n import reset_lang, resolve_lang, set_lang, tr

_LAST_OPTIONS = render.RenderOptions()


def _configure_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description=f"AgentHub v{VERSION}")
    add_global_options(value)
    value.add_argument("--version", action="version", version=f"AgentHub {VERSION}")
    subs = value.add_subparsers(
        dest="command", required=True, metavar="{" + ",".join(PUBLIC_COMMANDS) + "}"
    )

    status = subs.add_parser("status")
    status.add_argument("agent", nargs="?")
    status.add_argument("--all", action="store_true")
    status.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    status_filter = status.add_mutually_exclusive_group()
    status_filter.add_argument("--mine", action="store_true")
    status_filter.add_argument("--assignee")
    status.add_argument("--decision")
    status.add_argument("--view", choices=list(VIEW_MODES), default="full")

    context = subs.add_parser("context")
    context.add_argument("agent")
    context.add_argument("--view", choices=list(VIEW_MODES), default="full")

    next_task = subs.add_parser("next")
    next_task.add_argument("agent")
    next_task.add_argument("--available", action="store_true")
    next_task.add_argument("--wait", type=int, metavar="SECONDS")

    start = subs.add_parser("start")
    start.add_argument("task_id", nargs="?")
    start.add_argument("--work")
    start.add_argument("--path", action="append", dest="paths")
    start.add_argument("--wait", type=int, metavar="SECONDS")

    show = subs.add_parser("show")
    show.add_argument("agent", nargs="?")
    show.add_argument("task_id", nargs="?")
    show.add_argument("--task")
    show.add_argument("--submissions", type=int, default=3)
    show.add_argument("--view", choices=list(VIEW_MODES), default="full")

    post = subs.add_parser("post")
    post.add_argument("agent", nargs="?")
    post_input = post.add_mutually_exclusive_group(required=True)
    post_input.add_argument(JSON_OPTIONS["post"])
    post_input.add_argument("--goal")
    post.add_argument("--acceptance", action="append")
    post.add_argument("--path", action="append", dest="paths")
    post.add_argument("--assignee")
    post.add_argument("--target-branch")
    post.add_argument("--dry-run", action="store_true", help="validate the contract without publishing it")

    claim = subs.add_parser("claim")
    claim.add_argument("agent")
    claim.add_argument("task_id", nargs="?")
    claim.add_argument("--lease-minutes", type=int)

    release = subs.add_parser("release")
    release.add_argument("agent", nargs="?")
    release.add_argument("task_id", nargs="?")
    release.add_argument("--work")
    release.add_argument("--reason", required=True)
    release.add_argument("--if-expired", action="store_true")

    handoff = subs.add_parser("handoff")
    handoff.add_argument("agent", nargs="?")
    handoff.add_argument("task_id", nargs="?")
    handoff.add_argument("--work")
    handoff.add_argument("--to-device", required=True)
    handoff.add_argument("--to-session")
    handoff.add_argument("--note")
    handoff.add_argument("--summary")
    handoff.add_argument("--next-step")

    checkpoint = subs.add_parser("checkpoint")
    checkpoint.add_argument("agent")
    checkpoint.add_argument("task_id")
    checkpoint.add_argument(JSON_OPTIONS["checkpoint"], required=True)

    heartbeat = subs.add_parser("heartbeat")
    heartbeat.add_argument("agent")
    heartbeat.add_argument("task_id")
    heartbeat.add_argument("--lease-minutes", type=int)
    heartbeat.add_argument("--note", default="")

    submit = subs.add_parser("submit")
    submit.add_argument("agent", nargs="?")
    submit.add_argument("task_id", nargs="?")
    submit.add_argument("--work")
    submit.add_argument(JSON_OPTIONS["submit"])
    submit.add_argument("--summary")
    submit.add_argument("--test", action="append")
    submit.add_argument("--evidence", action="append")
    submit.add_argument("--gate", action="append", metavar="ID=VALUE")
    submit.add_argument("--blocked")
    submit.add_argument("--decision-needed")

    review = subs.add_parser("review")
    review.add_argument("agent", nargs="?")
    review.add_argument("task_id", nargs="?")
    review_target = review.add_mutually_exclusive_group()
    review_target.add_argument("--task")
    review_target.add_argument("--chain")
    review.add_argument("--action", choices=["approve", "rework"], required=True)
    review.add_argument("--note")
    review.add_argument("--submission-id", type=int)
    review.add_argument(JSON_OPTIONS["review"])

    close = subs.add_parser("close")
    close.add_argument("agent", nargs="?")
    close.add_argument("task_id", nargs="?")
    close_target = close.add_mutually_exclusive_group()
    close_target.add_argument("--task")
    close_target.add_argument("--chain")
    close.add_argument("--merge-commit")
    close.add_argument("--target-branch")
    close.add_argument("--note")
    close.add_argument("--merge-strategy", choices=list(MERGE_STRATEGIES), default="ancestor")
    close.add_argument("--allow-diverged", action="store_true")

    cancel = subs.add_parser("cancel")
    cancel.add_argument("agent")
    cancel.add_argument("task_id")
    cancel.add_argument("--reason", required=True)

    chain = subs.add_parser("chain")
    chain_subs = chain.add_subparsers(dest="chain_action", required=True, metavar="{post,show,cancel}")
    chain_post = chain_subs.add_parser("post")
    chain_post.add_argument("agent", nargs="?")
    chain_input = chain_post.add_mutually_exclusive_group(required=True)
    chain_input.add_argument(JSON_OPTIONS["chain post"])
    chain_input.add_argument("--brief")
    chain_post.add_argument("--dry-run", action="store_true")
    chain_show = chain_subs.add_parser("show")
    chain_show.add_argument("agent")
    chain_show.add_argument("chain_id")
    chain_review = chain_subs.add_parser("review")
    chain_review.add_argument("agent")
    chain_review.add_argument("chain_id")
    chain_review.add_argument("--action", choices=["approve", "rework"], required=True)
    chain_review.add_argument("--submission-id", type=int, required=True)
    chain_review.add_argument("--note", required=True)
    chain_review.add_argument(JSON_OPTIONS["chain review"])
    chain_close = chain_subs.add_parser("close")
    chain_close.add_argument("agent")
    chain_close.add_argument("chain_id")
    chain_close.add_argument("--merge-commit")
    chain_close.add_argument("--merge-strategy", choices=list(MERGE_STRATEGIES), default="ancestor")
    chain_close.add_argument("--note", required=True)
    chain_cancel = chain_subs.add_parser("cancel")
    chain_cancel.add_argument("agent")
    chain_cancel.add_argument("chain_id")
    chain_cancel.add_argument("--reason", required=True)

    prune = subs.add_parser("prune")
    prune.add_argument("agent")
    prune.add_argument("--apply", action="store_true")

    supersede = subs.add_parser("supersede")
    supersede.add_argument("agent")
    supersede.add_argument("task_id")
    supersede.add_argument(JSON_OPTIONS["supersede"], required=True)
    supersede.add_argument("--reason", required=True)

    decision = subs.add_parser("decision")
    decision.add_argument("agent")
    decision.add_argument("--key", required=True)
    decision.add_argument("--summary", required=True)
    decision.add_argument("--rationale", required=True)

    audit = subs.add_parser("audit")
    audit.add_argument("agent")
    audit.add_argument("--limit", type=int, default=50)
    audit.add_argument("--entity")
    audit.add_argument("--action")

    schema_cmd = subs.add_parser("schema")
    schema_subs = schema_cmd.add_subparsers(dest="schema_action", required=True)
    schema_subs.add_parser("list")
    schema_show = schema_subs.add_parser("show")
    schema_show.add_argument("name")
    schema_show.add_argument("--raw", action="store_true")
    schema_val = schema_subs.add_parser("validate")
    schema_val.add_argument("name")
    schema_val.add_argument("--file", required=True)

    doctor = subs.add_parser("doctor")
    doctor.add_argument("agent", nargs="?")
    doctor.add_argument("--check-remote", action="store_true")

    init_project = subs.add_parser("init-project")
    init_project.add_argument("project_id")
    init_project.add_argument("--dir", required=True)
    init_project.add_argument("--mode", choices=["local", "remote"], default="local")
    init_project.add_argument("--repo")
    init_project.add_argument("--worktree-root")
    init_project.add_argument("--state")
    init_project.add_argument("--authority-host", default="authority")
    init_project.add_argument("--client-host", default="workstation")
    init_project.add_argument("--ssh-host")
    init_project.add_argument("--shell", choices=["posix_sh", "windows_cmd"])
    init_project.add_argument("--locale", choices=list(SUPPORTED_LANGS), default="en")
    init_project.add_argument("--force", action="store_true")
    init_project.add_argument("--dry-run", action="store_true")

    rpc_parser = subs.add_parser("rpc")
    rpc_parser.add_argument("payload")
    for action in list(getattr(subs, "_choices_actions", [])):
        if getattr(action, "dest", None) == "rpc":
            subs._choices_actions.remove(action)
    return value


def _wait_for_next(
    conn: sqlite3.Connection, config: dict[str, Any], agent: str, device: str, session: str | None, seconds: int,
) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    while True:
        with conn:
            conn.execute("BEGIN")
            result = queries.do_next(conn, config, agent, device, session, available=True)
        remaining = deadline - time.monotonic()
        if result["task"] is not None or result.get("session_required") or remaining <= 0:
            return result
        time.sleep(min(1, remaining))


def _actor(config: dict[str, Any], args: argparse.Namespace, action: str) -> str:
    selected = getattr(args, "agent", None) or args.default_agent
    if selected:
        return str(selected)
    if action in {"claim", "submit", "handoff", "release"}:
        return briefs.default_executor(config, None)
    eligible = [
        agent for agent, info in config["agents"].items()
        if info.get("enabled", True) and any(action in PERMISSIONS.get(role, ()) for role in info["roles"])
    ]
    if len(eligible) == 1:
        return str(eligible[0])
    raise HubError("input.invalid", tr("err.work.actor"))


def _task_id(args: argparse.Namespace) -> str:
    task_id = args.task_id or getattr(args, "task", None)
    if not task_id or (args.task_id and getattr(args, "task", None)):
        raise HubError("input.invalid", tr("err.work.task_selector"))
    return str(task_id)


def _submission(args: argparse.Namespace) -> str | dict[str, Any]:
    shortcuts = [args.summary, args.test, args.evidence, args.gate, args.blocked, args.decision_needed]
    if args.result is not None:
        if any(value is not None for value in shortcuts):
            raise HubError("input.invalid", tr("err.work.submit_input"))
        return str(args.result)
    result: dict[str, Any] = {"outcome": "completed", "summary": args.summary or tr("text.work.completed")}
    if args.blocked is not None:
        result = {"outcome": "blocked", "summary": args.summary or args.blocked, "blocker": args.blocked,
                  "decision_needed": args.decision_needed or tr("text.work.unblock")}
    elif args.decision_needed is not None:
        raise HubError("input.invalid", tr("err.work.submit_input"))
    if args.test is not None:
        result["tests"] = args.test
    if args.evidence is not None:
        result["evidence"] = args.evidence
    if args.gate:
        gates = {}
        for claim in args.gate:
            name, _, text = claim.partition("=")
            try:
                value = json.loads(text)
            except ValueError as exc:
                raise HubError("input.invalid", tr("err.work.gate")) from exc
            if not name or name in gates or not contracts.finite_number(value):
                raise HubError("input.invalid", tr("err.work.gate"))
            gates[name] = value
        result["gate_results"] = gates
    return result


def dispatch(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    args: argparse.Namespace,
    device: str,
    session: str | None,
) -> dict[str, Any]:
    if args.command == "status":
        return queries.do_status(
            conn, config, _actor(config, args, "status"), device, args.all, args.mine, args.assignee, args.decision, args.view
        )
    if args.command == "context":
        return queries.do_context(conn, config, args.agent, device, session, args.view)
    if args.command == "next":
        if args.wait is not None:
            return _wait_for_next(conn, config, args.agent, device, session, args.wait)
        return queries.do_next(conn, config, args.agent, device, session, args.available)
    if args.command == "start":
        return work.start(
            conn, config, _actor(config, args, "claim"), device, args.task_id, session, args.work, args.paths, args.wait,
        )
    if args.command == "show":
        return queries.do_show(conn, config, _actor(config, args, "show"), device,
                               _task_id(args), session, args.submissions, args.view)
    if args.command == "post":
        agent = _actor(config, args, "post")
        if args.spec is not None:
            if any(value is not None for value in (args.acceptance, args.paths, args.assignee, args.target_branch)):
                raise HubError("input.invalid", tr("err.work.post_input"))
            return lifecycle.do_post(conn, config, agent, device, args.spec, dry_run=args.dry_run)
        return briefs.do_post(conn, config, agent, device, {
            "goal": args.goal, "acceptance": args.acceptance, "assignee": args.assignee, "paths": args.paths,
        }, args.target_branch, dry_run=args.dry_run)
    if args.command == "claim":
        return lifecycle.do_claim(conn, config, args.agent, device, args.task_id, session, args.lease_minutes)
    if args.command == "release":
        agent = _actor(config, args, "release")
        if args.work is not None:
            if args.task_id or args.if_expired:
                raise HubError("input.invalid", tr("err.work.task_selector"))
            return work.release(conn, config, agent, device, args.work, session, args.reason)
        return lifecycle.do_release(conn, config, agent, device, _task_id(args), args.reason, session, args.if_expired)
    if args.command == "handoff":
        agent = _actor(config, args, "handoff")
        if args.work is not None:
            if args.task_id or args.to_session is not None or not args.summary or not args.next_step:
                raise HubError("input.invalid", tr("err.work.handoff_input"))
            return work.handoff(conn, config, agent, device, args.work, session, args.to_device, args.summary, args.next_step)
        return lifecycle.do_handoff(
            conn, config, agent, device, _task_id(args), args.to_device, args.note or "", session, args.to_session,
        )
    if args.command == "checkpoint":
        return lifecycle.do_checkpoint(conn, config, args.agent, device, args.task_id, args.progress, session)
    if args.command == "heartbeat":
        return lifecycle.do_heartbeat(conn, config, args.agent, device, args.task_id, session, args.lease_minutes, args.note)
    if args.command == "submit":
        agent = _actor(config, args, "submit")
        result = _submission(args)
        if args.work is not None:
            if args.task_id:
                raise HubError("input.invalid", tr("err.work.task_selector"))
            return work.submit(conn, config, agent, device, args.work, session, result)
        if not isinstance(result, str):
            raise HubError("input.invalid", tr("err.work.submit_input"))
        return lifecycle.do_submit(conn, config, agent, device, _task_id(args), result, session)
    if args.command == "review":
        agent = _actor(config, args, "review")
        explicit_target = args.task or args.chain
        if explicit_target is not None and (args.task_id or args.submission_id is None):
            raise HubError("input.invalid", tr("err.work.review_submission"))
        note = args.note
        if note is None and explicit_target and args.action == "approve":
            note = tr("text.work.approved", submission_id=args.submission_id)
        if args.chain:
            return chains.do_review(
                conn, config, agent, device, args.chain, args.action, args.submission_id, note or "", args.fix,
            )
        if args.fix is not None:
            raise HubError("input.invalid", tr("err.chain.fix"))
        return lifecycle.do_review(conn, config, agent, device, _task_id(args), args.action, note or "", args.submission_id)
    if args.command == "close":
        agent = _actor(config, args, "close")
        note = args.note if args.note is not None else tr("text.work.closed")
        if args.chain:
            if args.task_id or args.target_branch or args.allow_diverged:
                raise HubError("input.invalid", tr("err.work.task_selector"))
            return chains.do_close(conn, config, agent, device, args.chain, args.merge_commit, args.merge_strategy, note)
        return lifecycle.do_close(
            conn, config, agent, device, _task_id(args), args.merge_commit, args.target_branch,
            note, args.merge_strategy, args.allow_diverged,
        )
    if args.command == "cancel":
        return lifecycle.do_cancel(conn, config, args.agent, device, args.task_id, args.reason)
    if args.command == "chain":
        if args.chain_action == "post":
            return chains.do_post(
                conn, config, _actor(config, args, "post"), device, args.brief if args.brief is not None else args.spec,
                dry_run=args.dry_run, brief=args.brief is not None,
            )
        if args.chain_action == "show":
            return chains.do_show(conn, config, args.agent, device, args.chain_id)
        if args.chain_action == "review":
            return chains.do_review(
                conn, config, args.agent, device, args.chain_id, args.action, args.submission_id, args.note, args.fix,
            )
        if args.chain_action == "close":
            return chains.do_close(
                conn, config, args.agent, device, args.chain_id, args.merge_commit, args.merge_strategy, args.note,
            )
        return chains.do_cancel(conn, config, args.agent, device, args.chain_id, args.reason)
    if args.command == "prune":
        return lifecycle.do_prune(conn, config, args.agent, device, args.apply)
    if args.command == "supersede":
        return lifecycle.do_supersede(conn, config, args.agent, device, args.task_id, args.spec, args.reason)
    if args.command == "decision":
        return lifecycle.do_decision(conn, config, args.agent, device, args.key, args.summary, args.rationale)
    if args.command == "audit":
        return queries.do_audit(conn, config, args.agent, device, args.limit, args.entity, args.action)
    raise HubError("input.invalid", tr("err.input.unknown_command", command=args.command))


def run(argv: list[str] | None = None, *, authority_rpc: bool = False) -> int:
    global _LAST_OPTIONS
    _configure_stdio()
    raw_argv = list(argv if argv is not None else sys.argv[1:])
    command_parser = parser()
    args = command_parser.parse_args(raw_argv)
    lang = resolve_lang(getattr(args, "lang", None))
    options = render.RenderOptions(
        text_mode=bool(getattr(args, "text", False)),
        compact=bool(getattr(args, "compact", False)),
        lang=lang,
    )
    _LAST_OPTIONS = options
    token = set_lang(lang)
    try:
        if args.command == "schema":
            data = tooling.do_schema(
                args.schema_action,
                getattr(args, "name", None),
                getattr(args, "file", None),
            )
            if args.schema_action == "show" and getattr(args, "raw", False):
                data["_raw_schema"] = True
            render.emit_success("schema", data, options)
            return 0

        if args.command == "init-project":
            data = tooling.do_init_project(
                args.project_id,
                args.dir,
                mode=args.mode,
                repo=args.repo,
                worktree_root=args.worktree_root,
                state_path=args.state,
                authority_host=args.authority_host,
                client_host=args.client_host,
                ssh_host=args.ssh_host,
                shell=args.shell,
                locale=args.locale,
                force=args.force,
                dry_run=args.dry_run,
            )
            render.emit_success("init-project", data, options)
            return 0

        path = config_mod.config_path(args.project, args.config)
        config = config_mod.load_config(path)
        lang = resolve_lang(getattr(args, "lang", None), config)
        options = render.RenderOptions(text_mode=options.text_mode, compact=options.compact, lang=lang)
        _LAST_OPTIONS = options
        reset_lang(token)
        token = set_lang(lang)

        if args.command == "rpc":
            expected_platform = {"windows_cmd": "Windows", "posix_sh": "POSIX"}.get(
                config.get("remote", {}).get("shell")
            )
            actual_platform = "Windows" if platform.system() == "Windows" else "POSIX"
            if expected_platform != actual_platform and os.environ.get("AGENTHUB_ALLOW_RPC_ANYWHERE") != "1":
                raise HubError("input.invalid", tr("err.input.rpc_platform", expected=expected_platform))
            device, session, text, rpc_lang, rpc_compact, suffix = rpc.rpc_argv(args.payload)
            forwarded = [
                "--local",
                "--config",
                str(path),
                "--state",
                args.state or config["state_authority"]["database"],
                "--device",
                device,
            ]
            if session:
                forwarded.extend(["--session", session])
            if text:
                forwarded.append("--text")
            if rpc_lang:
                forwarded.extend(["--lang", rpc_lang])
            if rpc_compact:
                forwarded.append("--compact")
            forwarded.extend(suffix)
            return run(forwarded, authority_rpc=True)

        device = args.device
        session = contracts.session_value(args.session)
        if not device:
            raise HubError("input.invalid", tr("err.input.missing_device"))
        if device not in config["devices"]:
            raise HubError("identity.device", tr("err.identity.unknown_device", device=device))

        if args.command == "next" and args.wait is not None:
            if not args.available or not 1 <= args.wait <= MAX_WAIT_SECONDS:
                raise HubError("input.invalid", tr("err.input.next_wait", maximum=MAX_WAIT_SECONDS))
        if args.command == "start" and args.wait is not None and not 1 <= args.wait <= MAX_WAIT_SECONDS:
            raise HubError("input.invalid", tr("err.work.wait", maximum=MAX_WAIT_SECONDS))
        command_key = f"chain {args.chain_action}" if args.command == "chain" else args.command
        json_option = JSON_OPTIONS.get(command_key)
        if command_key == "chain post" and args.brief is not None:
            json_option = "--brief"
        json_value = getattr(args, json_option[2:]) if json_option else None
        if authority_rpc and json_value is not None and json_value.startswith("@"):
            raise HubError("input.invalid", tr("err.input.rpc_shape"))

        if not args.local and device != config["state_authority"]["host"] and config.get("remote", {}).get("enabled"):
            try:
                return rpc.proxy_to_authority(
                    config,
                    device,
                    raw_argv,
                    session,
                    bool(args.text),
                    lang=lang,
                    compact=bool(args.compact),
                    agent=args.default_agent,
                )
            except FileNotFoundError as exc:
                if args.command != "doctor":
                    raise
                data = {
                    "ok": False, "project": config["project_id"], "warnings": [],
                    "summary": {"pass": 0, "warn": 0, "fail": 1},
                    "checks": [{"id": "remote.ssh", "status": "fail", "message": str(exc),
                                "remediation": "Install or configure OpenSSH"}],
                }
                render.emit_success("doctor", data, options)
                return 0

        if args.command == "doctor":
            doctor_config = config
            if args.state:
                doctor_config = dict(config, state_authority=dict(config["state_authority"], database=args.state))
            data = tooling.do_doctor(
                doctor_config,
                path,
                args.agent,
                device,
                check_remote=bool(args.check_remote),
                authority_rpc=authority_rpc,
            )
            render.emit_success("doctor", data, options)
            return 0

        if json_option and json_value is not None and not authority_rpc:
            field = json_option[2:]
            setattr(args, field, contracts.resolve_json_file(json_value, json_option))
        state = Path(args.state or config["state_authority"]["database"])
        dry_run = command_key in {"post", "chain post"} and bool(args.dry_run)
        conn = db.connect(state, read_only=dry_run)
        try:
            migration = None
            if dry_run:
                conn.execute("BEGIN")
                version = db.read_schema_version(conn)
                if version != SCHEMA_VERSION:
                    raise HubError(
                        "state.migration",
                        tr("err.migration.dry_run_schema", schema=SCHEMA_VERSION),
                    )
            else:
                migration = db.prepare_database(conn, state)
                reads_once = command_key in {"status", "context", "show", "audit", "chain show"} or (
                    args.command == "next" and args.wait is None
                )
                if reads_once:
                    conn.execute("BEGIN")
            with conn:
                data = dispatch(conn, config, args, device, session)
            if migration is not None:
                data = data | {"migration": migration}
            render.emit_success(args.command, data, options)
            return 0
        finally:
            conn.close()
    finally:
        reset_lang(token)


def main() -> None:
    try:
        raise SystemExit(run())
    except HubError as exc:
        render.emit_error(exc, _LAST_OPTIONS)
        raise SystemExit(2) from None
    except (sqlite3.Error, OSError) as exc:
        render.emit_error(HubError("io.error", str(exc)), _LAST_OPTIONS)
        raise SystemExit(1) from None
    except Exception as exc:
        render.emit_error(HubError("internal.error", str(exc)), _LAST_OPTIONS)
        raise SystemExit(1) from None
