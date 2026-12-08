# AgentHub Core

AgentHub Core 让 AI Agent 在 Git 仓库中更快开工。任务只需说明目标和验收条件，每个窗口都能领取自己的工作树。独立改动可以并行，有先后依赖的工作可以按任务链接力。

[快速开始](#快速开始) · [English](README.md) · [发布版本](https://github.com/HuangXin-erniu/agenthub-core/releases)

- **从任务简报直接开工。** 用 `post` 发任务、`start` 领取、`submit` 交付。AgentHub 记录工作基准，从 Git 读取最终提交。
- **同一 Agent 的多个窗口各做各的。** 每项任务有独立工作树。修改范围重叠时自动排队，其他任务继续推进。
- **完整结果就绪后再复核。** 任务链把每步通过检查的提交交给下一步，完成后统一复核。AgentHub 验证 Git 集成，并保留执行记录。

## 安装

从[最新版本](https://github.com/HuangXin-erniu/agenthub-core/releases/latest)下载 `.whl`，使用 `uv tool install "<wheel 路径>"` 安装，或在虚拟环境中运行 `python -m pip install "<wheel 路径>"`。执行 `agenthub --version` 检查安装。

运行端使用 Python 3.10+、Git 工作树和 Python 标准库中的 SQLite。可以在本机执行，也可以让已登记的客户端通过 SSH 连接同一台权威主机。

## 快速开始

创建一个用于演练的 Git 仓库和项目注册。

```sh
git init -b main demo-repo
git -C demo-repo -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit --allow-empty -m "Initialize demo"
agenthub init-project demo --dir ./demo-registration --mode local --repo ./demo-repo --worktree-root ./demo-worktrees
```

发布两项独立任务。生成的启动脚本已经配置好项目和设备。Windows 使用 `demo-registration\agenthub-local.cmd`。

```sh
./demo-registration/agenthub-local.sh post --goal "撰写项目概览" --acceptance "README 说明项目用途" --path README.md
./demo-registration/agenthub-local.sh post --goal "补充第一条使用命令" --acceptance "快速开始文档包含可运行的命令" --path docs/usage.md
```

在同一目录打开两个窗口，各运行一条命令。两个窗口使用项目默认的同一个执行 Agent，分别收到不同的任务、`work` 句柄和工作树。

```sh
# 窗口 A
./demo-registration/agenthub-local.sh --session docs-a start
# 窗口 B
./demo-registration/agenthub-local.sh --session docs-b start
```

在分配的工作树中完成并提交改动后，用 `submit --work <句柄>` 交付。[完整演练](docs/QUICKSTART.md)包含单任务与任务链的复核、集成和关单步骤。

## 文档

- [注册项目](docs/PROJECT_REGISTRATION.md)，配置本机或 SSH 权威端。
- [阅读核心规范](docs/SPEC.md)，了解修改范围、权限与 CLI。
- [迁移旧命令](docs/PROJECT_REGISTRATION.md#upgrading-a-registration)，升级细节见[变更日志](CHANGELOG.md)。
- [贡献指南](CONTRIBUTING.md) · [问题反馈](https://github.com/HuangXin-erniu/agenthub-core/issues/new/choose) · [安全报告](SECURITY.md#reporting)

[![main 分支 CI 状态](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HuangXin-erniu/agenthub-core/actions/workflows/ci.yml?query=branch%3Amain) · [MIT 许可证](LICENSE) · 维护者 [黄信](https://github.com/HuangXin-erniu)
