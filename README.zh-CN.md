# ctxgit

简体中文 | [English](README.md)

`ctxgit` 是一个面向 Codex Desktop 的实验性本地会话合并与上下文迁移工具。

它主要解决两个问题：

1. 将短期 Codex Fork 直接合并回原主任务，不创建额外的 merge 任务，也不调用模型。
2. 为旧的本地 Codex 任务建立索引，通过只读 MCP 将相关历史提供给新任务，使新任务可以先获取紧凑摘要，再按需读取具体细节。

> [!WARNING]
> `ctxgit merge` 会修改 Codex 私有的本地 rollout 和 SQLite 数据格式。本项目目前处于 Alpha 阶段。它会默认拒绝未知的数据结构，并在每次写入前创建备份，但仍建议先在可丢弃的测试任务上验证，再用于重要会话。

## 功能

- 安装插件后，在聊天中说“合并”即可执行在线逻辑合并。
- 使用 `ctxgit merge` 执行零模型调用的会话合并。
- 以完整回合为原子单位，确保用户消息、助手回复和工具调用不会被拆开。
- 通过最长共同前缀和幂等回合指纹识别共同祖先与重复内容。
- 支持 dry-run 预览、版本与 schema 防护、合并日志及安全撤销。
- 合并后默认归档来源任务，可用 `--keep-source` 保留。
- 使用 SQLite FTS5 为本地会话建立增量全文索引。
- 通过只读 MCP 搜索任务、查看回合概览、读取指定回合和工具输出。
- 提供 Codex Skill，将旧项目上下文迁移到新任务。
- 提供可选的 `/prompts:merge` 和 `/prompts:context` 兼容入口。

## 在聊天中合并

`merge-current-fork` Skill 是推荐的日常入口。在同目录 Fork 中直接说：

```text
合并
```

也可以显式调用：

```text
$merge-current-fork
```

Agent 会使用 Codex 原生任务工具识别当前 Fork 和唯一主任务，读取双方历史，提取
分支独有内容，将紧凑上下文简报发送给主任务；主任务成功接收后才归档来源 Fork，
最后自动切回主任务。用户不需要打开终端。

这属于“在线逻辑合并”：它在主任务末尾追加一条上下文导入回合，会消耗模型
token，但可以在 Codex Desktop 打开时完成。它不会把原始 rollout 回合按时间重新
排列。只有确实需要零模型调用、按时间重写历史时才使用离线 `ctxgit merge`；在
Windows 上执行离线模式前必须完全退出 Codex Desktop，以释放目标文件锁。

## 从源码开始

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[mcp]"
.\.venv\Scripts\ctxgit doctor
.\.venv\Scripts\ctxgit merge --dry-run
```

如果 Codex 集成终端没有提供 `CODEX_THREAD_ID`，`ctxgit` 会根据当前工作目录自动识别简单的 Fork 对。只有该目录中恰好存在两个未归档 Codex 任务时才允许自动推断：创建时间较新的任务作为来源 Fork，较旧的任务作为目标主任务，并且双方仍必须通过共同祖先校验。

```powershell
ctxgit merge --dry-run
ctxgit merge
```

`--dry-run` 只生成合并计划，不写入 rollout 或 SQLite。确认目标任务与新增回合数量正确后，再执行正式合并。

如果当前目录中存在三个以上的任务，或候选关系存在歧义，必须显式指定来源和目标：

```powershell
ctxgit merge <来源任务ID> --into <主任务ID>
```

合并成功后，新历史会直接写入原主任务，来源任务默认归档。需要从旧位置继续时，可以重新 Fork。

## 命令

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

运行 `ctxgit <命令> --help` 可以查看安全选项、JSON 输出和完整参数。

### 合并

```powershell
# 预览当前 Fork 合并回父任务的结果
ctxgit merge --dry-run

# 执行合并并默认归档来源任务
ctxgit merge

