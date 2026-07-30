# Security policy

## Private-format warning

`ctxgit merge` and `ctxgit undo` write Codex private rollout and SQLite formats.
They are not public compatibility APIs. Unknown or incompatible data must fail
closed.

Before a merge write, ctxgit must:

- require a native direct-parent annotation or one unambiguous legacy parent;
- require the same normalized working directory;
- validate SQLite schema and rollout invariants;
- reject an active target, ordinary unfinished source turn, unsafe compaction,
  unknown meaningful record, or conflicting turn ID;
- hash source and target before planning and recheck both before replacement;
- create a byte-for-byte parent rollout backup and save both SQLite rows;
- validate the complete generated JSONL before atomic replacement;
- restore the parent and archive the child in one SQLite transaction.

Do not use `--allow-unknown-version` on important tasks. It exists for fixture
testing and deliberate compatibility work.

## Chat-triggered writes

The chat Skill may call the same CLI while the child task is active only because
the active child control turn is recognized and excluded. The direct parent
must be idle. The Skill must never attempt to replace the currently active
parent rollout, relax the target-incomplete check, independently archive a task,
or invent a parent from title/activity/shared text.

CLI success is determined by the local transaction result, not by an Agent
summary. The Skill verifies returned source and target IDs before navigation.
An uncertain error is reported without automatic retry; journals and hashes
support a later explicit inspection or retry.

## Runtime bootstrap trust boundary

The release plugin includes `runtime-bootstrap.json` with plugin/runtime
version, Windows x64 platform, exact GitHub Release URL, byte size, and SHA-256.
The launcher accepts only the matching asset under
`github.com/wujing1997/ctxgit`. Localhost HTTP is accepted only with the
test-only `CTXGIT_BOOTSTRAP_TEST=1`; do not set it in normal use.

Every invocation verifies the cached executable. Cold download uses an
exclusive cross-process lock, uniquely named partial file, integrity check, and
atomic move. A damaged cache is quarantined before redownload. Release mode
never falls back to `PATH`, a source checkout, `.venv`, or another version.

The trust boundary includes the plugin ZIP and descriptor, the
`wujing1997/ctxgit` GitHub repository and release workflow, and published
checksums. HTTPS protects transport and SHA-256 binds the executable to the
installed descriptor, but neither protects against a compromised publisher
changing both asset and descriptor. Verify `SHA256SUMS.txt` when using mirrors.

`-ExecutionPolicy Bypass` applies only to the launcher PowerShell process. It
does not modify persistent user, machine, or Group Policy settings.
`CTXGIT_RUNTIME_HOME` changes only the cache root and should use access controls
comparable to `%LOCALAPPDATA%`.

## Sensitive local data

Rollouts and index data contain conversation text and tool output. Merge
journals include a complete parent rollout backup and SQLite row snapshots.
They may expose prompts, paths, credentials, or personal data.

By default ctxgit data lives under `%LOCALAPPDATA%\ctxgit`. Protect it like the
Codex home directory. Do not commit it, place it on a public sync share, or
attach it to an issue. Runtime binaries under the same root contain no task
history, but the plugin and runtime caches must remain writable only by the
current user.

All automated write tests must set temporary `CODEX_HOME` and
`CTXGIT_DATA_HOME`; launcher tests also set temporary `CTXGIT_RUNTIME_HOME`.
Never run write-path regression tests against real Codex data. Read-only
inspection of real tasks must not be silently promoted into a merge.

## Reporting a vulnerability

Open a private GitHub security advisory. Do not attach real rollout files.
Provide a minimized synthetic fixture with no secrets or personal data.
