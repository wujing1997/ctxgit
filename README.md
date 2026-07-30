# ctxgit

[简体中文](README.zh-CN.md) | English

`ctxgit` is a local parent-child conversation merge tool for Codex Desktop and
CLI. It does one thing: resolve a Fork's direct parent, union the parent's
existing turns with child-only turns, write the result back to the parent, and
archive the child.

It creates no merge task, sends no context message, and has no bundle, ACK, or
MCP path. Manual commands and chat-triggered merges use the same Python CLI.

> [!WARNING]
> `ctxgit merge` reads and writes Codex private rollout and SQLite formats. This
> is alpha software. Test disposable Forks first. Unknown schemas, conflicting
> turns, compaction, ordinary in-progress turns, and a running target all fail
> closed.

## Result

In a child task created with Codex's native Fork action, say:

```text
merge
```

The plugin then:

1. Reads the child's `session_meta.forked_from_id` direct-parent annotation.
2. Calls `ctxgit plan <child-id> --json` to verify the parent and delta.
3. Calls `ctxgit merge <child-id> --json` without model-authored summarization.
4. Backs up the parent rollout and both SQLite rows, then adds complete
   child-only turns to the parent.
5. Restores the parent, archives the child in the same transaction, and
   navigates back to the parent after success.

Nested Forks merge one edge at a time. For `A -> B -> C`, merging C produces
`C -> B`; merge again from B when `B -> A` is wanted. Repeating a completed
merge returns `changed=false` and does not duplicate turns.

A parent task has no parent of its own. If `merge` is entered during an active
parent turn, the plugin lists direct children with unmerged context. Open the
chosen child and say `merge` there. Replacing the rollout currently being
written by Codex is intentionally unsupported.

## Parent resolution

Titles, activity, update time, and sidebar order never determine parenthood:

1. Prefer native `session_meta.forked_from_id` from the Codex Fork action.
2. For older tasks without it, accept only one `thread_spawn_edges` parent.
3. Parent and child must have the same normalized working directory.
4. Missing, cross-directory, self-referential, cyclic, or multiple legacy
   parent edges are rejected.
5. Shared turns are used for deduplication and conflict detection, never to
   guess parenthood, so sibling branches cannot be mistaken for parent/child.

## Merge rules

- Preserve every effective completed or aborted parent turn.
- Identify child-only turns by stable turn ID, verbatim content hash, and
  status.
- Order parent and child-exclusive turns by `(started_at, origin, turn_id)`,
  with the parent first on timestamp ties.
- Deduplicate an identical turn ID/content/status tuple; reject the same ID
  with different content or status.
- Apply `thread_rolled_back.num_turns` when deriving effective history.
- Allow the active source turn only when its latest request is a direct merge
  command, and never copy that control turn. Reject any other unfinished turn.
- Do not copy hidden reasoning, system/developer injections, or runtime state
  from the child.

Before writing, ctxgit rechecks source and target SHA-256, creates a byte-for-byte
backup and journal, validates a complete temporary JSONL, atomically replaces
the parent rollout, and updates archive state in a SQLite transaction. Failures
roll back. `ctxgit undo` works only while the parent remains unchanged after the
merge.

## Install a release

Version 0.2.0 initially supports Windows x64. Download and extract
`codex-thread-context-0.2.0.zip` from
[GitHub Releases](https://github.com/wujing1997/ctxgit/releases), then install
the extracted local marketplace:

```powershell
codex plugin marketplace add <extracted-release-directory>
codex plugin add codex-thread-context@personal
```

Start a new task after installation. No Python installation, `PATH` change, or
terminal merge command is required. The first time chat triggers a merge, the
plugin-relative `ctxgit-launcher.ps1` downloads the version-matched executable
from a pinned GitHub Release URL, verifies size and SHA-256, and caches it at:

```text
%LOCALAPPDATA%\ctxgit\runtimes\0.2.0\windows-x64\ctxgit.exe
```

The first merge needs access to `github.com/wujing1997/ctxgit` and can wait up
to 120 seconds. The verified cache works offline afterward and is checked on
every execution. A damaged file is quarantined as `ctxgit.exe.corrupt.*` before
redownload. Release mode never falls back to `PATH`, a repository `.venv`, or
another version.

Inspect bootstrap and doctor status from the extracted directory:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\plugins\codex-thread-context\scripts\ctxgit-launcher.ps1 --bootstrap-status --json
powershell -NoProfile -ExecutionPolicy Bypass -File .\plugins\codex-thread-context\scripts\ctxgit-launcher.ps1 doctor --json
```

`ExecutionPolicy Bypass` affects only that PowerShell process. It does not
modify persistent user or machine policy. Tests can override the cache root
with `CTXGIT_RUNTIME_HOME`.

## Manual CLI

After fully exiting Codex, preview and merge from an external terminal:

```powershell
ctxgit plan <child-task-id> --json
ctxgit merge <child-task-id> --dry-run --json
ctxgit merge <child-task-id> --json
```

The Chinese alias is also registered:

```powershell
ctxgit 合并 <child-task-id> --json
```

`--into <parent-task-id>` is an optional assertion; a target other than the
recorded direct parent is rejected. When the child ID is omitted, ctxgit first
uses `CODEX_THREAD_ID`, then auto-selects only if the working directory contains
exactly one mergeable child.

Other commands:

```text
ctxgit doctor [--json]
ctxgit undo MERGE_ID
ctxgit log [--json]
ctxgit index [--force]
ctxgit search QUERY
ctxgit outline THREAD_ID
ctxgit turns THREAD_ID [--start N] [--count N]
```

## Develop and release

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
.\.venv\Scripts\python -m unittest discover -s tests -v
.\scripts\build.ps1
.\scripts\package-release.ps1 -SkipBuild
```

The source plugin intentionally omits `runtime-bootstrap.json`. When run
directly, its launcher walks upward to this repository's `pyproject.toml`.
When Codex has copied it into the plugin cache, the launcher resolves the
registered local marketplace from `config.toml` and locates the same repository
there. Both paths use only the repository `.venv` and require no `PATH` setup.
Release assets are:

- `ctxgit-0.2.0-windows-x64.exe`
- `codex-thread-context-0.2.0.zip`
- `SHA256SUMS.txt`

The executable is neither committed to Git nor embedded in the plugin ZIP.
Packaging generates a descriptor with the real asset URL, size, and hash.
`scripts\smoke-release.py` uses temporary Codex data to verify version, doctor,
dry-run, an actual parent-child merge, archive restoration, and repeat
idempotence.

## Security and design

Rollouts, indexes, journals, and backups may contain complete messages, tool
output, local paths, or credentials. Protect `%LOCALAPPDATA%\ctxgit` like
`%USERPROFILE%\.codex`; never commit it or attach real rollouts to public issues.

- [Security policy](SECURITY.md)
- [Architecture and behavior (Chinese)](docs/architecture.zh-CN.md)
- [Design options comparison (Chinese)](docs/options-comparison.md)
- [Contributing](CONTRIBUTING.md)

## License

MIT
