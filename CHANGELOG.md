# Changelog

## 2.6.3 — 2026-12-31

### Fixed

- Keep the paths proposed with `start --work ID --path PATH` when the executor is at capacity. A waiting window can start with the same handle and scope once a slot opens.
- Skip another window's live planning draft in `next` and `context`, even after a path conflict clears. The owning session and device can still resume the draft.
- Audit the selected checkout even if another AgentHub runtime was already imported. Report an incomplete entrypoint as a structured finding and reject impossible calendar dates in release headings.

### Upgrade notes

Upgrade the installed wheel and verify that `agenthub --version` reports `AgentHub 2.6.3`. Configuration Schema 1 and database Schema 7 are unchanged. No migration is required.

## 2.6.2 — 2026-12-22

### Fixed

- Ignore expired planning scopes when checking whether a task can be claimed. Legacy `claim` no longer starts work with a discarded draft's paths, and `start` can open a fresh draft for the task.
- Reject a chain correction whose expanded reservation overlaps paths already held by other work. The chain stays in review so the reviewer can retry after the conflicting reservation clears.
- Require an exact, dated release heading in the structural audit. Report unreadable sources, Python compile errors and runtime import failures as structured findings.

### Upgrade notes

Upgrade the installed wheel and confirm that `agenthub --version` reports `AgentHub 2.6.2`. Existing Schema 1 registrations and Schema 7 databases work without migration.

## 2.6.1 — 2026-12-18

### Fixed

- Release a planning draft's proposed scope when its window releases the draft or its 30-minute planning lease expires. A later window starts a fresh planning session for the task, can choose a different scope, and is not blocked by the discarded proposal.
- Extend a running chain's path reservation immediately when `chain review --action rework --fix` appends a correction. Other tasks that try to claim the correction's new paths wait for the chain instead of starting first.
- Reject `handoff` and legacy `claim` requests that target a session already holding a live planning draft. A session cannot be assigned unrelated in-progress work alongside its draft, so the draft remains reachable from its own window.

### Upgrade notes

Configuration stays at Schema 1 and the database stays at Schema 7. No migration or command change is required. Existing registrations, queued work, worktrees, and 2.6.0 state databases remain compatible. Update the installed wheel and check `agenthub --version` reports `AgentHub 2.6.1`.

## 2.6.0 — 2026-12-08

- Publish a task from a goal and acceptance criteria. Start and resume work with one window binding, submit its Git HEAD, and transfer progress and ownership together.
- Run independent tasks across windows without a default concurrency ceiling. Queue overlapping paths and keep each chain ordered.
- Use `status` for review queues and the unified `review` and `close` endpoints. The older entry points are available as migration aliases outside the standard help.
- Upgrade the authority first. Schema 7 adds dispatch state and backs up the earlier SQLite schema before migration. Explicit project concurrency limits still apply.

## 2.5.5 — 2026-12-08

### Added

- Publish a task chain in one transaction with `chain post` and preview it with `--dry-run`. Checked steps hand their commit and evidence to the next assignee. Review or append a correction at the end, then verify the cumulative Git integration and close all steps together.
- Wait for a ready task with `next --available --wait SECONDS`. Move an in-progress claim to a new window with `handoff --to-session` after recording a checkpoint.

### Fixed

- Report the capacity limit when `next --available` has no free slot for the executor.
- Skip standalone tasks whose fixed base lacks integrated dependencies. A named claim reports `dependency.stale_base` with the missing commits and guidance to replace the contract.

### Upgrade notes

Configuration stays at Schema 1. Upgrade the authority before its clients. On first open, SQLite Schema 5 is backed up and upgraded to Schema 6. Schema 4 databases go through the existing Schema 5 migration and keep both backups. To run an older authority, stop the new runtime and restore the backup for the schema that the older runtime reads.

## 2.5.2 — 2026-12-05

### Fixed

- Read task queries from a single SQLite snapshot. A fully prepared authority database can serve these queries while another connection holds the write lock.
- Compare literal paths against glob patterns using the same matcher as submission validation. Keep conservative overlap checks between two glob patterns.
- Forward the same option forms accepted by the local CLI over SSH. Read only the final JSON option's `@file` on the calling device.
- Serialize deployment verification with activation and rollback. Verification reports interrupted activation even when every deployed file hash matches. Apply `--require-idle` consistently to previews, verification, deployment and rollback.

