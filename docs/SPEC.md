# AgentHub Core Specification

This document is the single source of truth for the current AgentHub Core release. README files,
project registrations and role instructions link here instead of restating the
mechanism.

## 1. Scope and trust boundary

AgentHub is a decision-first control plane for AI-agent collaboration. The authority
host owns the SQLite state, the canonical Git repository and every task worktree.
Other devices are thin clients that proxy commands over SSH.

Agent IDs, device IDs and session IDs are caller-declared workflow identifiers, not
credentials. The control plane organizes work inside a trusted environment; it does
not authenticate network users and does not sandbox process execution. Use OS
accounts, file permissions, SSH host checking and sandboxing where those properties
matter.

The core is project-neutral. Project IDs, agent IDs, device IDs, paths, SSH aliases,
launchers and naming patterns belong to a private registration.

## 2. Roles and permissions

Roles are additive. An Agent may hold `executor`, `decider` and `administrator`.

| Role | Capabilities |
| --- | --- |
| `administrator` | `post`, `review`, `close`, `cancel`, `supersede`, `prune`, `release`, `handoff`, `heartbeat`, `show`, `status`, `decision`, `audit`, `doctor` |
| `decider` | `post`, `review`, `show`, `status`, `decision`, `audit`, `doctor` |
| `executor` | `start`, `checkpoint`, `submit`, `release`, `handoff`, `heartbeat`, `show`, `status`, `doctor` |

Deciders and administrators can publish chains with `chain post` and inspect or review them
with `chain show` and `review --chain`. Administrators can run `close --chain` and `chain cancel`.
Executors get handoff evidence for assigned steps through `start` and `show`.

`schema` and `init-project` operate without a project registration or state database.

Visibility:

- An Agent with `executor` and no review role sees only tasks assigned to it in
  `status` and `show`. `--assignee <other>` is rejected.
- An Agent with `decider` or `administrator` sees all tasks and may inspect another
  executor's task.
- `audit` is limited to review roles. `close`, `cancel`, `supersede` and `prune` are
  administrator actions.

Self-review is allowed by default. When an Agent approves or reworks a task it
executed, the review event records `self_review: true`. Set
`agents.<id>.self_review: "forbid"` on a dual-role Agent to require a different
reviewer for both `approve` and `rework`. The key is rejected on a single-role Agent.

## 3. Lifecycle

```text
ready -> in_progress -> review -> approved -> closed
             |  \          |
             |   rework ---+-> ready
             +-> blocked --+-> review|ready (rework)
ready/blocked/review/in_progress -> cancelled (administrator rules)
approved/in_progress -> cancelled (administrator only)
```

- `post` creates an immutable contract in `ready`.
- `start` assigns ready work to the executor's session, reserves its paths, creates its
  Git worktree and increments the claim generation. A brief without declared paths
  starts in a planning session before it can reserve a worktree.
- `checkpoint` records progress without leaving `in_progress`; `heartbeat` refreshes
  liveness and binds a session. `handoff --work` saves the checkpoint and transfers ownership together.
- `submit` writes one submission and moves to `review` (`completed`) or `blocked`.
  For `completed`, the core mechanically verifies clean worktree state, `HEAD` commit,
  `allowed_paths`/`forbidden_paths`, artifacts, declared gates and collects Git `diff_stats`.
- `review approve` recomputes declared gates, stores `approved_submission_id` and
  clears the claim. `review rework` returns the task to `ready`.
- `close` verifies integration on `--target-branch` according to `--merge-strategy`
  (`ancestor` default, `squash`, or `rebase`, with optional `--allow-diverged` when
  Git cannot confirm the approved patch on the target tree), verifies artifacts and removes the worktree.
  Squash and rebase require both integration evidence and a reverse check of the approved patch
  against the target commit. Closing requires a completed submission approved for that task.
- `cancel` and `supersede` preserve history. `prune` reclaims verified terminal worktrees and
  eligible branches, and reports unregistered worktrees for operator review.

