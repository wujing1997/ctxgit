from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

JsonRecord = dict[str, Any]


@dataclass(slots=True)
class ThreadInfo:
    id: str
    rollout_path: Path
    created_at: int
    updated_at: int
    cwd: str
    title: str
    archived: bool
    cli_version: str
    git_sha: str | None = None
    git_branch: str | None = None
    row: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class TurnBlock:
    turn_id: str
    started_at: str
    records: list[JsonRecord]
    preamble: list[JsonRecord] = field(default_factory=list)
    origin: Literal["target", "source"] = "target"
    status: Literal["completed", "aborted"] = "completed"
    fingerprint: str = ""


@dataclass(slots=True)
class ParsedRollout:
    path: Path
    records: list[JsonRecord]
    header: list[JsonRecord]
    turns: list[TurnBlock]
    tail: list[JsonRecord]
    incomplete_turn_id: str | None
    ignored_partial_line: bool
    cli_version: str
    forked_from_id: str | None = None


@dataclass(slots=True)
class MergePlan:
    source: ThreadInfo
    target: ThreadInfo
    common_turns: int
    source_turns_total: int
    target_turns_total: int
    source_turns_added: int
    duplicate_source_turns: int
    merged_records: list[JsonRecord]
    ordered_turns: list[TurnBlock]
    source_sha256: str
    target_sha256: str
    warnings: list[str] = field(default_factory=list)
    common_prefix_turns: int = 0

    def summary(self) -> dict[str, Any]:
        return {
            "source_thread_id": self.source.id,
            "target_thread_id": self.target.id,
            "common_turns": self.common_turns,
            "common_prefix_turns": self.common_prefix_turns,
            "source_turns_total": self.source_turns_total,
            "target_turns_total": self.target_turns_total,
            "source_turns_added": self.source_turns_added,
            "duplicate_source_turns": self.duplicate_source_turns,
            "result_record_count": len(self.merged_records),
            "warnings": self.warnings,
        }