### Changed

- Share ready-task selection across `next`, `context` and automatic `claim`. Build summary task packets without loading history or probing worktrees for fields absent from that view.

### Upgrade notes

Configuration Schema 1 and SQLite Schema 5 remain compatible. Upgrade the authority before its clients. The authority accepts legacy RPC payloads. If verification reports an interrupted deployment, run deployment or rollback to recover it before verifying again.

## 2.5.1 — 2026-12-02

### Fixed

- Serialize task ownership checks with worktree cleanup, reject worktrees from other repositories, and reclaim residual branches after verified integration. Keep unregistered worktrees visible in the prune report.
- Initialize SQLite in one transaction. Repair identifiable empty Schema 5 initialization remnants and reject unrelated or unrecognized databases before changing them.
- Verify that the current task owns its approved completed submission. Compare lease expiry against the UTC deadline and require a valid timestamp for expired-lease release.
- Apply the same authority-side case matching to path overlap and submission checks. Verify squash and rebase against the target tree as well as Git integration evidence.
- Send remote RPC requests over SSH standard input to support long Windows requests and preserve Unicode. Process client `@file` arguments consistently.
- Retain the previous deployment through failed transfers, serialize activation, and recover interrupted replacement from a journal. Require a successful state query with `--require-idle` and reserve SQLite files for state maintenance.
- Share offline schema validation with the runtime. Improve missing-program diagnostics and generate authority paths for the selected platform when scaffolding a remote registration.

### Upgrade notes

Upgrade the authority to 2.5.1 before its clients. The new authority continues to accept the older RPC argument format. Configuration Schema 1 and SQLite Schema 5 remain compatible. A deploy, verify or rollback leaves SQLite data untouched. The deployment script rejects `--reset-state`. Legacy backup directories require a complete mapping to the registered destinations before automatic rollback. Git verification can require an audited `--allow-diverged` when conflict edits changed the approved patch.

## 2.5.0 — 2026-11-30

### Added

- Modularized the monolithic single-file runtime into the zero-dependency `src/agenthub/` package with PEP 561 `py.typed` markers, `python -m agenthub` execution, and a root `agent_hub.py` compatibility shim.
- Bilingual i18n catalog (`en` default and `zh-CN`) resolved via `--lang` > `AGENTHUB_LANG` > `project.json` `locale` > `en`, forwarded cleanly over SSH RPC.
- Five embedded JSON Schema Draft 2020-12 definitions (`task-contract`, `project-config`, `checkpoint`, `submission`, `cli-envelope`) and the `schema list|show|validate` command with zero external schema dependencies.
- `init-project` scaffolding command (`--mode local|remote`, `--dry-run`, `--force`) and read-only `doctor` diagnostic command (`--check-remote`), plus explicit `AGENTHUB_CONFIG` environment selector support.
- ACI-oriented output controls: global `--compact` single-line lossless JSON, `--view summary|full` on `status`/`context`/`show`, and actionable `error.hint` recovery guidance.
- Harness Engineering Git verification: mechanical `diff_stats` telemetry collected on `completed` submissions (rejecting client-supplied `diff_stats`) and `close --merge-strategy ancestor|squash|rebase` with `--allow-diverged` audit provenance.
- `ruff` and `mypy --strict` quality configuration in `pyproject.toml` and CI `quality` job.

### Changed

- Default runtime errors and `--text` labels switched from hardcoded Chinese to canonical English while retaining full `zh-CN` support via `--lang zh-CN`, `AGENTHUB_LANG=zh-CN`, or `locale: "zh-CN"`.
- `scripts/deploy_project.py` automatically expands `src/agenthub/` package files alongside `agent_hub.py` with per-file SHA-256 verification and renames staging directories from `staging-v23`/`staging-v23-previous`/`activate-v23.ps1` to `staging`/`staging-previous`/`activate.ps1` (retaining one-time `--rollback` fallback to `staging-v23-previous`).
- `scripts/audit_agenthub.py` validates all `src/agenthub/**/*.py` modules and checks `templates/project.example.json` against `project-config.v1.schema.json`.
- `scripts/smoke_project.py` exercises `doctor` during isolated smoke verification.

