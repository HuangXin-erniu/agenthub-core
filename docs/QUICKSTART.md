# Local task walkthrough · 本地任务演练

Add a README to a demo repository using the AgentHub task workflow. By the end, the change will be on `main`, the task will be `closed`, and Git will list only the main worktree.

用 AgentHub 的任务流程为示例仓库添加 README。完成后，变更会进入 `main`，任务状态为 `closed`，Git 工作树列表中只保留主工作树。

Start with the demo directories from the [README quickstart](../README.md#quickstart). Run the commands below from the same parent directory. Save each JSON sample as a UTF-8 file in that directory.

先按 [README 快速开始](../README.zh-CN.md#快速开始)创建示例目录。在同一个父目录运行以下命令，并将每段 JSON 保存为该目录下的 UTF-8 文件。

## 1. Record a decision and publish · 记录决策并发布任务

Record the decision, then copy the commit SHA printed by Git. Create `task.json` with that SHA in `base_commit` in place of `BASE_SHA`.

先记录决策，再复制 Git 输出的提交 SHA。创建 `task.json` 时，把 `base_commit` 中的 `BASE_SHA` 替换为该 SHA。

```sh
agenthub --config ./demo-registration/project.json --device local decision decider --key D-1 --summary "Add a demo README" --rationale "Document the example repository"
git -C demo-repo rev-parse HEAD
```

**`task.json`**

```json
{
  "id": "DEMO-1",
  "title": "Add a demo README",
  "objective": "Describe the demo repository",
  "assignee": "executor",
  "decision_key": "D-1",
  "base_commit": "BASE_SHA",
  "instructions": ["Create README.md with a heading and a short description."],
  "acceptance": ["README.md identifies this repository as an AgentHub demo."],
  "allowed_paths": ["README.md"]
}
```

Check the contract before publishing. A successful preflight returns `data.dry_run: true`. Run the second command to add it to the queue.

发布前先预检合同。预检成功时返回 `data.dry_run: true`。执行第二条命令将任务加入队列。

```sh
agenthub --config ./demo-registration/project.json --device local post decider --spec "@task.json" --dry-run
agenthub --config ./demo-registration/project.json --device local post decider --spec "@task.json"
```

## 2. Claim and checkpoint · 认领并记录进度

Claim `DEMO-1` from session `demo-window`. The task worktree is `demo-worktrees/DEMO-1`. Save the checkpoint below and reuse the same session when writing progress or submitting work.

使用会话 `demo-window` 认领 `DEMO-1`。任务工作树位于 `demo-worktrees/DEMO-1`。保存下面的 checkpoint，记录进度和提交结果时都使用同一个会话。

```sh
agenthub --config ./demo-registration/project.json --device local --session demo-window claim executor DEMO-1
```

**`progress.json`**

```json
{
  "summary": "Claimed the demo task.",
  "next_step": "Write README.md in the task worktree.",
  "evidence": []
}
```

```sh
agenthub --config ./demo-registration/project.json --device local --session demo-window checkpoint executor DEMO-1 --progress "@progress.json"
```

## 3. Commit and submit · 提交代码与执行结果

Create `demo-worktrees/DEMO-1/README.md` with the text below, stage it, and run the whitespace check before committing. Copy the printed commit SHA into `result.json` in place of `TASK_SHA`.

按下方内容创建 `demo-worktrees/DEMO-1/README.md`，暂存后先检查空白字符，再提交。把输出的提交 SHA 填入 `result.json`，替换 `TASK_SHA`。

```markdown
# AgentHub demo

This repository demonstrates the AgentHub task workflow.
```

```sh
git -C demo-worktrees/DEMO-1 add README.md
git -C demo-worktrees/DEMO-1 diff --cached --check
git -C demo-worktrees/DEMO-1 -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit -m "Add demo README"
git -C demo-worktrees/DEMO-1 rev-parse HEAD
```

**`result.json`**

```json
{
  "outcome": "completed",
  "summary": "Added a README describing the demo repository.",
  "commit": "TASK_SHA",
  "tests": ["git diff --cached --check passed before commit"],
  "evidence": ["README.md contains a heading and identifies the repository as an AgentHub demo."]
}
```

```sh
agenthub --config ./demo-registration/project.json --device local --session demo-window submit executor DEMO-1 --result "@result.json"
```

## 4. Review, integrate, and close · 复核、集成与关单

Inspect the submitted evidence and approve it. The demo's `decider` identity also has the administrator role needed to close the task. Fast-forward the demo's `main` branch, then use the resulting SHA in the close command in place of `MERGE_SHA`.

先查看执行证据，再批准提交。示例中的 `decider` 同时具备关单所需的管理员角色。快进合并到示例仓库的 `main` 后，将 Git 输出的 SHA 填入关单命令，替换 `MERGE_SHA`。

```sh
agenthub --config ./demo-registration/project.json --device local show decider DEMO-1
agenthub --config ./demo-registration/project.json --device local review decider DEMO-1 --action approve --note "README.md meets the acceptance criteria"
git -C demo-repo merge --ff-only agenthub/DEMO-1
git -C demo-repo rev-parse HEAD
```

```sh
agenthub --config ./demo-registration/project.json --device local close decider DEMO-1 --merge-commit MERGE_SHA --target-branch main --note "Integrated the approved README"
git -C demo-repo worktree list
```

The close response should report `data.status: "closed"` and `data.patch_verified: true`. The Git listing should contain only the main demo worktree.

关单响应应报告 `data.status: "closed"` 和 `data.patch_verified: true`。Git 工作树列表中应只剩示例仓库的主工作树。

For real projects, use the [registration guide](PROJECT_REGISTRATION.md) to configure identities, paths, and authorities. See the [Core specification](SPEC.md) for lifecycle rules and other integration strategies.

为实际项目配置身份、路径和权威端时，请参考[项目注册指南](PROJECT_REGISTRATION.md)。生命周期规则和其他集成策略见[核心规范](SPEC.md)。

## 5. Task chain walkthrough · 任务链演练

Continue in the same demo project. Save the following as `chain.json`. In a project with naming rules, give each step a valid task ID and lineage label.

沿用同一个示例项目，将下面的内容保存为 `chain.json`。配置了命名规则的项目需要为每一步提供符合规则的任务 ID 和血缘标识。

```json
{
  "id": "DEMO-CHAIN",
  "title": "Document and verify the demo",
  "decision_key": "D-1",
  "target_branch": "main",
  "steps": [
    {
      "id": "DEMO-2",
      "title": "Write an overview",
      "objective": "Describe the demo",
      "assignee": "executor",
      "instructions": ["Write a one-line description into OVERVIEW.md"],
      "acceptance": ["OVERVIEW.md identifies the demo"],
      "allowed_paths": ["OVERVIEW.md"]
    },
    {
      "id": "DEMO-3",
      "title": "Verify the overview",
      "objective": "Document the verification",
      "assignee": "executor",
      "instructions": ["Check OVERVIEW.md and record the result in CHECKLIST.md"],
      "acceptance": ["CHECKLIST.md records the overview check"],
      "allowed_paths": ["CHECKLIST.md"]
    }
  ]
}
```

```sh
agenthub --config ./demo-registration/project.json --device local chain post decider --spec "@chain.json" --dry-run
agenthub --config ./demo-registration/project.json --device local chain post decider --spec "@chain.json"
agenthub --config ./demo-registration/project.json --device local --session demo-window claim executor DEMO-2
```

Write and commit `OVERVIEW.md` in the reported worktree. Follow step 3 to submit the commit with its test evidence. The response will name `DEMO-3` in `data.chain.next_task_id`. Claim it, verify that its worktree contains `OVERVIEW.md`, and commit and submit the new `CHECKLIST.md`. Another registered executor can claim an assigned step from its own session. Use `next --available --wait 60` to wait for ready work.

在返回的工作树里编写并提交 `OVERVIEW.md`，然后按第 3 节的方式提交 commit 和测试证据。响应中的 `data.chain.next_task_id` 会给出 `DEMO-3`。认领后确认新工作树里已有 `OVERVIEW.md`，再编写并提交 `CHECKLIST.md`。如果下一步分配给另一位执行者，对方可以用自己的会话认领。等待就绪任务时使用 `next --available --wait 60`。

```sh
agenthub --config ./demo-registration/project.json --device local --session demo-window claim executor DEMO-3
agenthub --config ./demo-registration/project.json --device local chain show decider DEMO-CHAIN
```

After both submissions, copy the numeric `data.chain.tail_submission_id` from `chain show` in place of `TAIL_ID`. Approve the chain, integrate the approved branch, and verify it with `chain close`.

两个步骤都提交后，从 `chain show` 的 `data.chain.tail_submission_id` 复制数字，替换命令中的 `TAIL_ID`。复核通过后，合并已批准的分支，再用 `chain close` 验证集成并统一关单。

```sh
agenthub --config ./demo-registration/project.json --device local chain review decider DEMO-CHAIN --action approve --submission-id TAIL_ID --note "Overview and checklist verified"
git -C demo-repo merge --ff-only agenthub/DEMO-3
agenthub --config ./demo-registration/project.json --device local chain close decider DEMO-CHAIN --note "Integrated both steps"
```
