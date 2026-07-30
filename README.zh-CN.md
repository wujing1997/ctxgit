# ctxgit

简体中文 | [English](README.md)

`ctxgit` 是 Codex Desktop/CLI 的本地父子会话合并工具。它只做一件事：找到 Fork 的直接父任务，把父任务已有回合与子任务独有回合确定性拼接回父任务，然后归档子任务。

项目不创建额外 merge 任务，不发送上下文消息，不使用 bundle/ACK，也不启动 MCP。手动命令和聊天里的“合并”使用同一套 Python CLI。

> [!WARNING]
> `ctxgit merge` 会读写 Codex 私有 rollout 与 SQLite 格式，目前仍是 Alpha。先用可丢弃 Fork 测试。未知 schema、冲突回合、compaction、普通未完成回合或目标正在运行时都会拒绝写入。

## 最终效果

在一个由 Codex 原生 Fork 创建的子任务中输入：

```text
合并
```

插件会自动执行：

1. 从当前子任务的 `session_meta.forked_from_id` 找到直接父任务。
2. 调用 `ctxgit plan <子任务ID> --json` 核对父任务和独有回合数。
3. 调用 `ctxgit merge <子任务ID> --json`，不让模型摘要或改写会话文本。
4. CLI 备份父 rollout 与双方 SQLite 行，把子任务独有完整回合拼进父任务。
5. 同一事务中恢复父任务、归档子任务，成功后 Agent 导航回父任务。

嵌套 Fork 每次只合入直接父任务。例如 `A -> B -> C` 中，在 C 输入“合并”得到 `C -> B`；之后如需继续上收，再在 B 输入“合并”得到 `B -> A`。重复执行会返回 `changed=false`，不会重复插入回合。

父任务自身没有父任务。如果在父任务的活动回合中输入“合并”，插件只列出仍有独有上下文的直接子任务。为了避免在 Codex 正写入时替换当前父 rollout，用户需要打开选中的子任务并在那里输入“合并”。

## 父任务如何确定

父任务身份不看标题、active 状态、更新时间或侧栏顺序：

1. 首选 Codex 原生 `session_meta.forked_from_id`，这是正常侧栏 Fork 自带的精确来源标注。
2. 旧任务没有原生标注时，只接受唯一的 `thread_spawn_edges` 父边。
3. 父子任务必须位于规范化后相同的工作目录。
4. 父任务缺失、跨目录、自指、成环或存在多个旧父边时直接拒绝。
5. 共享回合只用于去重与冲突检测，不用于猜测父任务，因此不会把兄弟分支误当父子。

## 拼接规则

- 父任务所有有效 completed/aborted 回合全部保留。
- 子任务中父任务没有的完整回合按 `turn_id`、逐字内容哈希和状态识别。
- 父子独有回合按 `(started_at, origin, turn_id)` 稳定排序；同时间父任务在前。
- 相同 `turn_id` 且内容/状态一致只保留一次；相同 ID 内容或状态不同视为冲突。
- Codex 编辑/重试产生的 `thread_rolled_back` 按 `num_turns` 计算有效历史。
- 当前自然语言“合并”控制回合可以处于未完成状态，但不会复制进父任务；其他未完成回合拒绝合并。
- 隐藏 reasoning、系统/开发者注入和运行时状态不从子任务复制。

写入前后会重新核对源/目标 SHA-256，生成逐字备份与 journal，先验证完整临时 JSONL，再原子替换父 rollout，并在 SQLite 事务中恢复父任务、归档子任务。任一步失败都会回滚；`ctxgit undo` 只在父任务合并后未继续变化时恢复。

## 普通用户安装

0.2.0 首版正式支持 Windows x64。从 [GitHub Releases](https://github.com/wujing1997/ctxgit/releases) 下载并解压 `codex-thread-context-0.2.0.zip`，再安装解压后的本地 marketplace：

```powershell
codex plugin marketplace add <Release ZIP解压目录>
codex plugin add codex-thread-context@personal
```

安装后新建任务即可，不需要安装 Python、配置 `PATH` 或打开命令行执行合并。第一次在聊天中触发“合并”时，插件相对路径下的 `ctxgit-launcher.ps1` 从固定 GitHub Release URL 下载一次版本匹配的 EXE，验证大小和 SHA-256 后缓存到：

```text
%LOCALAPPDATA%\ctxgit\runtimes\0.2.0\windows-x64\ctxgit.exe
```

第一次合并需要连接 `github.com/wujing1997/ctxgit`，最长等待 120 秒；成功后可离线复用。每次执行都会重验缓存。损坏文件先隔离为 `ctxgit.exe.corrupt.*`，再重新下载；发布模式不回退到 `PATH`、仓库 `.venv` 或其他版本。

启动器状态与 doctor：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\plugins\codex-thread-context\scripts\ctxgit-launcher.ps1 --bootstrap-status --json
powershell -NoProfile -ExecutionPolicy Bypass -File .\plugins\codex-thread-context\scripts\ctxgit-launcher.ps1 doctor --json
```

`ExecutionPolicy Bypass` 只影响该 PowerShell 进程，不修改用户或系统策略。测试环境可用 `CTXGIT_RUNTIME_HOME` 覆盖缓存目录。

## 手动 CLI

完全退出 Codex 后，可在外部终端预览并合并：

```powershell
ctxgit plan <子任务ID> --json
ctxgit merge <子任务ID> --dry-run --json
ctxgit merge <子任务ID> --json
```

中文别名也可用：

```powershell
ctxgit 合并 <子任务ID> --json
```

`--into <父任务ID>` 是可选核对参数；如果它不是子任务记录的直接父任务，CLI 会拒绝。省略子任务 ID 时，CLI 先读 `CODEX_THREAD_ID`，否则只在当前目录恰好有一个可合并子任务时自动选择。

其他命令：

```text
ctxgit doctor [--json]
ctxgit undo MERGE_ID
ctxgit log [--json]
ctxgit index [--force]
ctxgit search QUERY
ctxgit outline THREAD_ID
ctxgit turns THREAD_ID [--start N] [--count N]
```

## 源码开发与发布

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
.\.venv\Scripts\python -m unittest discover -s tests -v
.\scripts\build.ps1
.\scripts\package-release.ps1 -SkipBuild
```

源码插件不提交 `runtime-bootstrap.json`。直接从仓库运行时，启动器向上查找 `pyproject.toml`；安装进 Codex 缓存后，启动器从 `config.toml` 中已登记的本地 marketplace 路径反查源码仓库。两种情况都只使用该仓库 `.venv`，无需配置 `PATH`。发布产物为：

- `ctxgit-0.2.0-windows-x64.exe`
- `codex-thread-context-0.2.0.zip`
- `SHA256SUMS.txt`

EXE 不提交进 Git，也不放进插件 ZIP。发布脚本根据真实 EXE 生成带固定 URL、大小和哈希的描述文件。`scripts\smoke-release.py` 在临时 Codex 数据中验证版本、doctor、dry-run、实际父子合并、归档恢复和重复合并幂等。

## 安全与文档

rollout、索引、备份和 journal 可能含完整消息、工具输出、路径或凭据。按 `%USERPROFILE%\.codex` 同等级保护 `%LOCALAPPDATA%\ctxgit`，不要提交到 Git、公共网盘或公开 issue。

- [架构与行为](docs/architecture.zh-CN.md)
- [方案对比](docs/options-comparison.md)
- [安全策略](SECURITY.md)
- [贡献指南](CONTRIBUTING.md)

## 许可证

MIT
