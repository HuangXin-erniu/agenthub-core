"""Shared constants and contract boundaries for AgentHub Core."""
from __future__ import annotations

import operator as operator_module
import re
from collections.abc import Callable
from pathlib import Path

VERSION = "2.5.5"
SCHEMA_VERSION = 6
CONFIG_SCHEMA = 1

MAX_CONTRACT_BYTES = 16_384
MAX_CONTRACT_BYTES_CEILING = 65_536
MAX_ACTIVE_TASKS_CEILING = 32
MAX_LEASE_MINUTES = 10_080
MAX_SUBMISSIONS = 50
MAX_WAIT_SECONDS = 60
MAX_CHAIN_SPEC_BYTES = 262_144

PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent.parent if PACKAGE_ROOT.parent.name == "src" else PACKAGE_ROOT.parent

TERMINAL_STATUSES = frozenset({"closed", "cancelled"})
ACTIVE_STATUSES = frozenset({"ready", "in_progress", "blocked", "review", "approved"})
SESSION_POLICIES = frozenset({"optional", "required"})
SELF_REVIEW_POLICIES = frozenset({"allow", "forbid"})
SUPPORTED_LANGS = ("en", "zh-CN")
VIEW_MODES = ("full", "summary")
MERGE_STRATEGIES = ("ancestor", "squash", "rebase")

SESSION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

GATE_OPERATORS = frozenset({">=", ">", "<=", "<"})
GATE_COMPARE: dict[str, Callable[[float, float], bool]] = {
    ">=": operator_module.ge,
    ">": operator_module.gt,
    "<=": operator_module.le,
    "<": operator_module.lt,
}

PUBLIC_COMMANDS = (
    "status",
    "context",
    "next",
    "show",
    "post",
    "claim",
    "release",
    "handoff",
    "checkpoint",
    "heartbeat",
    "submit",
    "review",
    "close",
    "cancel",
    "supersede",
    "prune",
    "decision",
    "audit",
    "schema",
    "doctor",
    "init-project",
    "chain",
)
HIDDEN_COMMANDS = frozenset({"rpc"})
COMMANDS = frozenset(PUBLIC_COMMANDS) | HIDDEN_COMMANDS

PERMISSIONS: dict[str, set[str]] = {
    "administrator": {
        "post",
        "review",
        "close",
        "handoff",
        "show",
        "decision",
        "audit",
        "status",
        "context",
        "cancel",
        "supersede",
        "release",
        "prune",
        "heartbeat",
        "doctor",
    },
    "decider": {
        "post",
        "review",
        "show",
        "decision",
        "audit",
        "status",
        "context",
        "doctor",
    },
    "executor": {
        "claim",
        "handoff",
        "checkpoint",
        "submit",
        "heartbeat",
        "show",
        "status",
        "context",
        "next",
        "release",
        "doctor",
    },
}

CONTRACT_FIELDS = frozenset({
    "id",
    "title",
    "objective",
    "assignee",
    "decision_key",
    "base_commit",
    "instructions",
    "acceptance",
    "allowed_paths",
    "forbidden_paths",
    "depends_on",
    "gates",
    "artifacts",
    "allow_path_overlap",
    "priority",
    "chain_id",
})

CANONICAL_CONFIG_KEYS = frozenset({
    "schema_version",
    "project_id",
    "devices",
    "agents",
    "state_authority",
    "execution",
    "remote",
    "instructions",
    "deployment",
    "task_naming",
    "locale",
})

ERROR_CODES = frozenset({
    "domain.error",
    "config.invalid",
    "identity.unknown",
    "identity.device",
    "identity.permission",
    "task.not_found",
    "task.state",
    "task.capacity",
    "task.session",
    "contract.invalid",
    "contract.budget",
    "dependency.unmet",
    "dependency.stale_base",
    "chain.not_found",
    "chain.state",
    "path.overlap",
    "path.boundary",
    "gate.failed",
    "artifact.missing",
    "git.error",
    "state.corrupt",
    "state.conflict",
    "state.migration",
    "input.invalid",
    "io.error",
    "internal.error",
})
