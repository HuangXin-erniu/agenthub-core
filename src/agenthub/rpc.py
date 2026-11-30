"""Remote authority SSH RPC forwarding and argument splitting."""
from __future__ import annotations

import base64
import json
import shlex
import subprocess
from typing import Any

from .db import json_dump
from .errors import HubError
from .i18n import tr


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
    payload = json_dump(payload_obj)
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    shell = remote.get("shell")
    if shell == "windows_cmd":
        remote_command = f'cmd /d /c "cd /d {root} && {launcher} rpc {encoded}"'
    elif shell == "posix_sh":
        remote_command = f"cd -- {shlex.quote(str(root))} && {shlex.quote('./' + str(launcher))} rpc {shlex.quote(encoded)}"
    else:
        raise HubError("config.invalid", tr("err.config.unsupported_shell"))
    ssh_options = remote.get("ssh_options", ["BatchMode=yes", "StrictHostKeyChecking=yes", "ConnectTimeout=10"])
    ssh_command = ["ssh"]
    for option in ssh_options:
        ssh_command.extend(["-o", str(option)])
    ssh_command.extend([str(host), remote_command])
    return subprocess.run(ssh_command, check=False).returncode


def rpc_argv(payload: str) -> tuple[str, str | None, bool, str | None, bool, list[str]]:
    try:
        value = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8"))
    except Exception as exc:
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
    if value["argv"] and value["argv"][0] == "rpc":
        raise HubError("input.invalid", tr("err.input.rpc_nested"))
    return value["device"], session, text, lang, compact, value["argv"]