### Upgrade notes

Database schema remains `5` and configuration schema remains `1`. Existing `2.4.5`/`2.4.6` registrations and SQLite databases continue working without migration. Scripts that previously matched Chinese `--text` strings should pass `--lang zh-CN` or consume JSON output. When deploying to remote authorities via `scripts/deploy_project.py`, legacy `"source": "../../agent_hub.py"` entries expand automatically into the sibling `agenthub/` package directory.

## 2.4.6 — 2026-11-20

### Added

- `post --dry-run` validates a contract against a read-only snapshot of the authority's schema 5 database. It uses the same rules and warnings as `post`; publication checks them again in its write transaction.
- GitHub Releases can distribute a pure Python wheel with an `agenthub` entry point. Install or upgrade with a package tool such as `uv`, and pass the existing private registration through `--config`.

### Changed

- `--text status` shows the device and session for in-progress tasks. The `show`, `next` and `context` text views include the authority worktree and the next step from the current claim's checkpoint. `handoff` returns the target device and session.
- An executor can release their claim only from its active device. Administrators retain the ability to release another executor's claim.

### Upgrade notes

Existing 2.4.5 registrations and schema 5 databases work with the new runtime. Update the authority runtime before using `post --dry-run` through SSH. Installing the wheel updates only the local CLI.

## 2.4.5 — 2026-10-30

### Breaking

- The public command surface is now 18 commands. `init` and `claim-next` are removed; every command opens or migrates state. `claim <agent> [task_id]` claims a named task, or the next available task when the ID is omitted. `rpc` is a hidden transport interface.
- Every command defaults to one JSON envelope: `{"ok": true, "data": ...}` on success and `{"ok": false, "error": {"code": ..., "message": ...}}` on stderr. `--text` renders a human view; `--json` is a hidden no-op for older scripts. Warnings are returned in `data.warnings`, not written as a second stderr JSON object.
- Task contracts use the 2.0 field set. Required: `id`, `title`, `objective`, `assignee`, `decision_key`, `base_commit`, `instructions`, `acceptance`, `allowed_paths`. Optional: `forbidden_paths`, `depends_on`, `gates`, `artifacts`, `allow_path_overlap`, `priority`, `chain_id`. `scope`, `constraints`, `validation`, `deliverables`, `evidence_requirements`, `blocked_protocol` and `context_budget` are no longer accepted on new contracts; migrated contracts keep them under `contract.legacy`.
- Database schema is 5. `tasks` is 26 columns; `contract_json` is the contract source and `submissions` is the execution-result source. `tasks.result_json` and the nine list columns are removed. Schema 4 is migrated automatically after a `state.db.v4-<UTC timestamp>.bak` backup. Schema 5 is not readable by 2.4.3; restore the backup to downgrade.
- `status` and `show` restrict an Agent with `executor` and no review role to its own tasks. An Agent with `decider` or `administrator` sees all tasks.
- `context` no longer returns the `overview` list or a full `tasks` array. It returns one `focus` packet, `review_queue`, `counts`, recent `decisions`, `excluded` and concurrency information. Use `status` for the task list.
- `--config`, `--project` or `AGENTHUB_PROJECT` must select a registration. The old single-project inference is removed.

### Added

- Stable error codes and `--text` rendering for every public command. `--version` prints the runtime version without loading configuration.
- `tasks.contract_json`, `tasks.approved_submission_id`, `execution.max_active_tasks_per_executor` (1-32, default 1) and `execution.max_contract_bytes` (4096-65536, default 16384).
- Automatic schema 4 to 5 migration with a SQLite backup, foreign-key check and synthetic submission preservation when an old `result_json` has no history.
- `audit --entity` and `audit --action` filters; `show --submissions N` (default 3, maximum 50).

### Changed

- Concurrency is one numeric setting. `execution.concurrency` is obsolete and ignored, except that `multiple_tasks_per_executor` without `max_active_tasks_per_executor` is rejected rather than silently reduced to one.
- `task_naming` is a generic pattern/sequence policy. The core no longer interprets `phase`, `domain` or `type`; `enum_description`, `phase_domains` and `domain_types` are ignored.
- `docs/SPEC.md` is the single mechanism specification. README files are quickstarts; the control-plane operating-standard document is folded into the specification. The runtime version is no longer repeated in README, SECURITY, registration or template titles.
- Tests share `tests/support.py`; the old fixture module and the `claim-next`/`init` cases are removed. Cross-version tests are replaced with schema migration and v4-backup rollback tests.

