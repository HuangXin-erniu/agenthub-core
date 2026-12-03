# AgentHub Core

[English](README.md) · [简体中文](README.zh-CN.md)

[![CI on main](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml?query=branch%3Amain)
[Latest release](https://github.com/HuangXin-erniu/agenthub-core/releases/latest) · [MIT license](LICENSE)

**From decision to merge, keep AI-agent work traceable.**

AgentHub Core is a lightweight, decision-first control plane for engineering teams coordinating AI agents across Git repositories. It records who owns each task, what they can change, where they left off, and what evidence supports the result. [Run your first task](#quickstart) in a local demo repository.

## When to use it

- **Several agents are working in parallel.** Publish an immutable task contract with a base commit, allowed paths, dependencies, and acceptance criteria. Each executor works in a dedicated Git worktree.
- **Work moves between windows or devices.** Use checkpoints, session ownership, and device handoffs to resume a claim with its latest progress.
- **A change needs review before integration.** Review the submitted commit or blocker against the contract, then close the task against verified Git integration. The audit log ties the outcome back to the decision.

## Install

You need Python 3.10 or later and Git with worktree support. The quickstart runs in PowerShell or a POSIX shell. Remote clients also need OpenSSH. The runtime uses only the Python standard library.

Download the `agenthub_core-…-py3-none-any.whl` asset from the [latest GitHub Release](https://github.com/HuangXin-erniu/agenthub-core/releases/latest). With uv, replace the placeholder with the downloaded file path.

```sh
uv tool install "<downloaded wheel path>"
agenthub --version
```

With pip, run the following in an activated virtual environment.

```sh
python -m pip install "<downloaded wheel path>"
agenthub --version
```

From a source checkout, run `python agent_hub.py --version` directly. To use `python -m agenthub` from source, first install the checkout into your environment with `python -m pip install -e .`.

## Quickstart

Start in a new empty directory. These commands create a demo Git repository and a separate local registration. The Git identity applies only to the demo commit.

```sh
git init -b main demo-repo
git -C demo-repo -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit --allow-empty -m "Initialize demo"
agenthub init-project demo --dir ./demo-registration --mode local --repo ./demo-repo --worktree-root ./demo-worktrees
agenthub --config ./demo-registration/project.json --device local doctor
agenthub --config ./demo-registration/project.json --device local context decider
```

The doctor response should contain `data.ok: true`. The context response should identify the project as `demo` and show an empty workbench. Continue with the [complete task walkthrough](docs/QUICKSTART.md) to publish, claim, review, and close your first task.

## How work flows

1. A **decider** records a decision and publishes a contract for an executor.
2. The **executor** claims the task, works in its Git worktree, and submits a commit with evidence or records a blocker.
3. A **reviewer** approves or requests rework. After approved work is integrated through the project's Git workflow, an **administrator** closes the task with integration evidence.

Each project has one authority for its SQLite state and worktrees. Keep private registrations, project repositories, and state outside the public Core repository. Agent, device, and session IDs are workflow identifiers. Authentication and execution isolation are handled by the host environment. See the [trust boundary](docs/SPEC.md#1-scope-and-trust-boundary).

## Documentation

- [Task walkthrough](docs/QUICKSTART.md) takes a local task from decision to close.
- [Core specification](docs/SPEC.md) defines CLI output, contracts, roles, sessions, state, and deployment behavior.
- [Project registration](docs/PROJECT_REGISTRATION.md) covers private configuration, remote authorities, and upgrades.
- [Changelog](CHANGELOG.md) lists release changes. [Release process](RELEASING.md) documents verification and publication.

## Help and contributions

Use the [GitHub issue chooser](https://github.com/HuangXin-erniu/agenthub-core/issues/new/choose) for bug reports, documentation questions, and feature requests. Include the runtime version, OS, relevant command, and a minimal reproduction with private data removed. Follow the [security reporting policy](SECURITY.md#reporting) for vulnerabilities.

Read the [contribution guide](CONTRIBUTING.md) and [repository working rules](AGENTS.md) before opening a pull request.

Maintained by **[Xin Huang](https://github.com/HuangXin-erniu)**. See the [project contributors](https://github.com/HuangXin-erniu/agenthub-core/graphs/contributors).