A task keeps at most one active device and a session works on one task at a time.
Projects can set `execution.max_active_tasks_per_executor` to cap writable claims.

## 4. Command-line contract

Global options must precede the command. The installed `agenthub` entry point,
`python -m agenthub` and `python agent_hub.py` share the same CLI. Pass `--config FILE`,
`AGENTHUB_CONFIG`, `--project ID`, or `AGENTHUB_PROJECT` explicitly; single-project
inference is never performed. Set `--agent` or `AGENTHUB_AGENT` once to select a registered
identity when the role or default executor does not identify a single Agent.

```text
agenthub [--project ID] [--config FILE] [--state FILE] [--device ID] [--agent ID]
         [--session ID] [--lang en|zh-CN] [--compact] [--text] [--version]
         <command> ...
```

Language resolution order is `--lang` > `AGENTHUB_LANG` > `project.json` `locale` > `en`.
`--compact` emits single-line compact JSON without dropping any fields. `--view summary|full`
is available on `status`, `context` and `show` to trim heavy nested fields for compact agent
context budgets. `--json` is accepted as a hidden no-op for older scripts. `--local` and
`rpc` are internal/trusted interfaces and are not part of the public command table.

The last occurrence of `--spec`, `--progress` or `--result` sets the input. An `@file` for
one of these options is read on the calling device.

### 4.1 Public commands

| Command | Purpose |
| --- | --- |
| `status` | List authorized task summaries and review queues. Filter by assignee, decision or view |
| `start` | Take available work, resume a work handle, or propose paths. `--wait SECONDS` accepts 1–60 |
| `show` | Full task packet plus recent submissions; `--submissions N` (0-50), `--view` |
| `post` | Publish from `--goal` and one or more `--acceptance` values, or use `--spec @file` for a full contract |
| `release` | Return an in-progress task to ready; `--if-expired` requires an expired lease |
| `handoff` | Save progress and transfer a work handle to a registered device or another window |
| `checkpoint` | Store progress, next step and evidence |
| `heartbeat` | Refresh liveness, bind a session and optionally set a lease |
| `submit` | Submit the verified worktree HEAD with `--work`, or report a blocker |
| `review` | Approve or rework one identified submission with `--task` or `--chain` |
| `close` | Verify Git integration for `--task` or `--chain` and remove its worktrees |
| `cancel` | Cancel a task while preserving history |
| `supersede` | Atomically cancel an old task and publish its replacement |
| `prune` | Report or remove terminal worktrees; `--apply` performs removal |
| `decision` | Record or revise the decision that authorizes contracts |
| `audit` | Read the event log; `--limit`, `--entity`, `--action` |
| `schema` | Inspect or validate embedded Draft 2020-12 JSON Schemas (`list`, `show`, `validate`) |
| `doctor` | Run non-mutating config, Git, SQLite and optional `--check-remote` SSH diagnostics |
| `init-project` | Scaffold a local or remote project registration (`--mode local|remote`, `--dry-run`) |
| `chain` | Publish, inspect, or cancel an ordered task chain |

`rpc` exists only for the SSH proxy and is hidden from help, documentation and tests
of the public surface.

### 4.2 JSON envelope

Every public command prints one envelope on success:

```json
{"ok": true, "data": {"...": "..."}}
```

Domain and input errors print to stderr and exit `2`:

```json
{"ok": false, "error": {"code": "task.not_found", "message": "...", "hint": "...", "details": {}}}
```

`hint` and `details` are optional. `--text` prints a human-readable summary or
`[AgentHub] <code>: <message>` (plus `Hint: <hint>` when present) on error.
Unexpected/infrastructure errors exit `1`. Argparse usage errors remain argparse-style
and exit `2`.

Warnings are data, not a second output stream:

```json
{"ok": true, "data": {"warnings": [{"code": "path.overlap.ack", "message": "..."}]}}
```