### Removed

- `init`, `claim-next`, the old contract prose fields, `execution.concurrency`, `execution.isolation`, `task_naming.enum_description`, `task_naming.phase_domains`, `task_naming.domain_types`, `agenthub_version`, `project_name`, `workflow`, `messaging_transports` and `lark_workflow` from the canonical template. Older registrations that still contain these optional keys load, but the keys are ignored.

### Upgrade notes

Back up SQLite state in an SQLite-aware way before the first 2.4.5 command. The first command migrates schema 4 to 5 and writes `<state>.v4-<UTC timestamp>.bak`; keep that backup until the new state is proven. Schema 5 cannot be opened by 2.4.3. Remove the obsolete registration keys and update role instructions that mention `init` or `claim-next`. This release does not deploy or migrate any private project automatically.

## 2.4.3 — 2026-10-26

### Added

- Roles are additive, so one Agent may hold `decider` and `executor` (optionally `administrator`) without a second identity. For such an Agent, `context` returns one workbench with `role_mode: hybrid`: `tasks` is the session-scoped execution focus, `overview` lists active work in the Agent's decision scope, and `review_queue` lists `blocked`/`review` tasks. A second window of the same Agent can therefore review work submitted by the first, while `next` remains execution-focused.
- `agents.<id>.self_review` accepts `allow` (default) or `forbid` on an Agent that has both an execution and a review role. A self-approval or self-rework is recorded as `self_review: true` in the review event and exposed by `latest_review`; `forbid` rejects both actions until another Agent with review permission acts.
- `context` now includes `review_queue` for decider-only Agents as well. `context` and `next` are otherwise unchanged for single-role Agents.

### Fixed

- `show` no longer treats an Agent that is both executor and reviewer as an executor-only identity. The restriction to assigned tasks now applies only when the Agent has `executor` and no `decider`/`administrator` role.
- `close` clears `claimed_by` and preserves the executor in the `task.close` event, matching the invariant that a terminal task has no current claimant.
- Configuration validation rejects non-array or empty-string `roles`/`devices`, an invalid `self_review` value, and a `self_review` key on an Agent without both an execution and a review role, instead of failing later with a misleading error or silently ignoring the policy.
- The structural audit ignores local tool and OS metadata under a private registration (`.zcode`, `.git`, `__pycache__`, `.DS_Store` and `*.pyc`) instead of reporting it as an unexpected mirror. Every other undeclared file is still rejected, so real business-code mirrors remain visible.
- Removed the project-specific `Codex` wording from the core `context` payload and the control-plane operating standard; core text is now role-neutral.

### Changed

- Version 2.4.3. `context` adds `role_mode`, `overview`, `review_queue` and (for dual-role Agents) a `self_review` block. Existing `tasks`, `excluded`, `concurrency` and `decisions` fields retain their shape.

### Upgrade notes

Configuration schema 1 and database schema 4 are unchanged. No column is added and no state migration is required: the self-review marker lives in the existing review event detail, so an older runtime can still read the state. Existing Agents default to `self_review: allow`, preserving 2.4.2 behavior; set `agents.<id>.self_review: forbid` when an independent reviewer is mandatory. The 2.4.2 contract rules continue to apply. Bump the private registration's `agenthub_version` to 2.4.3.

## 2.4.2 — 2026-10-23

### Added

