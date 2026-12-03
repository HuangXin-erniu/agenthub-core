# AgentHub Core

[English](README.md) · [简体中文](README.zh-CN.md)

[![main 分支的 CI 状态](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml?query=branch%3Amain)
[最新版本](https://github.com/HuangXin-erniu/agenthub-core/releases/latest) · [MIT 许可证](LICENSE)

AgentHub Core 是一个决策先行的控制面，适合在多个 Git 项目中协作的 AI Agent 团队。决策者将决策写成任务合同，明确执行者、基础提交、允许修改的路径和验收条件。执行者在独立的 Git 工作树中工作，复核者可以把结果追溯到合同、执行证据和集成提交。

## 核心能力

- **明确任务边界。** 发布不可变的任务合同，声明路径范围、依赖、验收条件和可选的数值门禁。
- **恢复执行进度。** 每个任务保留 checkpoint、设备交接记录和会话归属。
- **保留复核证据。** 记录完成结果或明确的阻塞项，复核提交，并在关单时核验 Git 集成。
- **每个项目一个权威端。** SQLite 状态和工作树集中在权威主机。可在单机运行，远程客户端可通过 SSH 连接。运行时只依赖 Python 标准库。

## 安装

需要 Python 3.10 或更高版本，以及支持 worktree 的 Git。快速开始适用于 PowerShell 和 POSIX shell。远程客户端还需要 OpenSSH。

从 [GitHub 最新版本](https://github.com/HuangXin-erniu/agenthub-core/releases/latest)下载 `agenthub_core-…-py3-none-any.whl`。使用 uv 时，把占位文本替换为下载文件的路径。

```sh
uv tool install "<downloaded wheel path>"
agenthub --version
```

使用 pip 时，在已激活的虚拟环境中运行以下命令，并替换 wheel 路径。

```sh
python -m pip install "<downloaded wheel path>"
agenthub --version
```

从源码检出目录可直接运行 `python agent_hub.py --version`。如需从源码使用 `python -m agenthub`，先用 `python -m pip install -e .` 将检出目录安装到当前环境。

## 快速开始

在新的空目录中运行以下命令，创建示例 Git 仓库和独立的本地注册。命令中指定的 Git 身份仅用于这次示例提交。

```sh
git init -b main demo-repo
git -C demo-repo -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit --allow-empty -m "Initialize demo"
agenthub init-project demo --dir ./demo-registration --mode local --repo ./demo-repo --worktree-root ./demo-worktrees
agenthub --config ./demo-registration/project.json --device local doctor
agenthub --config ./demo-registration/project.json --device local context decider
```

`doctor` 的响应应包含 `data.ok: true`，`context` 应显示项目 `demo` 和空的工作台。接着按[完整任务演练](docs/QUICKSTART.md)发布、认领、复核并关闭第一个任务。

## 协作流程

1. **决策者**记录决策，为执行者发布任务合同。
2. **执行者**认领任务，在专属 Git 工作树中执行，提交带证据的 commit，或记录阻塞项。
3. **复核者**批准提交或要求返工。获批工作按项目的 Git 流程集成后，由**管理员**凭集成证据关单。

每个项目的注册、代码仓库和状态均保存在公开 Core 仓库之外。Agent、设备和会话 ID 用于工作流标识，由主机环境提供身份认证和执行隔离。详见[信任边界](docs/SPEC.md#1-scope-and-trust-boundary)。

## 文档

- [任务演练](docs/QUICKSTART.md)演示从决策到关单的本地流程。
- [核心规范](docs/SPEC.md)定义 CLI 输出、合同、角色、会话、状态和部署行为。
- [项目注册指南](docs/PROJECT_REGISTRATION.md)介绍私有配置、远程权威端和升级流程。
- [变更日志](CHANGELOG.md)记录各版本变化。[发布流程](RELEASING.md)说明验证和发布步骤。

## 求助与贡献

通过 [GitHub Issues](https://github.com/HuangXin-erniu/agenthub-core/issues)报告缺陷、提出文档问题或建议功能。请提供运行时版本、操作系统、相关命令和移除私有信息后的最小复现。漏洞请按[安全报告政策](SECURITY.md#reporting)提交。

提交 Pull Request 前，请阅读[贡献指南](CONTRIBUTING.md)和[仓库工作规则](AGENTS.md)。项目贡献者见 [Contributors](https://github.com/HuangXin-erniu/agenthub-core/graphs/contributors)。