`post <agent> --spec @task.json --dry-run` uses the same permissions and checks as `post`
against a read-only snapshot of the authority database. It requires an initialized
Schema 7 database. If initialization or migration is needed, use an ordinary
authority command first. A successful preflight returns `id`, `dry_run: true` and
`warnings`. The ordinary `post` checks the current state again in its write
transaction before creating the task and recording the publication event.

### 4.3 Error codes

| Code | Meaning |
| --- | --- |
| `config.invalid` | Registration or execution configuration is invalid |
| `identity.unknown` | Unknown or disabled Agent |
| `identity.device` | Device is unknown or not allowed for this Agent |
| `identity.permission` | Role or ownership does not permit the action |
| `task.not_found` | Task ID does not exist |
| `task.state` | Invalid lifecycle transition or missing prerequisite |
| `task.capacity` | Executor concurrency limit reached |
| `task.session` | Session is missing, mismatched or not yet bound |
| `work.inactive` | The work handle is expired, transferred, or belongs to another session or device |
| `contract.invalid` | Contract shape, naming or declaration is invalid |
| `contract.budget` | Contract or JSON argument exceeds the configured size |
| `dependency.unmet` | A declared dependency is missing, cancelled or not closed |
| `dependency.stale_base` | A standalone task's fixed base lacks a closed dependency's merge commit |
| `chain.not_found` | The requested chain does not exist |
| `chain.state` | The operation requires a different chain state or tail submission |
| `path.overlap` | `allowed_paths` overlap another active contract |
| `path.boundary` | Submitted changes leave the contract path boundary |
| `gate.failed` | A declared numeric gate did not pass |
| `artifact.missing` | A declared artifact is absent or escapes its root |
| `git.error` | Git command, revision or integration check failed |
| `state.corrupt` | Stored JSON or state is unreadable |
| `state.conflict` | Concurrent state change defeated the transition |
| `state.migration` | Database schema is unsupported or migration failed |
| `input.invalid` | CLI argument, JSON argument or session format is invalid |
| `io.error` | Filesystem or SQLite operation failed unexpectedly |
| `internal.error` | Unexpected runtime failure |
| `domain.error` | Compatibility fallback for an unclassified domain error |

## 5. Task contract 2.0

Canonical machine-readable Draft 2020-12 JSON Schemas ship inside `agenthub.schemas`
and can be inspected or validated locally via `agenthub schema`.

`post --goal TEXT --acceptance TEXT` generates the contract, including an auditable
decision and task ID. Repeat `--acceptance` and optionally supply repeatable `--path`,
`--assignee` or `--target-branch`. A brief can be published before its paths are
known. The first writable claim uses the authority's current target branch commit.

Required fields:

| Field | Rule |
| --- | --- |
| `id` | Safe directory name; project pattern when `task_naming` is configured |
| `title` | 1-200 characters |
| `objective` | Non-empty text |
| `assignee` | Enabled Agent with `executor` |
| `decision_key` | Existing decision |
| `base_commit` | 7-64 hex characters, existing Git commit |
| `instructions` | Non-empty array, at most 20 non-empty strings |
| `acceptance` | Non-empty array, at most 20 non-empty strings |
| `allowed_paths` | Non-empty array of `fnmatch` patterns |

Optional fields:

| Field | Default |
| --- | --- |
| `forbidden_paths` | `[]`; forbidden patterns win over allowed ones |
| `depends_on` | `[]`. Standalone dependencies must be closed and their merges must be ancestors of the task base. Chains supply the predecessor automatically |
| `gates` | `[]`; each gate is `{id, metric, operator, threshold, source?}` |
| `artifacts` | `[]`; POSIX paths under `execution.artifact_root` |
| `allow_path_overlap` | Legacy explicit acknowledgement. The standard `start` path queues conflicting work |
| `priority` | `50`; 1-99 |
| `chain_id` | `""`; lineage label, not ordering |

Unknown top-level fields are rejected. Removed 2.4.3 fields (`scope`, `constraints`,
`validation`, `deliverables`, `evidence_requirements`, `blocked_protocol`,
`context_budget`) are preserved only on migrated contracts under `contract.legacy`.