- Task contracts accept an optional `depends_on` array. `claim` and `claim-next` refuse a task until every dependency is `closed`; `next` and `next --available` skip it and report `dependencies_unmet`. Posting rejects a dependency that does not exist, is cancelled, or is the task being superseded. A packet reports `dependencies.stale_base` when a closed dependency's merge commit is not contained in the task's `base_commit`.
- `post` and `supersede` compare the new contract's `allowed_paths` with every active task. Overlaps are rejected unless the tasks are serialized by `depends_on` or the contract sets `allow_path_overlap: true`; an explicit acknowledgement is stored in the `task.post` event. Glob patterns are compared by their static prefix, conservatively.
- Contract `gates` (`id`, `metric`, `operator`, `threshold`, optional `source`) and submission `gate_results`. A completed submission must provide every declared gate; the runtime computes pass/fail and rejects `completed` when a required gate fails, directing the executor to submit `blocked`. `review approve` recomputes the gates.
- `execution.artifact_root` and contract `artifacts` (relative POSIX paths). `submit` and `close` verify that every declared artifact exists; `close` refuses before removing the worktree. The root may not be inside `worktree_root`.
- `status --decision <key>` filters by decision; `status` and `show` expose `chain_id`, `depends_on`, dependency state, gate status, `supersedes` and `superseded_by`.
- `supersede` and `cancel` warn on stderr when an active task still depends on the affected task.

### Fixed

- `close` printed its success message twice.

### Changed

- `status` text puts the task ID first and the priority in parentheses, then prints `chain=`, `decision=`, `deps=`, `blocked_by=` and `gates=`. Scripts that parse the text form should use `--json`.
- Version 2.4.2. `chain_id` is documented as a lineage label; ordering is expressed by `depends_on` and grouping by `decision_key`.

### Upgrade notes

Configuration schema 1 and database schema 4 are unchanged. `depends_on_json`, `gates_json`, `artifacts_json` and `allow_path_overlap` are added in place; older runtimes ignore them and existing contracts keep their behavior.

Before posting new contracts, check that their `allowed_paths` do not overlap an active task unless they are sequenced with `depends_on` or explicitly acknowledged with `allow_path_overlap: true`. Set `execution.artifact_root` only if contracts will declare `artifacts`. A contract that declares `gates` must submit measured `gate_results`; a failed gate is a `blocked` submission, not a completed one. Bump the private registration's `agenthub_version` to 2.4.2.

## 2.4.1 — 2026-10-22

### Added

- An executor window can declare `--session <id>` (or `AGENTHUB_SESSION`). A claim records the session, and `checkpoint`, `submit`, `handoff` and `release` reject a different window of the same executor identity. Session is caller-declared workflow metadata, like agent and device, not a credential.
- `heartbeat <agent> <task_id> [--lease-minutes N]` refreshes `last_heartbeat_at` without writing a checkpoint. It is also the only command that binds a session to an existing `in_progress` claim, so a long task can adopt isolation after an upgrade without being released. An administrator may bind an unbound claim on the executor's behalf; a bound claim still requires the matching session.
- `execution.session_policy` accepts `optional` (default) or `required`. In `required` projects, `claim` and `claim-next` need a session, and an unbound claim must be bound by `heartbeat` before checkpoint/submit/release.
- `next` and `context` accept a session. With one, they show the tasks that session owns and then unclaimed ready work. Without one, `optional` projects keep the old selection for legacy unbound claims but skip every session-bound task and list it under `excluded`; `required` projects show only ready work. A window is never handed another window's in-progress task by default.
- `claim` and `claim-next` accept `--lease-minutes N` (0-10080). A lease expires relative to the last heartbeat; expiration is reported as `lease_expired` and never triggers an automatic release. `release --if-expired` lets an administrator free only an expired claim.
- `status` and task packets expose `claim_session`, `claim_generation`, `last_heartbeat_at` and a `lease` block. A re-claimed task exposes only checkpoints from the current claim as `checkpoint`; earlier rounds move to `previous_checkpoint`.

### Fixed

- `close` now commits the `closed` state and its audit event before removing the worktree or branch. A cleanup failure leaves a closed task for `prune` instead of deleting files and then rolling the state back. It also verifies that the worktree HEAD equals the approved commit.
- Task IDs are resolved as a single directory name under `execution.worktree_root`; `.`, `..`, leading dots and path separators are rejected even when a custom `task_naming` pattern would accept them.
- Corrupt JSON in task, checkpoint, submission, review or audit state is reported as `HubError` with the failing field instead of a `JSONDecodeError` traceback. Invalid configuration section types and invalid naming regexes are rejected at load time.
- `task_packet` reports an unreadable worktree as `worktree: {error: ...}` instead of failing `show`/`next` during a concurrent cleanup.
- `checkpoint.evidence` rejects blank strings; `audit --limit` is bounded to 1-1000; Git revisions and target branches are validated before use.
- `scripts/smoke_project.py` no longer hides the original failure behind an `UnboundLocalError` in its cleanup path.

