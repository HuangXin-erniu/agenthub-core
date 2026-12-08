# AgentHub Core

AgentHub Core coordinates AI agents working in a Git repository. Define what each task may change, give it a dedicated Git worktree, and trace the approved change back to the decision that started it.

[Quickstart](#quickstart) · [简体中文](README.zh-CN.md)

## Install

AgentHub Core requires Python 3.10+ and Git with worktree support. Remote clients also need OpenSSH. The runtime uses only the Python standard library.

Download the `agenthub_core-…-py3-none-any.whl` asset from the [latest release](https://github.com/HuangXin-erniu/agenthub-core/releases/latest). Replace the placeholder below with the path to the downloaded wheel.

### Using uv

```sh
uv tool install "<downloaded wheel path>"
agenthub --version
```

### Using pip

Run the following in an activated virtual environment.

```sh
python -m pip install "<downloaded wheel path>"
agenthub --version
```

From a source checkout, run `python agent_hub.py --version`. To use `python -m agenthub` from that checkout, install it into your environment first with `python -m pip install -e .`.

## Quickstart

In a new empty directory, run the following in PowerShell or a POSIX shell. The commands create a demo repository, register it locally, and open the decider workbench. The Git identity in the example applies only to the initial commit.

```sh
git init -b main demo-repo
git -C demo-repo -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit --allow-empty -m "Initialize demo"
agenthub init-project demo --dir ./demo-registration --mode local --repo ./demo-repo --worktree-root ./demo-worktrees
agenthub --config ./demo-registration/project.json --device local doctor
agenthub --config ./demo-registration/project.json --device local context decider
```

Check that `doctor` returns `data.ok: true` and `context` shows project `demo` with an empty workbench. Then follow the [task walkthrough](docs/QUICKSTART.md) to take a change from decision to verified Git integration.

## How it works

1. **Define the task.** The decider records a decision and publishes a task contract with an assignee, a base commit, allowed paths, and acceptance criteria.
2. **Execute and hand off.** The executor claims the task and works in its Git worktree. Checkpoints record progress, and a handoff lets the executor resume on another device. The executor submits a commit with evidence or records a blocker.
3. **Review and close.** A reviewer checks the submission against the contract, then approves it or requests changes. After the team integrates the approved change through its Git workflow, an administrator closes the task with Git evidence. The audit log links the outcome to the original decision.

Each project uses one authority host for its Git repository, worktrees, and SQLite state. Run the CLI locally or connect to the authority over SSH. See the [trust boundary](docs/SPEC.md#1-scope-and-trust-boundary) for how workflow roles relate to host access.

For long work, publish an ordered chain. Each checked step gives the next executor its commit and evidence. The team reviews and integrates the result after the final step. [Ordered task chains](docs/SPEC.md#51-ordered-task-chains)

## Documentation

- [Run the task walkthroughs](docs/QUICKSTART.md) for a standalone task and an ordered chain.
- [Register a project](docs/PROJECT_REGISTRATION.md) to configure agents, devices, paths, and a local or remote authority.
- [Read the Core specification](docs/SPEC.md) for contracts, CLI behavior, roles, task state, and deployment.
- [Browse the changelog](CHANGELOG.md) for version changes or consult the [release process](RELEASING.md) for maintainer instructions.

## Support and contributions

- [Report a bug or suggest a feature](https://github.com/HuangXin-erniu/agenthub-core/issues/new/choose) using the issue forms.
- [Report a security issue](SECURITY.md#reporting) using the security reporting policy.
- [Contribute a change](CONTRIBUTING.md) using the contribution guide and the [repository working rules](AGENTS.md).

[![CI on main](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml?query=branch%3Amain) · [MIT license](LICENSE)

Maintained by **[Xin Huang](https://github.com/HuangXin-erniu)** with help from the [project contributors](https://github.com/HuangXin-erniu/agenthub-core/graphs/contributors).
