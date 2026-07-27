from __future__ import annotations

import sqlite3
from pathlib import Path

from .errors import CompatibilityError
from .models import ParsedRollout

SUPPORTED_CLI_PREFIXES = ("0.145.", "0.146.0-alpha.3.")

_REQUIRED_THREAD_COLUMNS = {
    "id",
    "rollout_path",
    "created_at",
    "updated_at",
    "updated_at_ms",
    "recency_at",
    "recency_at_ms",
    "cwd",
    "title",
    "archived",
    "archived_at",
    "cli_version",
}


def inspect_state_schema(path: Path) -> list[str]:
    warnings: list[str] = []
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        missing_tables = {"threads", "thread_spawn_edges"} - tables
        if missing_tables:
            raise CompatibilityError(f"Missing required state tables: {sorted(missing_tables)}")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(threads)")}
        missing_columns = _REQUIRED_THREAD_COLUMNS - columns
        if missing_columns:
            raise CompatibilityError(f"Missing required threads columns: {sorted(missing_columns)}")
        if "history_mode" not in columns:
            warnings.append("threads.history_mode is absent; continuing with legacy history assumptions")
    finally:
        connection.close()
    return warnings


def inspect_rollout(parsed: ParsedRollout, *, allow_unknown_version: bool = False) -> list[str]:
    warnings: list[str] = []
    if not parsed.header or parsed.header[0].get("type") != "session_meta":
        raise CompatibilityError(f"Rollout does not begin with session_meta: {parsed.path}")
    if not parsed.cli_version:
        raise CompatibilityError(f"Rollout has no cli_version: {parsed.path}")
    if not parsed.cli_version.startswith(SUPPORTED_CLI_PREFIXES):
        message = (
            f"Unsupported Codex CLI version {parsed.cli_version!r}; "
            f"supported prefixes are {SUPPORTED_CLI_PREFIXES}"
        )
        if not allow_unknown_version:
            raise CompatibilityError(message)
        warnings.append(message)
    if not parsed.turns:
        warnings.append(f"Rollout has no completed turns: {parsed.path}")
    if parsed.ignored_partial_line:
        warnings.append(f"Ignored a trailing partial JSON line in active source {parsed.path}")
    return warnings