### Changed

- Version 2.4.1. `templates/project.example.json` documents `execution.session_policy`; the registered Merman project sets it to `required` and uses `p00-download` / `p02-forecast` as window sessions.
- `README.md`, `README.zh-CN.md`, `docs/PROJECT_REGISTRATION.md`, `docs/CONTROL_PLANE_OPERATING_STANDARD.md`, `AGENTS.md` and the project role instructions document session ownership, heartbeat, lease warnings and migration.
- Remote RPC carries the session in its payload so a client window keeps its identity on the authority host.

### Upgrade notes

Configuration schema 1 and database schema 4 are unchanged. New columns (`claim_session`, `last_heartbeat_at`, `lease_seconds`, `claim_generation`, `checkpoints.generation`) are added in place; older runtimes ignore them. Existing configurations without `execution.session_policy` keep `optional`, so session-less commands behave as before.

To make a project session-safe, set `execution.session_policy` to `required`, deploy 2.4.1, and bind each running claim once with `heartbeat --session <id>`. Deploy while long tasks are in flight: deployment does not touch the SQLite state, and the runtime swap is covered by `tests/test_upgrade.py`. Do not use `--require-idle` for that upgrade. Bump the private registration's `agenthub_version` to 2.4.1.

## 2.4.0 — 2026-10-21

### Added

- An executor may hold more than one in-progress task when the project enables it. `execution.concurrency` accepts `one_active_task_per_executor` (default) or `multiple_tasks_per_executor`; the latter requires `execution.max_active_tasks_per_executor` (1-32), and an executor may lower its own limit with `agents.<id>.max_active_tasks`. Only `in_progress` tasks consume a slot; `blocked` and `review` do not.
- `next --available` returns the highest-priority ready task not yet claimed, and `claim-next` selects and claims one atomically. Multiple windows using the same executor identity therefore receive distinct tasks without a separate window ID.
- `release` returns an `in_progress` task to `ready` without deleting its worktree or branch. The current executor may release its own task from any device it is allowed to use; an administrator may release any task. This is the recovery path for a closed or crashed window.
- `status --mine` and `status --assignee <id>` filter the task list by executor.
- `next`, `context` and `claim-next` report `concurrency: {active, limit}`.
- `tests/test_concurrency.py` covers the default guard, multiple tasks, limits and per-agent overrides, `next --available`, `claim-next` (including four concurrent processes), `release` permissions, `status` filters and rollback on audit failure. `tests/test_upgrade.py` adds a cross-version case where an older runtime holds one task while the new runtime claims a second.

### Fixed

- `close` read the task before its write transaction, so a concurrent cancel, supersede or second close could act on stale state. The whole operation now runs under `BEGIN IMMEDIATE` with a conditional `approved` update and explicit rollback.
- `checkpoint`, `submit`, `review` and `decision` now roll back explicitly on failure instead of relying on connection close.
- `next`, `context`, `claim` capacity checks and `status` use `priority, created_at, task_id` ordering, so equal-priority tasks are deterministic.
- `load_config` now validates `execution.concurrency`, `execution.isolation`, `max_active_tasks_per_executor` and per-agent `max_active_tasks`; they were previously ignored.
- The structural audit now checks the template's execution settings, requires every enabled executor to have an `instructions` mapping, and rejects instruction keys that are neither `common` nor a registered agent.

### Changed

- Version 2.4.0. `templates/project.example.json` documents the new execution fields. The registered project enables multiple tasks with a limit of four.
- `README.md`, `README.zh-CN.md`, `docs/PROJECT_REGISTRATION.md`, `docs/CONTROL_PLANE_OPERATING_STANDARD.md`, `AGENTS.md` and the project role instructions describe the new commands and recovery path.
- `tests/test_publication.py::test_unregistered_core_passes_audit` skips when a private registration is present; CI still runs it in a core-only checkout.

### Upgrade notes

