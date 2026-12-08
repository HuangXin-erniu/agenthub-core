# AgentHub project registration standard

## Boundary

AgentHub core owns role semantics, lifecycle, permissions, contract validation, state
schema and the JSON envelope. A project registration owns every concrete identity and
piece of infrastructure.

| Core concept | Project-defined value |
|---|---|
| project selector | `project_id` |
| default locale | `locale` (optional: `en` or `zh-CN`) |
| Agent identity | keys under `agents` |
| device identity | keys under `devices` |
| authority host | `state_authority.host` |
| repository and worktrees | `execution.*` |
| SSH and operating system | `remote.*` |
| local role instructions | `instructions.*` |
| deployed adapter files | `deployment.managed_files` |
| task/chain naming | `task_naming` (optional, generic) |

No concrete value from one registration may appear in core source or another
registration.

## New project checklist

You can scaffold a registration directly with `agenthub init-project`:

- **Single-machine multi-window (`--mode local`)**:
  ```sh
  agenthub init-project <project_id> --dir projects/<project_id> --mode local --repo <repo_path>
  ```
  Generates a minimal `remote.enabled: false` registration, role markdowns, and a local
  convenience wrapper (`agenthub-local.sh` / `agenthub-local.cmd`) pre-bound to `--config`
  and `--device local` (without bypassing explicit project selection).
- **Authority + SSH client (`--mode remote`)**:
  ```sh
  agenthub init-project <project_id> --dir projects/<project_id> --mode remote --ssh-host <alias> --repo <repo_path>
  ```

  Pass authority-side absolute paths for the selected `--shell`. For deployment, place the
  registration under `projects/<project_id>` in the Core source checkout.

Manual checklist (or customization after `init-project`):

1. Copy `templates/project.example.json` to a private
   `projects/<project_id>/project.json`. Registrations are Git-ignored; never force-add
   them to the public repository. Replace every placeholder, including object keys.
2. Choose stable Agent IDs and map each to generic roles: `administrator`, `decider`
   and/or `executor`. Roles are additive.
3. Register every authority/client device and restrict each Agent to allowed devices.
4. Select one authority-local state database and one canonical Git repository.
5. Select a worktree root outside cloud-synchronized control-plane storage. Set
   `execution.artifact_root` only if contracts will declare `artifacts`; it must not
   be inside the worktree root.
6. For remote setups, configure SSH alias, strict options and `remote.shell` as
   `windows_cmd` or `posix_sh`; set the matching `deployment.adapter`.
7. Create `AGENTS.md`, role files and an OS-specific launcher from `templates/`.
8. Declare every deployed file in `deployment.managed_files`, including README and
   role files. Pointing `"source": "../../agent_hub.py"` automatically expands and
   hash-verifies the `src/agenthub` package alongside the compatibility shim.
9. Set `execution.default_executor` when several Agents execute tasks. Leave the
   concurrency limit unset for unrestricted windows, or set a project or Agent limit.
10. Run `agenthub --config projects/<project_id>/project.json --device <device> doctor`,
    `python scripts/audit_agenthub.py`, and tests, then deploy without resetting state.
11. Run the authority-host smoke test before production tasks. It clones the
    repository into a temporary directory and uses disposable state and worktrees; it
    never runs the private launcher.

The mirror check ignores local tool and OS metadata under the registration directory:
`.zcode`, `.git`, `__pycache__`, `.DS_Store` and `*.pyc`. Every other undeclared file is
reported as `mirror:unexpected`.

## Configuration

See [the specification](SPEC.md#6-project-configuration) for the canonical key set and
defaults. Removed 2.4.3 keys are ignored for compatibility, but a new registration
must not include them (`doctor` warns if any remain).

## Sessions, concurrency and long tasks

`start` binds work to a session. Retain its work handle within the window or set
`AGENTHUB_SESSION` once for that window. An existing unbound legacy claim can be
bound with `heartbeat`:

```sh
agenthub --session <window_id> heartbeat <executor> <task_id>
```

Each task keeps its own worktree, branch and active device. `start` selects the next
available task. `release --work ID` returns a stuck in-progress task to `ready`
while preserving the worktree. Only `in_progress` tasks consume a configured slot.
Explicit limits already stored by a project continue to apply. Remove the
project or Agent setting to use the unlimited default at that level.

Use `start --wait 60` in an active window to wait for an assigned step. Transfer
work using `handoff --work ID --to-device DEVICE --summary TEXT --next-step TEXT`.
The destination can be another window on the same device.

## Upgrading a registration

1. Back up the authority SQLite database in an SQLite-aware way.
2. Install the runtime and update role instructions for the current command surface.
3. The first state-opening command adds dispatch state in Schema 7. Schema 5
   first migrates to 6. Earlier migrations keep their corresponding backups.
4. Remove obsolete optional keys and run `doctor` + audit + tests.
5. Deploy with `scripts/deploy_project.py` (supports legacy `../../agent_hub.py` entries
   by expanding `src/agenthub` automatically), then run `--verify` and the authority
   smoke test. Deployment never touches state.

To roll back, stop the authority, restore the backup matching the older runtime's
schema, and start that runtime. A Schema 6 backup is named `<state>.v6-<timestamp>.bak`.

### Command migration

The older entry points are outside the standard help. Use these replacements in
Agent instructions and clients.

| Previous | Current |
| --- | --- |
| `next`, `claim` | `start [TASK_ID]`; use `start --wait SECONDS` for queued work |
| `context` | `status` for review queues, `start --work ID` for current work |
| `submit AGENT TASK --result @file` | `submit --work ID`, with `--test`, `--gate` or `--result` as needed |
| `checkpoint` followed by `handoff` | `handoff --work ID --to-device DEVICE --summary TEXT --next-step TEXT` |
| `chain review`, `chain close` | `review --chain ID`, `close --chain ID` |
