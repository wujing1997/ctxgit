# Security policy

## Private-format warning

`ctxgit` reads and, for explicit merge or undo commands, writes files under the
local Codex home directory. These formats are not a public compatibility API.

Before any write, `ctxgit` must:

- validate the SQLite schema and rollout event invariants;
- refuse an active target task;
- create a byte-for-byte rollout backup;
- record the relevant thread rows and file hashes in a journal;
- validate the complete replacement JSONL before atomically replacing it.

Do not use `--allow-unknown-version` on important tasks. That flag exists for
fixture testing and deliberate compatibility work.

## Sensitive local copies

Merge journals contain complete rollout backups. The context index contains a
searchable plaintext copy of message and tool text. By default both live under
`%LOCALAPPDATA%\ctxgit`; treat that directory with the same sensitivity as the
Codex home directory. Do not commit it, sync it to a public location, or attach
it to an issue.

## Reporting a vulnerability

Open a private security advisory in the GitHub repository once the project is
published. Do not attach real rollout files: they can contain prompts, tool
outputs, file paths, credentials, or other private data. Provide a minimized,
synthetic fixture instead.