Configuration schema 1 and database schema 4 are unchanged: no new columns, no destructive migration. Existing configurations without the new keys keep the one-task-per-executor behavior. To enable concurrency, set `execution.concurrency` to `multiple_tasks_per_executor` and `execution.max_active_tasks_per_executor` to the desired limit; optionally set `agents.<id>.max_active_tasks` to lower an individual executor's limit.

Deploy the 2.4.0 runtime before invoking `claim-next`, `next --available` or `release`; older runtimes do not know those commands and will reject them. Change `agenthub_version` in the private registration to 2.4.0, as the structural audit requires the registration and runtime to agree.

## 2.3.4 — 2026-10-15

### Fixed

- A deployment could land the launcher non-executable and take the authority down with it. The launcher is invoked as `./.agenthub/agenthub.sh`, its mode after a deploy is the source mode masked by the remote umask, and nothing in the repository called `chmod`. The registration's launcher is a local, Git-ignored file — it has no recorded mode — while the only tracked launcher artifact, `templates/agenthub.posix.sh.tmpl`, is `100644`; so rebuilding a registration from the template without an explicit `chmod +x` produced a deployment that broke every proxied command. The staged launcher is now made executable before it is moved, so it lands correct and there is no window.
- The POSIX adapter never cleared its staging directory, unlike the Windows one. A file left by a crashed run is truncated in place by `scp`, which does not reset an existing file's mode, and the following `mv` would carry that stale mode into place.
- A hash mismatch surfaced only as a `CalledProcessError` traceback. The check now names the offending file, and a failed activation reports what the authority said instead of a traceback.

### Added

- The generation being replaced is retained under `staging-v23-previous`, and `--rollback` restores it: a documented manual procedure becomes a command.
- A post-swap compatibility self-check. The deployed runtime is made to load the deployed configuration — the only pair of managed files that constrain each other — and the launcher is confirmed executable. If it fails, the previous generation is restored automatically and the staging directory is left for inspection. That is what makes a file-by-file replacement safe in effect: an intermediate state either works, or is detected and undone.
- A deployment reports in-flight tasks by reading the state database read-only, and `--require-idle` refuses to deploy while any exist. The default is to report and proceed, because a task provably continues across a deployment.
- `deploy_project.py --verify` now covers `windows_cmd` as well as `posix_sh`.
- `tests/test_upgrade.py` asserts the deployment scripts' ordering properties for both adapters — every hash check before every replacement, a read-only verify script, rollback only from the retained generation, the launcher executable before it lands — and adds two cross-version tests that take the previous release's runtime out of Git history, claim a task with it, finish that task with the checked-out runtime, and confirm the previous runtime can still read state the current one wrote.

### Changed

- `--dry-run` also reports the in-flight tasks, so it now contacts the authority. It remains read-only.

### Upgrade notes

Configuration schema 1 and database schema 4 are unchanged: no new columns, no destructive migration, no change to CLI parameters or fnmatch semantics. Update the private configuration's `agenthub_version` to 2.3.4 — the audit requires the registration and the runtime to agree.

A deployment now retains one previous generation, and the next deployment replaces it, so `--rollback` undoes the most recent deployment only. The state database is still never part of a deployment; backing it up remains a separate, SQLite-aware step.

The `windows_cmd` verification path and the Windows activation changes are covered by script-level tests only and have not been exercised against a real Windows authority.

See `docs/PROJECT_REGISTRATION.md`, section "Upgrading an existing registration", for the full runbook.

## 2.3.3 — 2026-10-15

### Fixed

- Cleared the Git ownership check for the directory each command actually uses. On a host whose checkout owner differs from the running uid — an NTFS-3G mount with `user_id=0`, for example — every command inside a task worktree failed with `detected dubious ownership`, and no configuration could make the runtime trust the path: `safe.directory` matches an exact path only, never a glob, and clearing the main repository does not cover its worktrees.
- Made `claim` atomic. It read the new worktree after committing `in_progress` and had no rollback, so a Git failure there left the task permanently claimed, tripped the executor's one-active-task guard and could not be cancelled. The read now happens inside the transaction, and a failure leaves the task `ready` with its worktree reusable by the retry.
- Allowed an administrator to cancel `in_progress` and `approved` tasks. Both states previously had no exit: a wedged `in_progress` task could not be cancelled, and an `approved` task whose merge will not happen could be neither reworked nor closed. A forced cancellation records the previous status, the executor and `forced` in the event log; executors still cannot cancel anything.

