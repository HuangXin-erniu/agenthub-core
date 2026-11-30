# AgentHub Core

[English](README.md) | [简体中文](README.zh-CN.md)

AgentHub is a small, decision-first control plane for AI-agent collaboration across
independent projects. Deciders publish compact, immutable task contracts; executors
work in isolated Git worktrees and return commits, evidence or explicit blockers.

This repository contains only the reusable mechanism, templates and tests. Project
registrations, business source, datasets, models, credentials and workflow databases
stay outside the published history. The runtime uses only the Python standard library.

The full contract, command, configuration and state semantics live in
[docs/SPEC.md](docs/SPEC.md). This README is a quickstart.

## Requirements

- Python 3.10 or later and Git with worktree support.
- Windows or a POSIX host. CI covers Windows/Linux with Python 3.10 and 3.13.
- OpenSSH for remote clients; PowerShell/sh and sha256sum for deployment.

## Architecture

```text
AgentHub core (src/agenthub/): lifecycle, roles, schemas, SQLite state, i18n
    |
Private project registration: agents, devices, paths, SSH and deployment mapping
    |
Authority host: canonical repository + local SQLite state + task worktrees
```

Roles are additive: `administrator`, `decider`, `executor`. One Agent may hold
several roles and use one unified `context`. Self-review is allowed unless
`agents.<id>.self_review` is set to `forbid`.

## Quickstart

Pick the wheel for the version you want from [GitHub Releases](https://github.com/HuangXin-erniu/agenthub-core/releases).
Install it from a downloaded file or the asset URL. To update, run the same
command with the new version's wheel.

```sh
uv tool install "<wheel path or release asset URL>"
agenthub --version
agenthub init-project my-project --dir ./my-project --mode local --repo /path/to/repo
agenthub --config ./my-project/project.json --device local doctor
agenthub --config ./my-project/project.json --device local context decider
```

From a source checkout, use `python -m agenthub` or the compatibility shim `python agent_hub.py`:

```sh
python agent_hub.py --project <project_id> --device <device_id> context <decider_agent_id>
python agent_hub.py --project <project_id> --device <device_id> next <executor_agent_id>
python agent_hub.py --project <project_id> --device <device_id> --session <window_id> \
  next <executor_agent_id> --available
```

Global options (`--project`, `--config`, `--state`, `--device`, `--session`, `--lang`,
`--compact`, `--text`) must precede the subcommand. Select a registration explicitly via
`--config`, `AGENTHUB_CONFIG`, `--project`, or `AGENTHUB_PROJECT`. JSON arguments accept
inline JSON or `@<file>` for `--spec`, `--progress` and `--result`.

## Commands

| Command | Purpose |
| --- | --- |
| `status`, `context`, `next`, `show`, `audit` | Inspect authorized state (`--view summary\|full`) |
| `decision`, `post` | Record a decision and publish its contract |
| `claim`, `release` | Claim work or return it to the queue |
| `checkpoint`, `heartbeat`, `handoff` | Save progress, refresh liveness, move device |
| `submit`, `review`, `close` | Submit evidence, review and integrate (`--merge-strategy`) |
| `cancel`, `supersede`, `prune` | Preserve cancellation/replacement and reclaim worktrees |
| `schema`, `doctor`, `init-project` | Inspect/validate JSON Schemas, run diagnostics, scaffold projects |

All commands print one JSON envelope (`{"ok": true, "data": ...}`) and use
`{"ok": false, "error": {"code": ..., "message": ..., "hint": ...}}` on stderr for domain
errors. Pass `--compact` for single-line JSON, `--lang zh-CN` (or `AGENTHUB_LANG=zh-CN`)
for Simplified Chinese, and `--text` for a human-readable view. See
[the command contract](docs/SPEC.md#4-command-line-contract).

## Contract and workflow

A minimal contract requires `id`, `title`, `objective`, `assignee`, `decision_key`,
`base_commit`, `instructions`, `acceptance` and `allowed_paths`. Optional fields add
`forbidden_paths`, `depends_on`, numeric `gates`, `artifacts`, `allow_path_overlap`,
`priority` and `chain_id`. Inspect formal Draft 2020-12 JSON Schemas with `agenthub schema list`.

```sh
# decision and contract
agenthub ... decision <admin> --key D-1 --summary "..." --rationale "..."
agenthub ... post <admin> --spec @task.json --dry-run
agenthub ... post <admin> --spec @task.json

# execution
agenthub ... --session win-a claim <executor> TASK-001
agenthub ... --session win-a checkpoint <executor> TASK-001 --progress @progress.json
agenthub ... --session win-a submit <executor> TASK-001 --result @result.json

# review and integration
agenthub ... review <decider> TASK-001 --action approve --note "..."
# merge through the project's normal reviewed Git process (ff/merge, squash, or rebase), then:
agenthub ... close <admin> TASK-001 --merge-commit <sha> --target-branch main \
  --merge-strategy ancestor --note "..."
```

`submit` evaluates declared gates and mechanically records Git `diff_stats`; a failed
required gate must be returned as a `blocked` submission. `close` verifies integration
against `--target-branch` (`ancestor`, `squash`, or `rebase`, with `--allow-diverged`
for conflict-adjusted PR merges) and removes the worktree.

## Concurrency, sessions and state

Each task keeps its own worktree, branch and active device. An executor holds one
in-progress task by default; set `execution.max_active_tasks_per_executor` (1-32) to
allow more, optionally lowered per Agent. Only `in_progress` tasks consume a slot.

A claim records the caller-declared session. `checkpoint`, `submit`, `handoff` and
`release` reject another window of the same identity. With
`execution.session_policy: required`, claims need a session and an unbound legacy
claim must be bound once with `--session <id> heartbeat <executor> <task_id>`. A lease is
advisory: expiry is reported but never releases work automatically.

The authority owns SQLite state and worktrees. Keep them outside synchronized
folders; back up state separately. Schema 4 is migrated to schema 5 on first open
after writing a `state.db.v4-<UTC timestamp>.bak` backup. A schema 5 database is not
readable by 2.4.3; restore that backup to downgrade.

## Verification and deployment

```sh
python scripts/audit_agenthub.py
python -m unittest discover -s tests -v
python scripts/check_release.py
```

Deployment replaces managed files individually, automatically expanding `src/agenthub/`
alongside `agent_hub.py`, verifies every SHA-256 hash before the first replacement,
retains the replaced generation (`staging-previous`), restores it if the self-check
fails, and supports `--dry-run`, `--verify` and `--rollback`. It never modifies SQLite state.

## Contributing and license

Read [CONTRIBUTING.md](CONTRIBUTING.md), [AGENTS.md](AGENTS.md) and
[SECURITY.md](SECURITY.md). Release tagging and GitHub Releases follow
[RELEASING.md](RELEASING.md). Licensed under [MIT](LICENSE).
