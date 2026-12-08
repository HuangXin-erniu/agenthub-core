"""Project registration configuration loading and validation (Config Schema 1)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any

from .constants import (
    CONFIG_SCHEMA,
    MAX_CONTRACT_BYTES,
    MAX_CONTRACT_BYTES_CEILING,
    PERMISSIONS,
    REPO_ROOT,
    SELF_REVIEW_POLICIES,
    SESSION_POLICIES,
    SUPPORTED_LANGS,
)
from .errors import HubError
from .i18n import normalize_lang, tr


def agent_roles(info: dict[str, Any]) -> set[str]:
    return set(info.get("roles", []))


def has_executor_role(info: dict[str, Any]) -> bool:
    return "executor" in agent_roles(info)


def has_review_role(info: dict[str, Any]) -> bool:
    return bool(agent_roles(info) & {"decider", "administrator"})


def self_review_policy(config: dict[str, Any], agent: str) -> str:
    return str(config["agents"].get(agent, {}).get("self_review", "allow"))


def session_policy(config: dict[str, Any]) -> str:
    return str(config.get("execution", {}).get("session_policy", "optional"))


def project_task_limit(config: dict[str, Any]) -> int | None:
    execution = config["execution"]
    configured = execution.get("max_active_tasks_per_executor")
    if configured is None and execution.get("concurrency") == "one_active_task_per_executor":
        return 1
    return int(configured) if configured is not None else None


def task_limit(config: dict[str, Any], agent: str) -> int | None:
    limit = config["agents"].get(agent, {}).get("max_active_tasks")
    return project_task_limit(config) if limit is None else int(limit)


def max_contract_bytes(config: dict[str, Any]) -> int:
    return int(config.get("execution", {}).get("max_contract_bytes", MAX_CONTRACT_BYTES))


def config_path(project: str | None, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_config = os.environ.get("AGENTHUB_CONFIG")
    if not project and env_config and env_config.strip():
        return Path(env_config.strip()).expanduser().resolve()
    project = project or os.environ.get("AGENTHUB_PROJECT")
    if not project:
        raise HubError("input.invalid", tr("err.input.select_project"))
    return REPO_ROOT / "projects" / project / "project.json"


def _present(execution: dict[str, Any], key: str) -> bool:
    return key in execution and execution[key] is not None


def validate_execution_config(execution: dict[str, Any], *, shell: str | None = None, offline: bool = False) -> None:
    legacy_concurrency = execution.get("concurrency")
    if legacy_concurrency is not None:
        if not isinstance(legacy_concurrency, str) or legacy_concurrency not in {
            "one_active_task_per_executor",
            "multiple_tasks_per_executor",
        }:
            raise HubError("config.invalid", tr("err.config.concurrency_value"))
        if legacy_concurrency == "multiple_tasks_per_executor" and not _present(
            execution, "max_active_tasks_per_executor"
        ):
            raise HubError("config.invalid", tr("err.config.concurrency_replaced"))
    legacy_isolation = execution.get("isolation")
    if legacy_isolation is not None and legacy_isolation != "git_worktree_per_task":
        raise HubError("config.invalid", tr("err.config.isolation_value"))
    maximum = execution.get("max_active_tasks_per_executor")
    if "max_active_tasks_per_executor" in execution and (type(maximum) is not int or maximum < 1):
        raise HubError("config.invalid", tr("err.config.max_active"))
    if legacy_concurrency == "one_active_task_per_executor" and maximum not in (None, 1):
        raise HubError("config.invalid", tr("err.config.one_active_mismatch"))
    max_contract = execution.get("max_contract_bytes", MAX_CONTRACT_BYTES)
    if type(max_contract) is not int or not 4096 <= max_contract <= MAX_CONTRACT_BYTES_CEILING:
        raise HubError(
            "config.invalid", tr("err.config.max_contract", ceiling=MAX_CONTRACT_BYTES_CEILING)
        )
    session_policy_value = execution.get("session_policy", "optional")
    if not isinstance(session_policy_value, str) or session_policy_value not in SESSION_POLICIES:
        raise HubError(
            "config.invalid", tr("err.config.session_policy", supported=sorted(SESSION_POLICIES))
        )
    artifact_root = execution.get("artifact_root")
    if artifact_root is not None:
        if not isinstance(artifact_root, str) or not artifact_root.strip():
            raise HubError("config.invalid", tr("err.config.artifact_root"))
        worktree_root = execution.get("worktree_root")
        if worktree_root:
            artifacts: PurePath
            worktrees: PurePath
            if offline or (shell == "windows_cmd" and os.name != "nt") or (shell == "posix_sh" and os.name == "nt"):
                path_type = PureWindowsPath if shell == "windows_cmd" or (shell is None and os.name == "nt") else PurePosixPath
                artifacts, worktrees = path_type(artifact_root), path_type(worktree_root)
            else:
                artifacts = Path(artifact_root).expanduser().resolve()
                worktrees = Path(worktree_root).expanduser().resolve()
            if artifacts == worktrees or artifacts.is_relative_to(worktrees):
                raise HubError("config.invalid", tr("err.config.artifact_inside_worktree"))


def load_config(path: Path) -> dict[str, Any]:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise HubError("config.invalid", tr("err.config.read", path=path, exc=exc)) from exc
    return validate_config(config)


def _path_value(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def validate_config(config: Any, *, offline: bool = False) -> dict[str, Any]:
    if not isinstance(config, dict):
        raise HubError("config.invalid", tr("err.config.object"))
    required = {"schema_version", "project_id", "agents", "devices", "state_authority"}
    missing = sorted(required - config.keys())
    if missing:
        raise HubError("config.invalid", tr("err.config.missing", missing=", ".join(missing)))
    for section in ("state_authority", "execution", "remote", "deployment", "task_naming"):
        if section in config and not isinstance(config[section], dict):
            raise HubError("config.invalid", tr("err.config.section_object", section=section))
    if type(config["schema_version"]) is not int or config["schema_version"] != CONFIG_SCHEMA:
        raise HubError("config.invalid", tr("err.config.schema_version"))
    if "locale" in config and config["locale"] is not None:
        raw_locale = config["locale"]
        norm = normalize_lang(raw_locale if isinstance(raw_locale, str) else None)
        if not isinstance(raw_locale, str) or norm not in SUPPORTED_LANGS:
            raise HubError(
                "config.invalid", tr("err.config.locale", supported=list(SUPPORTED_LANGS))
            )
    project_id = config.get("project_id")
    if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", project_id):
        raise HubError("config.invalid", tr("err.config.project_id"))
    if not isinstance(config.get("devices"), dict) or not config["devices"] or any(
        not isinstance(info, dict) for info in config["devices"].values()
    ):
        raise HubError("config.invalid", tr("err.config.devices_required"))
    if not isinstance(config.get("agents"), dict) or not config["agents"]:
        raise HubError("config.invalid", tr("err.config.agents_required"))
    for agent_id, info in config["agents"].items():
        if not isinstance(info, dict):
            raise HubError("config.invalid", tr("err.config.agent_object", agent_id=agent_id))
        roles = info.get("roles")
        devices = info.get("devices")
        if not isinstance(roles, list) or not roles or any(
            not isinstance(role, str) or not role.strip() for role in roles
        ):
            raise HubError("config.invalid", tr("err.config.agent_roles", agent_id=agent_id))
        if not isinstance(devices, list) or not devices or any(
            not isinstance(device, str) or not device.strip() for device in devices
        ):
            raise HubError("config.invalid", tr("err.config.agent_devices", agent_id=agent_id))
        unknown_roles = sorted(set(roles) - set(PERMISSIONS))
        if unknown_roles:
            raise HubError(
                "config.invalid",
                tr("err.config.unknown_roles", agent_id=agent_id, roles=unknown_roles),
            )
        unknown_devices = sorted(set(devices) - set(config["devices"]))
        if unknown_devices:
            raise HubError(
                "config.invalid",
                tr("err.config.unknown_devices", agent_id=agent_id, devices=unknown_devices),
            )
        self_review = info.get("self_review", "allow")
        if not isinstance(self_review, str) or self_review not in SELF_REVIEW_POLICIES:
            raise HubError(
                "config.invalid",
                tr(
                    "err.config.self_review_value",
                    agent_id=agent_id,
                    supported=sorted(SELF_REVIEW_POLICIES),
                ),
            )
        if "self_review" in info and not (has_executor_role(info) and has_review_role(info)):
            raise HubError("config.invalid", tr("err.config.self_review_scope", agent_id=agent_id))
    authority = config.get("state_authority", {})
    host = authority.get("host")
    if not isinstance(host, str) or host not in config["devices"] or not _path_value(authority.get("database")):
        raise HubError("config.invalid", tr("err.config.authority"))
    if authority.get("policy") not in (None, "single_authority_local"):
        raise HubError("config.invalid", tr("err.config.authority_policy"))
    execution = config.get("execution", {})
    if not all(_path_value(execution.get(key)) for key in ("repository", "worktree_root")):
        raise HubError("config.invalid", tr("err.config.execution_required"))
    remote = config.get("remote", {})
    shell = remote.get("shell")
    validate_execution_config(execution, shell=shell if isinstance(shell, str) else None, offline=offline)
    limit = project_task_limit(config)
    if "target_branch" in execution and not _path_value(execution["target_branch"]):
        raise HubError("config.invalid", tr("err.config.target_branch"))
    if "default_executor" in execution:
        default_executor = execution["default_executor"]
        if not isinstance(default_executor, str):
            raise HubError("config.invalid", tr("err.config.default_executor"))
        info = config["agents"].get(default_executor, {})
        if not has_executor_role(info) or not info.get("enabled", True):
            raise HubError("config.invalid", tr("err.config.default_executor"))
    for agent_id, info in config["agents"].items():
        override = info.get("max_active_tasks")
        if override is None:
            continue
        if "executor" not in info["roles"]:
            raise HubError(
                "config.invalid", tr("err.config.agent_max_active_role", agent_id=agent_id)
            )
        if type(override) is not int or override < 1:
            raise HubError(
                "config.invalid",
                tr(
                    "err.config.agent_max_active_range",
                    agent_id=agent_id,
                ),
            )
        if limit is not None and override > limit:
            raise HubError(
                "config.invalid",
                tr("err.config.agent_max_active_exceeds", agent_id=agent_id, limit=limit),
            )
    if "enabled" in remote and not isinstance(remote["enabled"], bool):
        raise HubError("config.invalid", tr("err.config.remote_required"))
    if remote.get("enabled"):
        if not all(_path_value(remote.get(key)) for key in ("ssh_host", "project_root", "launcher")):
            raise HubError("config.invalid", tr("err.config.remote_required"))
        if shell not in ("windows_cmd", "posix_sh"):
            raise HubError("config.invalid", tr("err.config.remote_shell"))
        options = remote.get("ssh_options", [])
        if not isinstance(options, list) or not all(_path_value(option) for option in options):
            raise HubError("config.invalid", tr("err.config.remote_required"))
    naming = config.get("task_naming", {})
    if naming:
        task_pattern = naming.get("task_pattern")
        chain_pattern = naming.get("chain_pattern")
        seq_digits = naming.get("seq_digits")
        if not isinstance(task_pattern, str) or not isinstance(chain_pattern, str):
            raise HubError("config.invalid", tr("err.config.naming_patterns"))
        if type(seq_digits) is not int or not 3 <= seq_digits <= 6:
            raise HubError("config.invalid", tr("err.config.naming_digits"))
        try:
            task_re = re.compile(task_pattern)
            chain_re = re.compile(chain_pattern)
        except re.error as exc:
            raise HubError("config.invalid", tr("err.config.naming_regex", exc=exc)) from exc
        if "seq" not in task_re.groupindex:
            raise HubError("config.invalid", tr("err.config.naming_seq_task"))
        if "seq" not in chain_re.groupindex:
            raise HubError("config.invalid", tr("err.config.naming_seq_chain"))
        for key in ("task_template", "chain_template"):
            if key in naming and (
                not isinstance(naming[key], str) or naming[key].count("{seq}") != 1
            ):
                raise HubError("config.invalid", tr("err.config.naming_template", key=key))
    deployment = config.get("deployment", {})
    expected_adapter = {
        "windows_cmd": "ssh_atomic_windows",
        "posix_sh": "ssh_atomic_posix",
    }.get(shell if isinstance(shell, str) else "")
    if remote.get("enabled") and deployment.get("adapter") != expected_adapter:
        raise HubError(
            "config.invalid", tr("err.config.deployment_adapter", expected=expected_adapter)
        )
    managed = deployment.get("managed_files")
    if remote.get("enabled") and (
        not isinstance(managed, list) or not managed or any(
            not isinstance(entry, dict) or not all(_path_value(entry.get(key)) for key in ("source", "destination"))
            for entry in managed
        )
    ):
        raise HubError("config.invalid", tr("err.config.deployment_files"))
    return config