Overlap checks match literal paths against allowed patterns using the same path
matcher as submission. Two glob patterns are compared conservatively by static prefix.

Minimal example:

```json
{
  "id": "TASK-001",
  "title": "Fix parser",
  "objective": "Reject empty input",
  "assignee": "executor",
  "decision_key": "D-1",
  "base_commit": "0123456789abcdef0123456789abcdef01234567",
  "instructions": ["Add validation", "Add a regression test"],
  "acceptance": ["Empty input exits 2"],
  "allowed_paths": ["src/parser.py", "tests/**"]
}
```

The full `submit --result` interface takes explicit evidence. The work-handle form
reads HEAD and the diff on the authority, and accepts optional `--summary`,
`--test`, `--evidence` and `--gate ID=VALUE`. It records supplied tests as evidence
and always enforces declared gates and artifacts.

Full submission result:

- `completed`: `summary`, `commit`, `tests[]`, `evidence[]`, optional `gate_results`.
- `blocked`: `summary`, `blocker`, `decision_needed`, optional `gate_results`.

`submit` computes `gates` and mechanically collects `diff_stats`; clients must not send
a `gates` or `diff_stats` field. A completed submission missing gate results is rejected.
A failed gate is rejected for `completed` and accepted for `blocked`; `review approve`
recomputes the gate result instead of trusting any stored pass flag.

### 5.1 Ordered task chains

`chain post --brief @file` accepts `goal` and ordered `steps`. Each step supplies a
`goal`, a non-empty `acceptance` array, and `paths`. A brief can set a common
`assignee` or `target_branch`, and a step can override its assignee. The authority
reserves the union of step paths on the first claim. A later correction reserves
its additional paths as part of review. When another task or chain already holds
an overlapping reservation, the correction returns `path.overlap` and the chain
stays in review. Retry once the conflicting reservation clears.

`chain post <agent> --spec @chain.json [--dry-run]` takes `id`, `title`, `decision_key`,
`target_branch`, and an ordered `steps` array. Each step is a Task Contract 2.0 object
with `decision_key`, `base_commit`, and `depends_on` supplied by the chain. Project task
numbering and lineage rules apply to the step contracts. The chain ID is a separate
identifier from each step's existing `chain_id` lineage field. Dry-run validates the
batch from a read-only snapshot. Publication validates again and stores the entire
batch in one transaction, starting from the authority's current target branch commit.

A completed step moves to `review`, which indicates that its verified submission awaits
the final chain review. The same transaction records the evidence, clears its claim,
and pins the successor's working base to that exact Git commit. Each successor compares
its changes against its own working base. `start` returns that base as
`task.base_commit` and the preceding commit, summary, tests and evidence under
`task.chain.previous`. The executor can claim `submit`'s `chain.next_task_id` when its
`next_assignee` matches. Failed checks leave the current step in progress. A `blocked`
submission holds the chain until an eligible reviewer requeues the task with
`review --action rework`. A standalone task that depends on a chain step waits for
verified integration of the whole chain.

- `chain show <reviewer> <id>` returns the steps, cumulative diff stats, the last checked
  commit and branch, and `tail_submission_id`. `status.chain_review_queue` contains one
  entry per chain ready for final review.
- `review --chain <id> --action approve --submission-id ID` binds
  approval to the current tail and all checked submissions. A reviewer who executed
  any step is subject to the project's self-review policy. To append a correction,
  use `--action rework --fix @step.json` with the same tail submission ID. The fix inherits
  the preceding commit and the next review covers the entire updated chain.
- After integrating the approved head through Git or a PR, run
  `close --chain <id> [--merge-commit SHA] [--merge-strategy ancestor|squash|rebase]`.
  The default merge commit is the authority's target branch HEAD. Verification uses
  the cumulative chain change. The authority closes all member tasks together before
  cleaning their worktrees. `chain cancel <admin> <id> --reason TEXT` cancels the chain
  and preserves its worktrees and evidence.

## 6. Project configuration

Configuration schema is `1`. The canonical keys are:

