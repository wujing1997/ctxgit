# ctxgit

[简体中文](README.zh-CN.md) | English

`ctxgit` is an experimental local conversation merge and context migration
tool for Codex Desktop.

It has two jobs:

1. Merge a short-lived Codex fork back into its original task without creating
   another task or invoking a model.
2. Index older local Codex tasks and expose their history through a read-only
   MCP server so a new task can load a compact summary and fetch details only
   when needed.

> [!WARNING]
> `ctxgit merge` edits Codex's private local rollout and SQLite formats. The
> project is alpha software. It refuses unknown schemas by default, creates a
> backup before every write, and should still be tested with disposable tasks
> before use on important history.

## Features

- Chat-driven online merge: say "merge this fork" after installing the plugin.
- Zero-model-call merge with `ctxgit merge`.
- Completed-turn atomicity: user, assistant, and tool events stay together.
- Longest-common-prefix detection and idempotent turn fingerprints.
- Dry-run previews, version/schema guards, merge journals, and safe undo.
- Automatic source-task archival after merge, with `--keep-source` override.
- Incremental SQLite FTS5 index for local conversation search.
- Read-only MCP tools for search, outlines, turns, and tool outputs.
- Codex Skill for old-project context migration.
- Optional `/prompts:merge` and `/prompts:context` compatibility wrappers.

## Merge From Chat

The `merge-current-fork` Skill is the recommended interactive entry point. In
a same-directory fork, say `merge this fork` or invoke
`$merge-current-fork`. The agent uses native Codex task tools to identify the
unique main task, send a compact source-only context brief to it, archive the
fork after successful delivery, and navigate to the main task.

This is an online logical merge. It works while Codex Desktop is open and does
not require the user to open a terminal, but it consumes a model turn and
appends a context-import turn instead of chronologically rewriting rollout
records. Use the offline CLI only when exact zero-model-call history rewriting
is required; Codex Desktop must be fully exited for Windows to release the
target rollout lock.

## Quick start from source

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[mcp]"
.\.venv\Scripts\ctxgit doctor
.\.venv\Scripts\ctxgit merge --dry-run
```

If `CODEX_THREAD_ID` is unavailable, `ctxgit` detects a simple fork pair from
the current working directory. Automatic detection is allowed only when that
directory contains exactly two unarchived Codex tasks: the newer task is the
source fork and the older task is the target. The common-turn check must still
pass.

```powershell
ctxgit merge --dry-run
ctxgit merge
```

If the directory contains more than two tasks or detection is otherwise
ambiguous, specify both task IDs:

```powershell
ctxgit merge <source-thread-id> --into <main-thread-id>
```

## Commands

```text
ctxgit doctor
ctxgit merge [SOURCE] [--into TARGET] [--dry-run]
ctxgit undo MERGE_ID
ctxgit log
ctxgit index
ctxgit search QUERY
ctxgit outline THREAD_ID
ctxgit turns THREAD_ID [--start N] [--count N]
ctxgit mcp
```

Run `ctxgit <command> --help` for all safety flags and JSON output options.

## Token behavior

`ctxgit merge` does not call a model. The operation itself therefore uses no
model tokens. On the next normal Codex response, the merged history becomes
part of the task context and is billed like any other conversation history.

The optional `/prompts:merge` wrapper is different: Codex expands the Markdown
file into a user message and sends it to a model, so that convenience path does
consume a small model turn.

## Plugin development

The repository contains a marketplace-backed plugin at
`plugins/codex-thread-context`. Its MCP configuration expects `ctxgit` to be on
`PATH`. The Skill uses only the read-only context tools; destructive merge is a
separate, explicit CLI action.

The design trade-offs and rejected alternatives are documented in
[docs/options-comparison.md](docs/options-comparison.md) (Chinese).
The merge invariants and component boundaries are in
[docs/architecture.zh-CN.md](docs/architecture.zh-CN.md).

## Optional custom prompts

Install the compatibility wrappers with:

```powershell
.\scripts\install-prompts.ps1
```

This adds `/prompts:merge` and `/prompts:context`. They are Markdown prompts,
not native Codex slash commands, so each invocation uses a model turn.

## Build a Windows executable

```powershell
.\scripts\build.ps1
```

The script creates `dist\ctxgit.exe`, runs the unit tests first, and bundles the
optional MCP dependency.

## Security and compatibility

Read [SECURITY.md](SECURITY.md) before enabling writes. Unknown Codex schema or
event shapes put merge and undo into read-only refusal mode. Search, outline,
and doctor remain available.

## License

MIT
