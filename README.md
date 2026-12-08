# AgentHub Core

AgentHub Core helps coding agents get to work in Git repositories. Give a task a goal and acceptance criteria, then let each window pick up its own isolated worktree. Run independent changes in parallel and use ordered chains when the next step needs the previous step's code.

[Quickstart](#quickstart) · [简体中文](README.zh-CN.md) · [Releases](https://github.com/HuangXin-erniu/agenthub-core/releases)

- **Get from brief to worktree.** Publish with `post`, pick up work with `start`, and submit checked changes with `submit`. AgentHub records the working base and reads the final commit from Git.
- **Give each window its own work.** A single Agent can work in several windows. Worktrees stay separate, and tasks with overlapping file scopes wait while independent work continues.
- **Review when the result is ready.** A chain carries each checked commit to the next step and comes to review as a whole. AgentHub verifies the final Git integration and preserves the execution record.

## Install

Download the `.whl` from the [latest release](https://github.com/HuangXin-erniu/agenthub-core/releases/latest), then install it with `uv tool install "<wheel path>"` or, in a virtual environment, `python -m pip install "<wheel path>"`. Check the installation with `agenthub --version`.

The runtime uses Python 3.10+, Git worktrees, and SQLite through the Python standard library. Run it locally or connect registered clients to one authority host over SSH.

## Quickstart

Create a disposable repository and registration.

```sh
git init -b main demo-repo
git -C demo-repo -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit --allow-empty -m "Initialize demo"
agenthub init-project demo --dir ./demo-registration --mode local --repo ./demo-repo --worktree-root ./demo-worktrees
```

Publish two independent tasks. The generated launcher sets the project and device once. On Windows, use `demo-registration\agenthub-local.cmd`.

```sh
./demo-registration/agenthub-local.sh post --goal "Write the project overview" --acceptance "README explains the project" --path README.md
./demo-registration/agenthub-local.sh post --goal "Document the first command" --acceptance "The quickstart shows a runnable command" --path docs/usage.md
```

Open two windows from the same directory and run the command for each one. Both use the registration's default executor. The response gives each window its own `work` handle, task, and worktree.

```sh
# Window A
./demo-registration/agenthub-local.sh --session docs-a start
# Window B
./demo-registration/agenthub-local.sh --session docs-b start
```

After making and committing the change in the assigned worktree, use `submit --work <handle>`. Follow the [walkthrough](docs/QUICKSTART.md) to review, integrate, and close a task or an ordered chain.

## Documentation

- [Register a project](docs/PROJECT_REGISTRATION.md) for local use or an SSH authority.
- [Read the Core specification](docs/SPEC.md) for scopes, permissions, and the CLI.
- [Migrate older commands](docs/PROJECT_REGISTRATION.md#upgrading-a-registration) and see the [changelog](CHANGELOG.md) for upgrade details.
- [Contribute](CONTRIBUTING.md), [report an issue](https://github.com/HuangXin-erniu/agenthub-core/issues/new/choose), or [report a security concern](SECURITY.md#reporting).

[![CI status on main](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml?query=branch%3Amain) · [MIT License](LICENSE) · Maintainer [Xin Huang](https://github.com/HuangXin-erniu)
