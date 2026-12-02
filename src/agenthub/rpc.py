"""Remote authority SSH RPC forwarding and argument splitting."""
from __future__ import annotations

import base64
import json
import shlex
import subprocess
import sys
from typing import Any

from .constants import PUBLIC_COMMANDS
from .db import json_dump
from .errors import HubError
from .i18n import tr

_MAX_PAYLOAD_BYTES = 1_048_576
_DEFAULT_SSH_OPTIONS = ["BatchMode=yes", "StrictHostKeyChecking=yes", "ConnectTimeout=10"]


def ssh_argv(remote: dict[str, Any], *, stdin: bool = False) -> list[str]:
    command = ["ssh", "-T"]
    if stdin:
        command.extend(["-o", "StdinNull=no"])
    for option in remote.get("ssh_options", _DEFAULT_SSH_OPTIONS):
        command.extend(["-o", str(option)])
    return [*command, "--", str(remote["ssh_host"])]


def split_command(argv: list[str]) -> list[str]:
    """Return the subcommand suffix of an argv that starts with global options."""
    value_options = {"--project", "--config", "--state", "--device", "--session", "--lang"}
    flag_options = {"--local", "--text", "--json", "--compact"}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in value_options:
            index += 2
            continue
        if token in flag_options:
            index += 1
            continue
        if any(token.startswith(option + "=") for option in value_options):
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        return argv[index:]
    raise HubError("input.invalid", tr("err.input.missing_command"))


def proxy_to_authority(
    config: dict[str, Any],
    device: str,
    argv: list[str],
    session: str | None,
    text_mode: bool,
    *,
    lang: str | None = None,
    compact: bool = False,
) -> int:
    remote = config.get("remote") or {}
    host = remote.get("ssh_host")
    root = remote.get("project_root")
    launcher = remote.get("launcher", "agenthub.cmd")
    if not host or not root:
        raise HubError("config.invalid", tr("err.config.no_remote_authority"))
    payload_obj: dict[str, Any] = {
        "device": device,
        "session": session,
        "text": text_mode,
        "argv": split_command(argv),
    }
    if lang:
        payload_obj["lang"] = lang
    if compact:
        payload_obj["compact"] = True
    try:
        payload = json_dump(payload_obj).encode("utf-8")
    except UnicodeError as exc:
        raise HubError("input.invalid", tr("err.input.rpc_payload", exc=exc)) from exc
    if len(payload) > _MAX_PAYLOAD_BYTES:
        raise HubError("contract.budget", tr("err.input.budget", label="RPC", limit=_MAX_PAYLOAD_BYTES))
    shell = remote.get("shell")
    if shell == "windows_cmd":
        root = str(root)
        launcher = str(launcher).replace("/", "\\")
        if any(char in root + launcher for char in ('"', "%", "\r", "\n", "\0")):
            raise HubError("config.invalid", tr("err.config.remote_required"))
        remote_command = f'cmd /d /v:off /s /c "cd /d "{root}" && "{launcher}" rpc -"'
    elif shell == "posix_sh":
        remote_command = f"cd -- {shlex.quote(str(root))} && {shlex.quote('./' + str(launcher))} rpc -"
    else:
        raise HubError("config.invalid", tr("err.config.unsupported_shell"))
    return subprocess.run([*ssh_argv(remote, stdin=True), remote_command], input=payload, check=False).returncode


def rpc_argv(payload: str) -> tuple[str, str | None, bool, str | None, bool, list[str]]:
    try:
        if payload == "-":
            encoded = sys.stdin.buffer.read(_MAX_PAYLOAD_BYTES + 1)
        else:
            if len(payload) > 4 * ((_MAX_PAYLOAD_BYTES + 2) // 3):
                raise ValueError("encoded payload too large")
            encoded = base64.b64decode(payload.encode("ascii"), altchars=b"-_", validate=True)
        if len(encoded) > _MAX_PAYLOAD_BYTES:
            raise ValueError("payload too large")
        value = json.loads(encoded.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HubError("input.invalid", tr("err.input.rpc_payload", exc=exc)) from exc
    if not isinstance(value, dict) or not isinstance(value.get("argv"), list) or not isinstance(value.get("device"), str):
        raise HubError("input.invalid", tr("err.input.rpc_shape"))
    session = value.get("session")
    if session is not None and not isinstance(session, str):
        raise HubError("input.invalid", tr("err.input.rpc_session"))
    text = value.get("text", False)
    if not isinstance(text, bool):
        raise HubError("input.invalid", tr("err.input.rpc_text"))
    lang = value.get("lang")
    if lang is not None and not isinstance(lang, str):
        raise HubError("input.invalid", tr("err.input.rpc_lang"))
    compact = value.get("compact", False)
    if not isinstance(compact, bool):
        raise HubError("input.invalid", tr("err.input.rpc_compact"))
    argv = value["argv"]
    if not argv or any(not isinstance(arg, str) or "\0" in arg for arg in argv):
        raise HubError("input.invalid", tr("err.input.rpc_shape"))
    if argv[0] not in PUBLIC_COMMANDS or argv[0] in {"init-project", "schema"}:
        raise HubError("input.invalid", tr("err.input.rpc_nested"))
    return value["device"], session, text, lang, compact, argv
