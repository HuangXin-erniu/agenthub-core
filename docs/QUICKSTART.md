# Task walkthrough · 任务演练

Follow the [README quickstart](../README.md#quickstart) to create a demo project and publish two independent tasks. The examples use the generated POSIX launcher. On Windows, use `demo-registration\agenthub-local.cmd`.

先按 [README 快速开始](../README.zh-CN.md#快速开始)创建示例项目并发布两项独立任务。下方使用生成的 POSIX 启动脚本，Windows 改用 `demo-registration\agenthub-local.cmd`。

## Work in two windows · 双窗口并行

Run one command in each window. Both use the same registered executor. Each response gives you a work handle, a distinct worktree, the acceptance criteria, and the next command. Running `start` again with the same session resumes its current task.

两个窗口各运行一条命令，使用同一个执行 Agent。每个响应包含各自的工作句柄、工作树、验收条件和下一步。用同一会话再次运行 `start` 会恢复它当前的工作。

```sh
./demo-registration/agenthub-local.sh --session docs-a start
./demo-registration/agenthub-local.sh --session docs-b start
```

If the task was published without paths, `start` returns `planning` and a repository snapshot to inspect. After reading the relevant files, use the returned handle to declare the paths. When another task has reserved them, the task waits until those paths are available.

如果发布时没有给出路径，`start` 返回 `planning` 和用于勘察的仓库基准。阅读相关文件后，用返回的句柄声明修改范围。已有任务占用该范围时，新任务会等到路径可用。

```sh
./demo-registration/agenthub-local.sh start --work WORK_ID --path README.md
```

## Submit and review · 提交并复核

Replace `WORK_ID`, `TASK_ID`, and `SUBMISSION_ID` with the values from your responses. In the worktree for the first task, write the project overview, check its contents, and commit it. AgentHub reads the commit from Git during submit.

用响应中的值替换 `WORK_ID`、`TASK_ID` 和 `SUBMISSION_ID`。在第一项任务的工作树中撰写项目概览，检查内容后提交 Git commit。交付时 AgentHub 会从 Git 读取该提交。

```sh
git -C demo-worktrees/T-0001 add README.md
git -C demo-worktrees/T-0001 -c user.name="AgentHub Demo" -c user.email=agenthub@example.invalid commit -m "Document the demo"
./demo-registration/agenthub-local.sh submit --work WORK_ID --test "Checked the overview against the acceptance criteria"
./demo-registration/agenthub-local.sh --agent decider show --task TASK_ID
./demo-registration/agenthub-local.sh --agent decider review --task TASK_ID --action approve --submission-id SUBMISSION_ID
git -C demo-repo merge --ff-only agenthub/T-0001
./demo-registration/agenthub-local.sh --agent decider close --task TASK_ID
```

The first task is now closed. Finish the second task in its own worktree and review its submission before your normal Git merge. Use `--merge-strategy squash` or `rebase` at close when that matches how you integrated the approved change.

第一项任务现在已关单。第二项仍在自己的工作树里继续执行。复核通过后按平时的 Git 流程合并。如果采用 squash 或 rebase，关单时用相应的 `--merge-strategy`。

To transfer work to another window, send its current progress and destination in one call. The receiving window resumes with the new handle. The `local` device is also valid for a handoff between windows on the same machine.

换窗口时，用一个命令记录当前进度并转移任务。接手窗口用新句柄恢复。同一台机器上的两个窗口仍可使用 `local` 设备。

```sh
./demo-registration/agenthub-local.sh handoff --work WORK_ID --to-device local --summary "Draft completed" --next-step "Verify the examples"
./demo-registration/agenthub-local.sh start --work NEW_WORK_ID
```

## Publish ordered work · 发布有序任务链

Save this as `chain.json`. Each step has a goal, acceptance criteria, and a repository-relative path scope. The chain reserves the union of its scopes when it starts and hands off each checked commit to the next step.

将下方内容保存为 `chain.json`。每步声明目标、验收条件和仓库相对路径。开工时会为整条链占用各步范围的并集，后一步接续前一步通过检查的提交。

```json
{
  "goal": "Document how to verify the demo",
  "steps": [
    {
      "goal": "Write a verification guide",
      "acceptance": ["The guide lists the checks to run"],
      "paths": ["docs/verify.md"]
    },
    {
      "goal": "Record the verification result",
      "acceptance": ["The result refers to the guide"],
      "paths": ["docs/result.md"]
    }
  ]
}
```

```sh
./demo-registration/agenthub-local.sh chain post --brief "@chain.json"
```

Use the first task ID from the response with `start`. For each step, make the scoped change, commit it, and submit with its work handle. When the final step is ready, `status` shows one chain review item. Inspect it with `chain show`, then approve the reported tail submission using `review --chain CHAIN_ID --action approve --submission-id SUBMISSION_ID`. After integrating the approved chain head, run `close --chain CHAIN_ID`.

用响应中的首项任务 ID 启动 `start`。每步在声明的范围内完成改动，提交 Git commit，再用该步的句柄交付。最后一步完成后，`status` 会给出一条整链复核项。通过 `chain show` 检查证据，再用 `review --chain CHAIN_ID --action approve --submission-id SUBMISSION_ID` 批准链尾提交。集成获批提交后执行 `close --chain CHAIN_ID`。
