# ctxgit 架构与行为

## 最终效果

`ctxgit` 把两个不同问题分开处理：

1. 短期 Fork 完成后，`ctxgit merge` 把来源分支直接合并进原主任务，不创建第三个
   merge 任务。共同祖先只保留一次，两边独有的完整回合按时间排列，来源任务默认
   归档。需要从旧位置继续时，用户重新 Fork。
2. 新任务接手旧项目时，`$old-project-context` 通过只读 MCP 搜索历史，生成紧凑
   上下文简报。完整历史不一次性塞进提示词，而是继续保存在本地，模型需要精确
   细节时再读取指定回合或工具输出。

## 组件边界

| 组件 | 写 Codex 数据 | 调用模型 | 职责 |
|---|---:|---:|---|
| `$merge-current-fork` | 通过原生任务工具 | 是 | 在线追加分支上下文并归档来源 |
| `ctxgit merge` / `undo` | 是 | 否 | 确定性合并、备份、回滚 |
| `ctxgit index/search/outline/turns` | 否 | 否 | 本地索引和读取 |
| `ctxgit mcp` | 否 | 否 | 向当前模型暴露按需读取工具 |
| `$old-project-context` | 否 | 是 | 编排检索并形成上下文简报 |
| `/prompts:*` | 间接 | 是 | 可选的人类友好兼容入口 |

MCP 不暴露 merge 或 undo。这样一段旧对话中的提示注入文本不能通过只读检索工具
直接获得修改任务历史的能力。

在线 Skill 不修改 rollout。它使用 Codex 原生 `read_thread`、
`send_message_to_thread` 和 `set_thread_archived` 能力，把来源独有内容作为历史
上下文追加到主任务。离线 CLI 才负责真实的 rollout 重排；Windows 上 Codex
Desktop 打开时会锁住目标文件，因此两种模式必须明确分开。

## 合并算法

1. 从 `state_*.sqlite` 读取来源任务、目标任务和 `thread_spawn_edges`。未显式传入
   `--into` 时，只接受唯一的记录父任务。
2. 读取两个 rollout JSONL，并校验 `session_meta`、CLI 版本和 SQLite schema。
3. 以 `task_started` 到同一 `turn_id` 的 `task_complete` 为一个原子回合。用户消息、
   助手消息、函数调用和工具输出不会被拆散。
4. 对可见消息及调用数据做规范化 SHA-256。reasoning、加密 reasoning、token
   计数和瞬态 ID 不参与共同祖先判断，也不会从来源分支复制。
5. 找到最长共同前缀。没有共同已完成回合时拒绝自动合并。
6. 把目标和来源的独有回合按 `(started_at, origin, turn_id)` 排序。时间相同时目标
   回合在前，确保结果稳定。
7. 对已存在的 `(turn_id, fingerprint, started_at)` 或 `(fingerprint, started_at)`
   去重。相同内容在不同时间发生仍被视为两个真实回合。
8. 生成临时 JSONL 并完整重解析。计划生成期间或替换前任一 rollout 的 SHA-256
   发生变化，都拒绝执行并要求重新计划。
9. 备份主任务 rollout 和两个任务的 SQLite 行，原子替换文件，再在 SQLite 事务
   中更新时间并按默认策略归档来源任务。
10. 任一后置步骤失败时恢复 SQLite 行和原 rollout。journal 记录成功、失败、
    回滚或需要人工修复的状态。

## 未完成回合

- 目标任务存在未完成回合时一律拒绝，避免覆盖正在生成的内容。
- 来源任务存在普通未完成回合时拒绝。
- `/prompts:merge` 自身会产生一个尚未完成的控制回合。只有该回合含明确的
  `CTXGIT_CONTROL:merge` 标记时才忽略它；任意文本写成 `/merge` 不会绕过检查。

## 命令设计

```text
ctxgit doctor
ctxgit merge [SOURCE] [--into TARGET] [--dry-run]
ctxgit undo MERGE_ID
ctxgit log
ctxgit index [--force]
ctxgit search QUERY
ctxgit outline THREAD_ID
ctxgit turns THREAD_ID [--start N] [--count N]
ctxgit mcp
```

`SOURCE` 优先取显式参数，其次取 `CODEX_THREAD_ID`。环境变量不存在时，如果
当前目录恰好对应两个未归档任务，则自动把较新的任务作为来源、较旧的任务作为
目标，并继续验证共同祖先。目标也可取来源任务的唯一父边；候选超过两个或关系
存在歧义时必须显式提供 ID。`--allow-cross-worktree` 和
`--allow-unknown-version` 是面向兼容性开发的逃生阀，不应在重要任务上常规使用。

`ctxgit merge --dry-run` 只生成计划，不创建 journal、不写 rollout、不改 SQLite。
真正执行 merge 本身不调用模型，因此为零模型 token。合并结果在主任务下一次
正常回复时会作为上下文参与计费。

## Undo 语义

每次成功 merge 返回 `MERGE_ID`。`ctxgit undo MERGE_ID` 会先验证当前主任务文件
仍等于该 merge 的 post-image。只要主任务在合并后新增了任何内容，自动 undo 就
拒绝执行，因为恢复备份会丢失这些新内容。用户仍可从 journal 手工恢复或重新
Fork，但工具不会猜测如何合并后续变化。

## 兼容性策略

首版写路径只允许 `0.145.*` rollout。Codex 的本地格式不是公开稳定 API，因此
每次支持新版本都必须同时提交：最小化的合成 fixture、schema/事件检查更新、成功
路径、拒绝路径和回滚测试。只读索引可以比写路径更宽松，但畸形 JSONL 仍不得
静默伪造内容。

所有自动化测试必须覆盖临时 `CODEX_HOME` 与 `CTXGIT_DATA_HOME`，严禁以真实用户
目录作为写入 fixture。