### Added

- `prune` (administrator) reclaims the worktrees that cancelled and superseded tasks leave behind, which previously leaked with no way to collect them. It reports candidates by default and removes only under `--apply`; worktrees of live tasks and worktrees holding uncommitted changes are skipped, a directory Git does not recognise as a worktree is never deleted, and stale registry entries are cleared with `git worktree prune`.
- `deploy_project.py --verify` compares the registry sources against the deployed files by hash and exits non-zero on drift, which the local static audit cannot see. Implemented for `posix_sh`; a `windows_cmd` authority reports it as unsupported rather than pretending to check.
- Structural audit checks for the naming catalogue: the `enum_description` `PHASE`, `DOMAIN` and `TYPE` strings must name exactly what `phase_domains` and `domain_types` enforce, and a lingering `seq_offset` — a key the runtime never read — is reported.

### Changed

- `templates/project.example.json` drops `seq_offset`, which implied control over task numbering while the sequence is always `max(existing)+1`, and its `enum_description` now agrees with its own maps (`P00/P99`, `GOV/TASK/SEC`). `domain_types` still lists vocabulary the template does not enable.
- `workflow` is validated; the only supported value is `decision_first`. `project_name` stays descriptive metadata, and configuration-level `instructions` is read by the structural audit rather than the runtime.

### Upgrade notes

Configuration schema 1 and database schema 4 are unchanged: no new columns, no destructive migration, no change to CLI parameters or fnmatch semantics. Update the private configuration's `agenthub_version` to 2.3.3 — the audit requires the registration and the runtime to agree.

The audit is stricter: a registration whose naming catalogue advertises phases or domains its maps do not declare, or that still carries `seq_offset`, now fails it. Existing valid checkpoint events after the latest claim or handoff remain usable.

Cancelling `in_progress`/`approved` is an administrator escape hatch for a task that would otherwise be stuck, not an ordinary workflow step. `prune` changes nothing without `--apply`, so a first run is always a safe report.

Reading task state: a submission's payload is `submissions[0].result`, not `task.commit`. `worktree_path` is where the task's worktree lived and is retained as history after close, while the live state is the `worktree` block, which is absent once the directory is gone.

## 2.3.2 — 2026-10-10

### Fixed

- Unified task contract validation and insertion for post and supersede, including required arrays, priority, context budget, naming catalogues, decisions, base commits, global sequences and active chains.
- Kept replacement insertion, cancellation and audit events within one transaction; failed replacements preserve old tasks and do not consume sequences.
- Routed remote clients by registered device and Authority identity on Windows and POSIX, with no local fallback on SSH failure.
- Checked both ends of renames and preserved UTF-8 paths and special characters using NUL-separated Git output.
- Required a checkpoint in the current execution phase before ordinary device handoff; administrator recovery retains an explicit audit trail.

### Added

- A complete Simplified Chinese README with reciprocal language links.
- Regression tests for invalid contracts, transactional failure, routing, path boundaries, fresh checkpoints and schema-4 state compatibility.

### Upgrade notes

CLI parameters, configuration schema 1, database schema 4 and existing fnmatch semantics remain unchanged. No new database columns or destructive migration are introduced; historical task and checkpoint data is preserved.

Pause Authority activity and back up SQLite state before upgrading. Update the private configuration's agenthub_version to 2.3.2, then run the audit and isolated smoke check. Existing valid checkpoint events after the latest claim or handoff remain usable; otherwise save a new checkpoint before ordinary handoff. Administrators other than the executor may recover unavailable devices with a non-empty handoff note; missing checkpoints are recorded.

Incomplete replacement contracts, reused sequences and renames involving forbidden paths that previously slipped through validation are now rejected. The fixes do not turn the control plane into an OS sandbox. Public releases do not automatically deploy to private projects.

## 2.3.1 — 2026-10-10

- Initial public core-only snapshot: task lifecycle, role/device permissions, isolated Git worktrees, SQLite state, SSH adapters and generic templates.
- Added explicit release allowlisting, redacted publication checks, Gitleaks, Windows/Linux CI and deployment/security guidance.
