# AgentHub Core

[English](README.md) | [简体中文](README.zh-CN.md)

AgentHub 是一个轻量、决策先行的多 Agent 协作控制面。决策者发布紧凑且不可变的执行合同；
执行者在隔离的 Git worktree 中工作，提交代码、证据或明确的阻塞项。

本仓库只包含可复用的机制、模板和测试。项目注册、业务代码、数据集、模型、凭据和工作流
数据库不进入公开历史。运行时只使用 Python 标准库。

完整的命令、合同、配置和状态语义见 [docs/SPEC.md](docs/SPEC.md)；本文件只是快速入口。

## 环境要求

- Python 3.10 或更高版本，以及支持 worktree 的 Git。
- Windows 或 POSIX 主机；CI 覆盖 Windows/Linux 与 Python 3.10/3.13。
- 远端客户端需要 OpenSSH；部署需要 PowerShell 或 sh + sha256sum。

## 架构

```text
AgentHub core (src/agenthub/)：生命周期、角色权限、Schema 校验、SQLite 状态、国际化
    |
私有项目注册：Agent、设备、路径、SSH 与部署映射
    |
权威主机：规范仓库 + 本地 SQLite 状态 + 任务 worktree
```

角色可叠加：`administrator`、`decider`、`executor`。一个 Agent 可同时具备多个角色并
使用统一的 `context`。默认允许自审；设置 `agents.<id>.self_review: "forbid"` 可要求
独立复核。

## 快速开始

从 [GitHub Releases](https://github.com/HuangXin-erniu/agenthub-core/releases) 选择指定版本的 wheel。
可以用本地文件路径或发布资产链接安装。更新时，用新版本的 wheel 再运行同一条命令。

```sh
uv tool install "<wheel 文件路径或发布资产链接>"
agenthub --version
agenthub init-project my-project --dir ./my-project --mode local --repo /path/to/repo
agenthub --config ./my-project/project.json --device local doctor
agenthub --config ./my-project/project.json --device local context decider
```

从源码检出运行时，使用 `python -m agenthub` 或兼容入口 `python agent_hub.py`：

```sh
python agent_hub.py --project <project_id> --device <device_id> context <decider_agent_id>
python agent_hub.py --project <project_id> --device <device_id> next <executor_agent_id>
python agent_hub.py --project <project_id> --device <device_id> --session <window_id> \
  next <executor_agent_id> --available
```

全局参数（`--project`、`--config`、`--state`、`--device`、`--session`、`--lang`、
`--compact`、`--text`）必须写在子命令之前。必须通过 `--config`、`AGENTHUB_CONFIG`、
`--project` 或 `AGENTHUB_PROJECT` 显式指定配置。`--spec`、`--progress`、`--result`
接受内联 JSON 或 `@文件路径`。

## 命令

| 命令 | 用途 |
| --- | --- |
| `status`、`context`、`next`、`show`、`audit` | 查看授权范围内的状态（支持 `--view summary\|full`） |
| `decision`、`post` | 记录决策并发布合同 |
| `claim`、`release` | 领取任务或交回队列 |
| `checkpoint`、`heartbeat`、`handoff` | 保存进度、刷新存活、切换设备 |
| `submit`、`review`、`close` | 提交证据、复核并集成（支持 `--merge-strategy`） |
| `cancel`、`supersede`、`prune` | 保留取消/替代历史并回收 worktree |
| `schema`、`doctor`、`init-project` | 导出/校验 JSON Schema、运行只读体检、初始化项目脚手架 |

所有命令输出统一 JSON envelope（`{"ok": true, "data": ...}`）；领域错误在 stderr 输出
`{"ok": false, "error": {"code": ..., "message": ..., "hint": ...}}`。可用 `--compact` 输出单行
紧凑 JSON，`--lang zh-CN`（或 `AGENTHUB_LANG=zh-CN` / 配置 `"locale": "zh-CN"`）切换中文输出，
`--text` 输出人类可读摘要。详见 [命令契约](docs/SPEC.md#4-command-line-contract)。

## 合同与流程

最小合同必填：`id`、`title`、`objective`、`assignee`、`decision_key`、`base_commit`、
`instructions`、`acceptance`、`allowed_paths`。可选：`forbidden_paths`、`depends_on`、
数值 `gates`、`artifacts`、`allow_path_overlap`、`priority`、`chain_id`。可通过
`agenthub schema list` 查看内置 JSON Schema Draft 2020-12 规范。

```sh
# 决策与合同
agenthub ... decision <admin> --key D-1 --summary "..." --rationale "..."
agenthub ... post <admin> --spec @task.json --dry-run
agenthub ... post <admin> --spec @task.json

# 执行
agenthub ... --session win-a claim <executor> TASK-001
agenthub ... --session win-a checkpoint <executor> TASK-001 --progress @progress.json
agenthub ... --session win-a submit <executor> TASK-001 --result @result.json

# 复核与集成
agenthub ... review <decider> TASK-001 --action approve --note "..."
# 通过项目正常的已复核 Git 流程合并（常规合并、Squash 或 Rebase），然后：
agenthub ... close <admin> TASK-001 --merge-commit <sha> --target-branch main \
  --merge-strategy ancestor --note "..."
```

`submit` 由核心计算门禁并机械采集 Git `diff_stats`；必需门禁失败必须改用 `blocked` 提交。
`close` 按 `--merge-strategy`（`ancestor`、`squash` 或 `rebase`，解冲突改写后可加 `--allow-diverged`）
校验目标分支集成状态，然后删除 worktree。

## 并发、窗口与状态

每个任务拥有独立 worktree、分支和活动设备。执行者默认只推进一个任务；设置
`execution.max_active_tasks_per_executor`（1-32）可提高上限，也可用
`agents.<id>.max_active_tasks` 单独下调。只有 `in_progress` 任务占用槽位。

认领会记录调用方声明的 session。`checkpoint`、`submit`、`handoff`、`release` 会拒绝
同一身份的其他窗口。`execution.session_policy: required` 下，认领必须带 session；旧
的未绑定认领需先用 `--session <id> heartbeat <executor> <task_id>` 绑定一次。租约只做提示，过期不会自动释放。

权威主机拥有 SQLite 状态和 worktree；不要放在同步目录中，并单独备份状态。首次打开
schema 4 状态时会先写 `state.db.v4-<UTC 时间戳>.bak`，再原地迁移到 schema 5。
2.4.3 不能直接读 schema 5；回滚需恢复该备份。

## 验证与部署

```sh
python scripts/audit_agenthub.py
python -m unittest discover -s tests -v
python scripts/check_release.py
```

部署逐个替换受管文件并自动展开 `src/agenthub/` 包文件，在第一次替换前校验全部 SHA-256 哈希；
保留被替换的上一代（`staging-previous`），部署后自检失败会自动恢复；支持 `--dry-run`、
`--verify`、`--rollback`。部署不会修改 SQLite 状态。

## 贡献与许可

阅读 [CONTRIBUTING.md](CONTRIBUTING.md)、[AGENTS.md](AGENTS.md) 和
[SECURITY.md](SECURITY.md)。发布与 tag 流程见 [RELEASING.md](RELEASING.md)。
本项目使用 [MIT](LICENSE) 许可。
