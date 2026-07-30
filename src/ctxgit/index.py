from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .paths import ensure_data_dirs
from .rollout import extract_turn_text, parse_rollout, record_subtype
from .store import ThreadStore


@dataclass(slots=True)
class SearchHit:
    thread_id: str
    turn_no: int
    title: str
    cwd: str
    snippet: str
    rank: float


class ContextIndex:
    def __init__(self, path: Path | None = None, store: ThreadStore | None = None) -> None:
        self.path = path or ensure_data_dirs() / "state" / "context-index.sqlite"
        self.store = store or ThreadStore()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS indexed_threads (
                thread_id TEXT PRIMARY KEY,
                rollout_path TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                file_mtime_ns INTEGER NOT NULL,
                title TEXT NOT NULL,
                cwd TEXT NOT NULL,
                updated_at INTEGER NOT NULL,
                turn_count INTEGER NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS turn_fts USING fts5(
                thread_id UNINDEXED,
                turn_no UNINDEXED,
                title,
                cwd,
                content,
                tokenize='unicode61'
            );
            """
        )
        return connection

    def refresh(self, *, force: bool = False) -> dict[str, int]:
        threads = self.store.list_threads(include_archived=True)
        connection = self._connect()
        indexed = skipped = removed = 0
        try:
            known_ids: set[str] = set()
            for thread in threads:
                known_ids.add(thread.id)
                stat = thread.rollout_path.stat()
                previous = connection.execute(
                    "SELECT file_size, file_mtime_ns FROM indexed_threads WHERE thread_id = ?",
                    (thread.id,),
                ).fetchone()
                if (
                    not force
                    and previous
                    and previous["file_size"] == stat.st_size
                    and previous["file_mtime_ns"] == stat.st_mtime_ns
                ):
                    skipped += 1
                    continue
                parsed = parse_rollout(thread.rollout_path, tolerate_trailing_partial=True)
                connection.execute("DELETE FROM turn_fts WHERE thread_id = ?", (thread.id,))
                for turn_no, turn in enumerate(parsed.turns, start=1):
                    connection.execute(
                        "INSERT INTO turn_fts(thread_id, turn_no, title, cwd, content) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            thread.id,
                            turn_no,
                            thread.title,
                            thread.cwd,
                            extract_turn_text(turn, include_tools=True),
                        ),
                    )
                connection.execute(
                    """
                    INSERT INTO indexed_threads(
                        thread_id, rollout_path, file_size, file_mtime_ns,
                        title, cwd, updated_at, turn_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(thread_id) DO UPDATE SET
                        rollout_path=excluded.rollout_path,
                        file_size=excluded.file_size,
                        file_mtime_ns=excluded.file_mtime_ns,
                        title=excluded.title,
                        cwd=excluded.cwd,
                        updated_at=excluded.updated_at,
                        turn_count=excluded.turn_count
                    """,
                    (
                        thread.id,
                        str(thread.rollout_path),
                        stat.st_size,
                        stat.st_mtime_ns,
                        thread.title,
                        thread.cwd,
                        thread.updated_at,
                        len(parsed.turns),
                    ),
                )
                indexed += 1

            stale = [
                str(row[0])
                for row in connection.execute("SELECT thread_id FROM indexed_threads")
                if str(row[0]) not in known_ids
            ]
            for thread_id in stale:
                connection.execute("DELETE FROM turn_fts WHERE thread_id = ?", (thread_id,))
                connection.execute(
                    "DELETE FROM indexed_threads WHERE thread_id = ?", (thread_id,)
                )
                removed += 1
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return {"indexed": indexed, "skipped": skipped, "removed": removed}

    def search(self, query: str, *, limit: int = 10) -> list[SearchHit]:
        if not query.strip():
            return []
        connection = self._connect()
        try:
            try:
                rows = connection.execute(
                    """
                    SELECT thread_id, CAST(turn_no AS INTEGER) AS turn_no, title, cwd,
                           snippet(turn_fts, 4, '[', ']', ' ... ', 24) AS snippet,
                           bm25(turn_fts) AS rank
                    FROM turn_fts
                    WHERE turn_fts MATCH ?
                    ORDER BY rank LIMIT ?
                    """,
                    (query, max(1, min(limit, 100))),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                raise ValueError(f"Invalid FTS5 search query: {query!r}") from exc
        finally:
            connection.close()
        return [SearchHit(**dict(row)) for row in rows]

    def outline(self, thread_id: str) -> dict[str, Any]:
        thread = self.store.get_thread(thread_id)
        parsed = parse_rollout(thread.rollout_path, tolerate_trailing_partial=True)
        turns = []
        for number, turn in enumerate(parsed.turns, start=1):
            text = extract_turn_text(turn, include_tools=False).replace("\n", " ")
            turns.append(
                {
                    "turn_no": number,
                    "turn_id": turn.turn_id,
                    "started_at": turn.started_at,
                    "preview": text[:240],
                }
            )
        return {
            "thread_id": thread.id,
            "title": thread.title,
            "cwd": thread.cwd,
            "updated_at": thread.updated_at,
            "archived": thread.archived,
            "fork_parent_id": parsed.forked_from_id,
            "turn_count": len(turns),
            "turns": turns,
        }

    def read_turns(
        self,
        thread_id: str,
        *,
        start: int = 1,
        count: int = 5,
        include_tools: bool = False,
    ) -> dict[str, Any]:
        thread = self.store.get_thread(thread_id)
        parsed = parse_rollout(thread.rollout_path, tolerate_trailing_partial=True)
        start_index = max(0, start - 1)
        selected = parsed.turns[start_index : start_index + max(1, min(count, 50))]
        return {
            "thread_id": thread.id,
            "title": thread.title,
            "start": start_index + 1,
            "count": len(selected),
            "turns": [
                {
                    "turn_no": start_index + offset,
                    "turn_id": turn.turn_id,
                    "started_at": turn.started_at,
                    "text": extract_turn_text(turn, include_tools=include_tools),
                }
                for offset, turn in enumerate(selected, start=1)
            ],
        }

    def read_tool_output(self, thread_id: str, call_id: str) -> dict[str, Any]:
        thread = self.store.get_thread(thread_id)
        parsed = parse_rollout(thread.rollout_path, tolerate_trailing_partial=True)
        matches: list[dict[str, Any]] = []
        for turn_no, turn in enumerate(parsed.turns, start=1):
            for record in turn.records:
                if record.get("type") != "response_item":
                    continue
                payload = record.get("payload")
                if not isinstance(payload, dict):
                    continue
                if record_subtype(record) not in {"custom_tool_call_output", "function_call_output"}:
                    continue
                if payload.get("call_id") == call_id or payload.get("id") == call_id:
                    matches.append({"turn_no": turn_no, "payload": payload})
        return {"thread_id": thread_id, "call_id": call_id, "matches": matches}


def hits_as_dicts(hits: list[SearchHit]) -> list[dict[str, Any]]:
    return [asdict(hit) for hit in hits]


def pretty_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