```json
{
  "schema_version": 1,
  "project_id": "<project>",
  "locale": "en",
  "devices": {"<authority>": {}, "<client>": {}},
  "agents": {
    "<admin>": {"roles": ["administrator", "decider"], "devices": ["<client>"]},
    "<executor>": {"roles": ["executor"], "devices": ["<authority>", "<client>"]}
  },
  "state_authority": {"host": "<authority>", "database": "<state>", "policy": "single_authority_local"},
  "execution": {
    "repository": "<repo>", "worktree_root": "<worktrees>",
    "artifact_root": "<artifacts>", "default_executor": "<executor>", "target_branch": "main",
    "max_contract_bytes": 16384, "session_policy": "optional"
  },
  "remote": {"enabled": true, "shell": "posix_sh", "ssh_host": "<alias>",
             "project_root": "<root>", "launcher": "<launcher>", "ssh_options": []},
  "instructions": {"common": "AGENTS.md", "<admin>": "<admin.md>", "<executor>": "<executor.md>"},
  "deployment": {"adapter": "ssh_atomic_posix", "managed_files": []},
  "task_naming": {"task_pattern": "TASK-(?P<seq>\\d{3})",
                  "chain_pattern": "CHAIN-(?P<seq>\\d{4})", "seq_digits": 3}
}
```

- `locale`: optional default language (`"en"` or `"zh-CN"`, default `"en"`).
- `execution.max_active_tasks_per_executor`: optional positive integer. Omit it for
  unlimited active windows. Only `in_progress` tasks consume a slot.
  `agents.<id>.max_active_tasks` may set a per-Agent limit within the project limit.
- `execution.default_executor` selects the assignee for briefs. With one enabled
  executor the selection is automatic. `execution.target_branch` can override the
  authority's checked-out branch.
- `execution.max_contract_bytes`: 4096-65536, default 16384.
- `execution.session_policy`: `optional` (default) or `required`.
- `artifact_root` must not be inside `worktree_root`.
- `task_naming` is optional. When present, both patterns must contain a `seq` named
  group; sequence is global, monotonic and never reused. The core does not interpret
  phase/domain/type vocabulary. For complex patterns, configure `task_template`
  and `chain_template` with a single `{seq}` placeholder each.
- Removed 2.4.3 keys are ignored so an older private registration still loads, and
  `doctor` warns when they remain present.
- If an older configuration sets `execution.concurrency` to
  `multiple_tasks_per_executor` without `max_active_tasks_per_executor`, loading fails
  instead of silently reducing concurrency to one.

## 7. State schema 7

New databases are initialized atomically. An empty, identifiable runtime schema initialization
remnant can be completed; unrecognized or populated partial databases require operator recovery.

`status`, `context`, `next`, `show` and `audit` read SQLite fields from a single snapshot.
Opening an up-to-date WAL database with all required indexes needs only a read transaction.
First initialization, version metadata updates and missing index repair still use a write transaction.

`tasks` is 26 columns:

```text
task_id, title, status, priority, assignee, decision_key, base_commit,
branch, worktree_path, contract_json, approved_submission_id,
chain_id, supersedes, superseded_by, created_by, claimed_by,
active_device, claim_session, last_heartbeat_at, lease_seconds,
claim_generation, created_at, updated_at, cancelled_at, cancelled_by,
cancel_reason
```

- `contract_json` is the published contract source of truth. `id`, `title`, `assignee`,
  `decision_key`, `base_commit`, `priority` and `chain_id` are denormalized columns
  for queries. For a chain step, the task row's `base_commit` records the effective working base.
- `submissions` is the execution-result source of truth. `approved_submission_id`
  points at the submission that `review approve` accepted; `close` reads it.
- `checkpoints` stores per-generation progress. `events` is the append-only audit log.
- `decisions` is the current decision snapshot; `decision_revisions` is its history.
- `task_chains` stores workflow state, target and original base. `task_chain_steps`
  stores ordered membership and the checked submission for each step.
