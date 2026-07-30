# ctxgit 架构与行为

## 目标

ctxgit 只实现直接父子合并：给定子任务，确定性找到它记录的直接父任务，把两边有效历史并集写回父任务，然后归档子任务。手动 CLI 和聊天 Skill 调用同一条写路径，不存在在线 bundle、ACK、跨任务上下文发送或 MCP 服务。

## 组件边界

| 组件 | 写 Codex 数据 | 调用模型 | 职责 |
|---|---:|---:|---|
| `ctxgit-launcher.ps1` | 否 | 否 | 开发运行时定位；发布 EXE 下载、锁、哈希验证和缓存修复 |
| `$merge-current-fork` | 间接调用 CLI | 是 | 定位当前任务、调用 plan/merge、展示结果并导航 |
| `ctxgit plan` | 否 | 否 | 解析直接父边、列出直接子任务及差集计数 |
| `ctxgit merge` / `合并` | 是 | 否 | 拼接回合、备份、原子替换、SQLite 事务、归档和回滚 |
| `ctxgit undo` | 是 | 否 | 在父任务未继续变化时恢复合并前状态 |
| `index/search/outline/turns` | 只写 ctxgit 索引 | 否 | 可选的本地历史检查命令，不参与合并 |

模型不参与父任务判断、差集计算或会话文本生成。

## 直接父边

`AncestryResolver.resolve_direct_parent` 的顺序固定：

1. 读取子 rollout 的 `session_meta.forked_from_id`。这是 Codex 原生 Fork 写入的精确标注。
2. 原生标注缺失时，从 `thread_spawn_edges` 接受唯一父边。
3. 原生标注覆盖该子任务的旧 SQLite 父边，避免陈旧边改变来源。
4. 父子必须位于规范化后相同 cwd；缺失、跨目录、自指、成环或多个旧父边均拒绝。
5. 相同 `turn_id` 的共享历史只做一致性检查，绝不建立推断父边。

因此嵌套链 `A -> B -> C` 中，C 的目标固定是 B，不会跳到家族最早的 A。父任务执行 `ctxgit plan` 时，只列出 `parent_id` 精确等于自己的直接子任务；零差集子任务会过滤。

## 有效历史与差集

rollout 先转换为完整 `TurnBlock`：

- completed 与 aborted 回合保留状态和原始记录；
- `thread_rolled_back.num_turns` 移除 UI 已回滚的尝试；
- 自动注入的环境、插件推荐和中止包装不进入可见内容指纹；
- 当前最后一条用户请求若精确匹配“合并”控制语义，可作为未完成源回合排除；
- 其他普通未完成回合、compaction 或可见边界外未知记录 fail closed。

差集键为 `(turn_id, content_fingerprint, status)`：

- 目标已有完全一致元组：重复，不复制；
- 相同 `turn_id` 但指纹或状态不同：冲突；
- 不同 `turn_id`：即使文字和时间相同也保留。

复制前，每个子任务独有回合都经过记录白名单和清洗检查。父任务已有回合全部保留；父子独有回合按 `(started_at, origin, turn_id)` 排序，同一时间父任务优先。合并不是字符串拼接，而是完整回合级的确定性并集。

## CLI 协议

只读规划：

```text
ctxgit plan CURRENT [--source DIRECT_CHILD] --json
```

子任务返回 `role=child`、`parent`、`source`、差集计数和父边证据。无父任务时返回 `role=parent`，并列出仍有独有回合的直接子任务。

写入：

```text
ctxgit merge CHILD [--into DIRECT_PARENT] [--dry-run] [--json]
ctxgit 合并 CHILD [--into DIRECT_PARENT] [--dry-run] [--json]
```

`--into` 只做断言，不能把子任务改投到其他祖先或无关任务。省略 CHILD 时先使用 `CODEX_THREAD_ID`；没有环境 ID 时，仅在当前 cwd 唯一存在可合并子任务时自动选择。

## 聊天流程

1. Skill 用环境 ID、visualization UUID 或原生任务列表定位当前任务。
2. 通过插件相对路径启动器执行 `--bootstrap-status --json`。
3. 执行 `ctxgit plan CURRENT --json`。
4. 当前为 child 且有差集时，执行一次 `ctxgit merge CURRENT --json`。
5. CLI 成功后，Skill 核对 source/target ID 并导航到父任务。

当前“合并”用户回合尚未完成，但它位于源任务，不会写入父任务；父任务必须空闲。父任务正在处理“合并”请求时不能安全替换自身 rollout，因此 Skill 只展示直接子任务，要求从选中的子任务发起。

Skill 不调用单独归档工具。父任务恢复与子任务归档属于 CLI 的同一 SQLite 事务，避免 Agent 成功写 rollout 后忘记归档，或归档后写入失败。

## 写入与回滚

`Merger.execute` 的顺序：

1. 计划时记录源/目标 rollout SHA-256。
2. 执行前重新核对 SHA-256，并备份双方 SQLite 行。
3. 创建父 rollout 的逐字备份与 journal。
4. 在同目录写完整临时 JSONL，重新解析并要求没有未完成回合。
5. 再次核对输入哈希，使用 `os.replace` 原子替换父 rollout。
6. SQLite `BEGIN IMMEDIATE`：更新父任务时间、解除父归档、归档子任务。
7. 记录 post-merge 哈希并完成 journal。

SQLite 或文件写入失败时恢复父 rollout 和双方行；回滚本身失败则 journal 标记 `rollback_needs_repair`。`undo` 要求父 rollout 仍等于 journal 的 post-merge 哈希，避免覆盖合并后的新工作。

## 自启动运行时

发布插件只调用 `scripts/ctxgit-launcher.ps1`。发布版 `runtime-bootstrap.json` 固定版本、Windows x64、GitHub Release URL、大小和 SHA-256。启动器用跨进程文件锁协调并发冷启动，下载到唯一临时文件，验证后原子移动；每次运行前重验缓存，损坏文件先隔离。

源码插件没有描述文件。直接运行时，启动器从插件根向上找项目名为 `ctxgit` 的 `pyproject.toml`；被 Codex 复制进缓存后，则从 `config.toml` 的对应本地 marketplace 路径定位同一个源码仓库。两条开发路径都要求缓存与源码插件版本完全一致，并且只使用仓库 `.venv`。发布模式和开发模式不会互相回退，也不使用全局 PATH。

这里只借鉴了 Context Mode 的插件相对路径、自举、完整性检查、缓存修复和 doctor 思路；ctxgit 不安装全量 Hooks，也不启动 MCP。

## 测试边界

所有写测试必须同时使用临时 `CODEX_HOME`、`CTXGIT_DATA_HOME` 和需要时的 `CTXGIT_RUNTIME_HOME`。覆盖重点包括：

- 原生父边、唯一旧父边、陈旧边覆盖、嵌套直接父任务；
- 缺失/跨目录/多父/环、共享历史无父边拒绝、turn ID 冲突；
- completed/aborted、回滚历史、自然语言控制回合、compaction 和普通未完成回合；
- 写入成功、父恢复、子归档、重复幂等、陈旧计划、SQLite 失败回滚和 undo guard；
- 启动器冷下载、缓存命中、并发、损坏修复、哈希/大小/版本/架构/网络失败；
- 冻结 EXE 的 doctor、dry-run、实际合并和重复合并。
