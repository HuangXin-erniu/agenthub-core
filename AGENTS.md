# AgentHub Core working rules

For project work, select the project explicitly. Its `project.json` defines the registered Agent, device, authority, and role instructions. Use that project's worktree and Git workflow.

- Executors run `start`, retain the work handle, and follow the returned action. Declare paths before editing when asked. Work in the assigned worktree and submit the committed change with `submit --work ID`.
- Deciders use `post --goal ... --acceptance ...` or `chain post --brief @file`. Use `status` to find work awaiting review, then `show` or `chain show` for evidence. Integrate approved work through Git before closing it.
- Resume with the current work handle. When changing windows or devices, use `handoff --work ID` with progress. Checkpoint, heartbeat, and audit are available for recovery and diagnostics.

For AgentHub Core maintenance, use an isolated checkout and disposable registrations. Keep project-specific code, paths, credentials, state databases, datasets, and environments out of the public repository. Use `release-files.json` as the public allowlist. Run the structural audit, behavioral tests, and release scanner before publishing. Ask before unclear, destructive, credential, network, merge, push, or external-service actions.

See [the specification](docs/SPEC.md) for behavior and [the walkthrough](docs/QUICKSTART.md) for commands.