- `task_dispatch` stores target selection, effective scopes, chain reservations,
  planning leases and opaque work handles.

### 7.1 Migration

On first open, a Schema 4 database is migrated to Schema 5:

1. Acquire `BEGIN IMMEDIATE`.
2. Copy the database to `state.db.v4-<UTC timestamp>.bak` through the SQLite backup
   API.
3. Create `tasks_v5`; map each old row to `contract_json`; move removed prose fields
   under `contract.legacy`; set `approved_submission_id` for `approved`/`closed`
   tasks; synthesize a submission when an old `result_json` has no history.
4. Drop/rename the table, recreate indexes, run `PRAGMA foreign_key_check`, update
   metadata and commit. Failure rolls back and leaves schema 4 intact.

The Schema 5 to 6 migration takes a write transaction, creates a
`state.db.v5-<UTC timestamp>.bak` SQLite backup, and adds the chain tables.
Schema 6 to 7 backs up Schema 6 with the same convention and adds dispatch state.
Existing tasks, ownership, submissions and audit history are carried forward. To
downgrade, stop the authority and restore the backup matching the older runtime.

## 8. Sessions, leases and concurrency

- A new `start` without a session allocates one. Retain its work handle and resume
  with `start --work ID` or reuse the same explicit `--session`. A bound window
  resumes its own task instead of taking a second.
- A planning handle holds the brief for 30 minutes so two windows do not scope the
  same task. It has no writable worktree. After inspection, use `start --work ID
  --path PATH` to reserve the requested paths and start work. A timed-out planning
  handle can be assigned again.
- The authority serializes ownership and scope reservations with task activation.
  Worktree paths stay private to each task. An overlap waits while its blocker is
  active, pending review or awaiting integration. A running brief can change its
  reservation with `start --work ID --path PATH` if its worktree is clean, its committed
  changes fit the new boundary, and the new range has no conflict.
- `handoff --work ID --to-device DEVICE --summary TEXT --next-step TEXT` saves
  progress and rotates the handle in one transaction. The receiver resumes the same
  worktree with the new handle. `release --work ID --reason TEXT` returns work to the
  queue. An administrator can release a claim under the project's policy.
- `start --wait SECONDS` releases the transaction between polls. It returns a waiting
  reason when blocked or at capacity. Worktrees isolate Git changes. Use the project's
  conventions for shared ports, databases, and external artifacts.

## 9. Routing and deployment

- With remote access enabled, any registered device except `state_authority.host`
  proxies through SSH. `--local` forces local execution.
- Remote clients send bounded UTF-8 JSON over SSH standard input. Upgrade the authority
  before updating its clients. The authority accepts the legacy RPC argument for clients
  on older releases. An SSH failure returns the SSH exit code without a local retry.
- Deployment batch-stages the managed files, expanding `src/agenthub` alongside the
  compatibility shim. It verifies every hash, locks the authority, journals the generation
  being replaced, and self-checks the installed runtime and configuration before publishing
  the rollback generation. A later deployment or rollback recovers an interrupted activation.
  Legacy rollback directories require a complete mapping to the registered destinations.
- `--verify` takes the authority deployment lock and checks the journal before comparing files.
  If activation is pending, run deployment or rollback to recover it before verifying again.
  Verification may create the lock file on an authority that has yet to be deployed.
- Deployment tools protect SQLite state and its companion files. With `--require-idle`,
  preview, verification, deployment and rollback require an empty result from the
  read-only check for unfinished tasks. A missing database is treated as empty for
  first deployment. The check describes state at the time it runs.

## 10. Version and documentation policy

- `src/agenthub/constants.py` `VERSION` (re-exported as `agenthub.VERSION` and
  `agent_hub.VERSION`) is the runtime and wheel metadata source of truth.
- `CHANGELOG.md` must contain `## <VERSION> —` for the current runtime.
- README, project registration docs, SECURITY and templates do not repeat the version.
- `release-files.json` is the exact public file allowlist. The release scanner checks
  the manifest, content and history before publication.
