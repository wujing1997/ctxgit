from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable


def session_meta(version: str = "0.145.1") -> dict:
    return {
        "timestamp": "2026-01-01T00:00:00Z",
        "type": "session_meta",
        "payload": {"id": "session", "cli_version": version},
    }


def completed_turn(turn_id: str, started_at: str, user: str, assistant: str) -> list[dict]:
    return [
        {
            "timestamp": started_at,
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": turn_id},
        },
        {
            "timestamp": started_at,
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": user}],
            },
        },
        {
            "timestamp": started_at,
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": assistant}],
            },
        },
        {
            "timestamp": started_at,
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": turn_id},
        },
    ]


def incomplete_turn(turn_id: str, started_at: str, user: str) -> list[dict]:
    return [
        {
            "timestamp": started_at,
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": turn_id},
        },
        {
            "timestamp": started_at,
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": user}],
            },
        },
    ]


def write_rollout(path: Path, turns: Iterable[list[dict]], version: str = "0.145.1") -> None:
    records = [session_meta(version)]
    for turn in turns:
        records.extend(turn)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")


def append_records(path: Path, records: Iterable[dict]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")


def create_state_db(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY,
            rollout_path TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            recency_at INTEGER NOT NULL,
            recency_at_ms INTEGER NOT NULL,
            cwd TEXT NOT NULL,
            title TEXT NOT NULL,
            archived INTEGER NOT NULL DEFAULT 0,
            archived_at INTEGER,
            cli_version TEXT NOT NULL,
            git_sha TEXT,
            git_branch TEXT,
            history_mode TEXT
        );
        CREATE TABLE thread_spawn_edges (
            parent_thread_id TEXT NOT NULL,
            child_thread_id TEXT NOT NULL
        );
        """
    )
    return connection


def add_thread(
    connection: sqlite3.Connection,
    thread_id: str,
    rollout_path: Path,
    *,
    created_at: int,
    updated_at: int,
    title: str,
    cwd: str = "C:\\work\\demo",
    version: str = "0.145.1",
) -> None:
    connection.execute(
        """
        INSERT INTO threads(
            id, rollout_path, created_at, updated_at, updated_at_ms,
            recency_at, recency_at_ms, cwd, title, archived, archived_at,
            cli_version, git_sha, git_branch, history_mode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, ?)
        """,
        (
            thread_id,
            str(rollout_path),
            created_at,
            updated_at,
            updated_at * 1000,
            updated_at,
            updated_at * 1000,
            cwd,
            title,
            version,
            "abc123",
            "main",
            "full",
        ),
    )


def add_edge(connection: sqlite3.Connection, parent: str, child: str) -> None:
    connection.execute(
        "INSERT INTO thread_spawn_edges(parent_thread_id, child_thread_id) VALUES (?, ?)",
        (parent, child),
    )
