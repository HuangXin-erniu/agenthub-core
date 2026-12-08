# AgentHub Core

AgentHub Core 帮助工程团队在 Git 仓库中协调多个 AI Agent。为每个任务划定修改范围、分配专属 Git 工作树，并从获批变更追溯到发起任务的决策。

[快速开始](#快速开始) · [English](README.md)

## 安装

AgentHub Core 需要 Python 3.10 或更高版本，以及支持工作树的 Git。远程客户端还需要 OpenSSH。运行时只依赖 Python 标准库。

从[最新版本](https://github.com/HuangXin-erniu/agenthub-core/releases/latest)下载 `agenthub_core-…-py3-none-any.whl`，将下方命令中的占位文本替换为下载文件的路径。

### 使用 uv

```sh
uv tool install "<downloaded wheel path>"
agenthub --version
```

### 使用 pip

在已激活的虚拟环境中运行以下命令。

```sh
python -m pip install "<downloaded wheel path>"
agenthub --version
```

可在源码检出目录直接运行 `python agent_hub.py --version`。如需使用 `python -m agenthub`，先用 `python -m pip install -e .` 将源码安装到当前环境。

## 快速开始

在新的空目录中，用 PowerShell 或 POSIX shell 运行以下命令。命令会创建示例仓库、生成本地注册配置，并打开决策者工作台。示例中的 Git 身份仅用于初始提交。

```sh
git init -b main demo-repo
git -C demo-repo -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit --allow-empty -m "Initialize demo"
agenthub init-project demo --dir ./demo-registration --mode local --repo ./demo-repo --worktree-root ./demo-worktrees
agenthub --config ./demo-registration/project.json --device local doctor
agenthub --config ./demo-registration/project.json --device local context decider
```

确认 `doctor` 返回 `data.ok: true`，且 `context` 显示项目 `demo` 和空的工作台。接着按[任务演练](docs/QUICKSTART.md)体验一项变更从决策到 Git 集成验证的完整流程。

## 协作流程

1. **定义任务。** 决策者记录决策并发布任务合同，明确执行者、基准提交、允许修改的路径和验收标准。
2. **执行与交接。** 执行者认领任务，在专属 Git 工作树中执行。用 checkpoint 保存进度，交接后可在另一台设备上续接。执行者提交 Git commit 和执行证据，或记录阻塞项。
3. **复核与关单。** 复核者对照合同检查结果，批准提交或要求返工。团队按项目的 Git 流程集成获批变更后，由管理员凭 Git 证据关单。审计日志将结果与原始决策关联起来。

每个项目由一台权威主机管理 Git 仓库、工作树和 SQLite 状态。可以在本机运行 CLI，也可以通过 SSH 连接权威端。有关工作流角色和主机访问权限的说明见[信任边界](docs/SPEC.md#1-scope-and-trust-boundary)。

长任务可以一次发布为有序任务链。每步通过检查后，下一位执行者接收这一提交和证据。最后一步完成后，团队统一复核和集成。[有序任务链](docs/SPEC.md#51-ordered-task-chains)

## 文档

- [完成任务演练](docs/QUICKSTART.md)，体验单任务和有序任务链的完整流程。
- [注册项目](docs/PROJECT_REGISTRATION.md)，配置 Agent、设备、路径以及本地或远程权威端。
- [阅读核心规范](docs/SPEC.md)，了解合同、CLI 行为、角色、任务状态和部署。
- [查阅变更日志](CHANGELOG.md)了解版本变化，维护者可参考[发布流程](RELEASING.md)。

## 求助与贡献

- 通过[问题反馈表单](https://github.com/HuangXin-erniu/agenthub-core/issues/new/choose)报告缺陷或提出功能建议。
- 按[安全报告政策](SECURITY.md#reporting)提交安全问题。
- 按[贡献指南](CONTRIBUTING.md)和[仓库工作规则](AGENTS.md)准备变更。

[![main 分支的 CI 状态](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml?query=branch%3Amain) · [MIT 许可证](LICENSE)

项目维护者 **[黄信（Xin Huang）](https://github.com/HuangXin-erniu)**。感谢[项目贡献者](https://github.com/HuangXin-erniu/agenthub-core/graphs/contributors)。
