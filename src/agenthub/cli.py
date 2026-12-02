"""Command-line interface parser, command dispatch, and entrypoint."""
from __future__ import annotations

import argparse
import os
import platform
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import contracts, db, lifecycle, queries, render, rpc, tooling
from .constants import MERGE_STRATEGIES, PUBLIC_COMMANDS, SCHEMA_VERSION, SUPPORTED_LANGS, VERSION, VIEW_MODES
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
    value.add_argument("--project")
    value.add_argument("--config")
    value.add_argument("--state")
    value.add_argument("--device", default=os.environ.get("AGENTHUB_DEVICE"))
    value.add_argument("--session", default=os.environ.get("AGENTHUB_SESSION"))
    value.add_argument("--lang")
    value.add_argument("--compact", action="store_true", help="emit single-line compact JSON")
    value.add_argument("--local", action="store_true", help=argparse.SUPPRESS)
    value.add_argument("--text", action="store_true", help="human-readable output")
    value.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    value.add_argument("--version", action="version", version=f"AgentHub {VERSION}")
    subs = value.add_subparsers(
        dest="command", required=True, metavar="{" + ",".join(PUBLIC_COMMANDS) + "}"
    )

    status = subs.add_parser("status")
    status.add_argument("agent")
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

    show = subs.add_parser("show")
    show.add_argument("agent")
    show.add_argument("task_id")
    show.add_argument("--submissions", type=int, default=3)
    show.add_argument("--view", choices=list(VIEW_MODES), default="full")

    post = subs.add_parser("post")
    post.add_argument("agent")
    post.add_argument("--spec", required=True)
    post.add_argument("--dry-run", action="store_true", help="validate the contract without publishing it")

    claim = subs.add_parser("claim")
    claim.add_argument("agent")
    claim.add_argument("task_id", nargs="?")
    claim.add_argument("--lease-minutes", type=int)

    release = subs.add_parser("release")
    release.add_argument("agent")
    release.add_argument("task_id")
    release.add_argument("--reason", required=True)
    release.add_argument("--if-expired", action="store_true")

    handoff = subs.add_parser("handoff")
    handoff.add_argument("agent")
    handoff.add_argument("task_id")
    handoff.add_argument("--to-device", required=True)
    handoff.add_argument("--note", required=True)

    checkpoint = subs.add_parser("checkpoint")
    checkpoint.add_argument("agent")
    checkpoint.add_argument("task_id")
    checkpoint.add_argument("--progress", required=True)

    heartbeat = subs.add_parser("heartbeat")
    heartbeat.add_argument("agent")
    heartbeat.add_argument("task_id")
    heartbeat.add_argument("--lease-minutes", type=int)
    heartbeat.add_argument("--note", default="")

    submit = subs.add_parser("submit")
    submit.add_argument("agent")
    submit.add_argument("task_id")
    submit.add_argument("--result", required=True)

    review = subs.add_parser("review")
    review.add_argument("agent")
    review.add_argument("task_id")
    review.add_argument("--action", choices=["approve", "rework"], required=True)
    review.add_argument("--note", required=True)

    close = subs.add_parser("close")
    close.add_argument("agent")
    close.add_argument("task_id")
    close.add_argument("--merge-commit", required=True)
    close.add_argument("--target-branch", required=True)
    close.add_argument("--note", required=True)
    close.add_argument("--merge-strategy", choices=list(MERGE_STRATEGIES), default="ancestor")
    close.add_argument("--allow-diverged", action="store_true")

    cancel = subs.add_parser("cancel")
    cancel.add_argument("agent")
    cancel.add_argument("task_id")
    cancel.add_argument("--reason", required=True)

    prune = subs.add_parser("prune")
    prune.add_argument("agent")
    prune.add_argument("--apply", action="store_true")

    supersede = subs.add_parser("supersede")
    supersede.add_argument("agent")
    supersede.add_argument("task_id")
    supersede.add_argument("--spec", required=True)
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


def dispatch(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    args: argparse.Namespace,
    device: str,
    session: str | None,
) -> dict[str, Any]:
    if args.command == "status":
        return queries.do_status(
            conn, config, args.agent, device, args.all, args.mine, args.assignee, args.decision, args.view
        )
    if args.command == "context":
        return queries.do_context(conn, config, args.agent, device, session, args.view)
    if args.command == "next":
        return queries.do_next(conn, config, args.agent, device, session, args.available)
    if args.command == "show":
        return queries.do_show(conn, config, args.agent, device, args.task_id, session, args.submissions, args.view)
    if args.command == "post":
        return lifecycle.do_post(conn, config, args.agent, device, args.spec, dry_run=args.dry_run)
    if args.command == "claim":
        return lifecycle.do_claim(conn, config, args.agent, device, args.task_id, session, args.lease_minutes)
    if args.command == "release":
        return lifecycle.do_release(conn, config, args.agent, device, args.task_id, args.reason, session, args.if_expired)
    if args.command == "handoff":
        return lifecycle.do_handoff(conn, config, args.agent, device, args.task_id, args.to_device, args.note, session)
    if args.command == "checkpoint":
        return lifecycle.do_checkpoint(conn, config, args.agent, device, args.task_id, args.progress, session)
    if args.command == "heartbeat":
        return lifecycle.do_heartbeat(conn, config, args.agent, device, args.task_id, session, args.lease_minutes, args.note)
    if args.command == "submit":
        return lifecycle.do_submit(conn, config, args.agent, device, args.task_id, args.result, session)
    if args.command == "review":
        return lifecycle.do_review(conn, config, args.agent, device, args.task_id, args.action, args.note)
    if args.command == "close":
        return lifecycle.do_close(
            conn, config, args.agent, device, args.task_id, args.merge_commit, args.target_branch,
            args.note, args.merge_strategy, args.allow_diverged,
        )
    if args.command == "cancel":
        return lifecycle.do_cancel(conn, config, args.agent, device, args.task_id, args.reason)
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

        expanded_argv = contracts.expand_at_files(raw_argv, allow_files=not authority_rpc)
        if expanded_argv != raw_argv:
            args = command_parser.parse_args(expanded_argv)

        if not args.local and device != config["state_authority"]["host"] and config.get("remote", {}).get("enabled"):
            try:
                return rpc.proxy_to_authority(
                    config,
                    device,
                    expanded_argv,
                    session,
                    bool(args.text),
                    lang=lang,
                    compact=bool(args.compact),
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

        state = Path(args.state or config["state_authority"]["database"])
        dry_run = args.command == "post" and bool(args.dry_run)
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
