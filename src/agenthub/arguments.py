"""CLI argument definitions shared with SSH forwarding."""
from __future__ import annotations

import argparse
import os

from .errors import HubError
from .i18n import tr

JSON_OPTIONS = {
    "post": "--spec",
    "supersede": "--spec",
    "checkpoint": "--progress",
    "submit": "--result",
    "chain post": "--spec",
    "chain review": "--fix",
    "review": "--fix",
}


def add_global_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project")
    parser.add_argument("--config")
    parser.add_argument("--state")
    parser.add_argument("--device", default=os.environ.get("AGENTHUB_DEVICE"))
    parser.add_argument("--agent", dest="default_agent", default=os.environ.get("AGENTHUB_AGENT"))
    parser.add_argument("--session", default=os.environ.get("AGENTHUB_SESSION"))
    parser.add_argument("--lang")
    parser.add_argument("--compact", action="store_true", help="emit single-line compact JSON")
    parser.add_argument("--local", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--text", action="store_true", help="human-readable output")
    parser.add_argument("--json", action="store_true", help=argparse.SUPPRESS)


def split_command(argv: list[str]) -> list[str]:
    """Extract the command and its untouched arguments using the CLI's global options."""
    parser = argparse.ArgumentParser(add_help=False, exit_on_error=False)
    add_global_options(parser)
    parser.add_argument("command_argv", nargs=argparse.REMAINDER)
    try:
        args, _ = parser.parse_known_args(argv)
    except argparse.ArgumentError as exc:
        raise HubError("input.invalid", str(exc)) from exc
    if not args.command_argv:
        raise HubError("input.invalid", tr("err.input.missing_command"))
    return list(args.command_argv)