# 指定来源和目标，并保留来源任务
ctxgit merge <来源任务ID> --into <主任务ID> --keep-source
```

合并时会：

1. 验证 Codex SQLite schema、rollout 格式和 CLI 版本。
2. 查找双方最后一个共同的完整回合。
3. 保留共同祖先一次，将两边独有回合按时间顺序交错排列。
4. 检查计划生成后来源和目标文件是否发生变化。
5. 备份主任务 rollout 和相关 SQLite 行。
6. 原子替换主任务 rollout，并更新 Codex 任务索引。

目标任务存在未完成回合时，合并会被拒绝。来源任务存在普通未完成回合时也会被拒绝；只有带有 `CTXGIT_CONTROL:merge` 标记的兼容 Prompt 控制回合可以被安全忽略。

### 撤销

每次成功合并都会返回一个 `MERGE_ID`：

```powershell
ctxgit undo <MERGE_ID>
```

只有主任务在合并后没有继续发生变化时，自动撤销才会执行。如果主任务已经新增消息，`ctxgit` 会拒绝恢复旧备份，避免丢失后续工作。

### 搜索旧任务

```powershell
ctxgit index
ctxgit search "数据库迁移"
ctxgit outline <任务ID>
ctxgit turns <任务ID> --start 8 --count 4
```

索引和检索都在本地完成，不调用模型。`ctxgit mcp` 会启动只读 MCP server，向 Codex 提供以下能力：

- 搜索旧任务中的相关回合。
- 获取任务标题、工作目录和回合概览。
- 读取有限范围内的完整回合。
- 根据 call ID 读取特定工具输出。

MCP 不提供 merge、undo 或归档能力。

## 旧项目上下文迁移

仓库中的 `plugins/codex-thread-context` 包含只读 MCP 配置和 `$old-project-context` Skill。它采用以下流程：

1. 使用关键词搜索历史任务。
2. 对候选任务读取紧凑 outline。
3. 只读取相关的回合范围。
4. 在新任务中生成上下文简报。
5. 后续遇到细节缺口时，再读取原始回合或工具输出。

这样不需要一次性把旧项目的完整会话粘贴进新任务，同时所有原始上下文仍保留在本地并可按需访问。

## Token 行为

`ctxgit merge` 不调用模型，因此合并操作本身不消耗模型 token。

但在主任务下一次正常回复时，合并后的历史会像普通会话历史一样进入模型上下文，并按正常方式计费。

`/prompts:merge` 则不同：Codex 会把对应 Markdown 展开为一条用户消息，再交给模型处理。因此它会额外消耗一次模型回合，只是对 `ctxgit merge` 的便利包装，并不等于原生 `/merge` 命令。

## 可选自定义 Prompt

安装兼容 Prompt：

```powershell
.\scripts\install-prompts.ps1
```

安装后可以使用：

- `/prompts:merge`
- `/prompts:context`

它们是 Markdown 自定义 Prompt，不是 Codex 原生斜杠命令。

## 构建 Windows 可执行文件

```powershell
.\scripts\build.ps1
```

脚本会先运行单元测试，再安装 MCP 与 PyInstaller 构建依赖，最终生成：

```text
dist\ctxgit.exe
```

核心合并路径仅使用 Python 标准库；MCP 是可选依赖。

## 安全与兼容性

写入前请阅读 [SECURITY.md](SECURITY.md)。

- 当前写路径只允许已明确支持的 Codex CLI 版本。
- 未知 schema 或事件结构会使 merge 和 undo 进入拒绝写入状态。
- 每次正式合并前都会创建完整备份和 journal。
- 合并计划与执行之间如果检测到文件变化，会要求重新生成计划。
- 测试必须使用临时 `CODEX_HOME` 和 `CTXGIT_DATA_HOME`，不得写入真实用户数据。
- 本地上下文索引和合并备份可能包含完整消息、工具输出、路径或敏感数据，应按照 Codex 原始会话目录的安全级别管理。

只读搜索、outline 和诊断能力可以在写路径不兼容时继续使用。

## 设计文档

- [架构与行为](docs/architecture.zh-CN.md)
- [方案对比](docs/options-comparison.md)
- [安全策略](SECURITY.md)
- [贡献指南](CONTRIBUTING.md)

## 许可证

MIT
