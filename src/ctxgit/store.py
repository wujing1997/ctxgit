from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from .compatibility import inspect_state_schema
from .errors import CompatibilityError, MergeConflictError
from .models import ThreadInfo
from .paths import find_state_db, same_path


class ThreadStore:
    def __init__(self, state_db: Path | None = None) -> None:
        self.state_db = state_db or find_state_db()

    def check_schema(self) -> list[str]:
        return inspect_state_schema(self.state_db)

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        if readonly:
            connection = sqlite3.connect(f"file:{self.state_db}?mode=ro", uri=True)
        else:
            connection = sqlite3.connect(self.state_db)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def get_thread(self, thread_id: str) -> ThreadInfo:
        connection = self._connect(readonly=True)
        try:
            row = connection.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        finally:
            connection.close()
        if row is None:
            raise MergeConflictError(f"Unknown Codex thread: {thread_id}")
        data = dict(row)
        rollout_path = Path(str(data["rollout_path"]))
        if not rollout_path.exists():
            raise MergeConflictError(f"Rollout does not exist for {thread_id}: {rollout_path}")
        return ThreadInfo(
            id=str(data["id"]),
            rollout_path=rollout_path,
            created_at=int(data["created_at"]),
            updated_at=int(data["updated_at"]),
            cwd=str(data["cwd"]),
            title=str(data["title"]),
            archived=bool(data["archived"]),
            cli_version=str(data.get("cli_version") or ""),
            git_sha=data.get("git_sha"),
            git_branch=data.get("git_branch"),
            row=data,
        )

    def parent_of(self, child_thread_id: str) -> str | None:
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                "SELECT parent_thread_id FROM thread_spawn_edges WHERE child_thread_id = ?",
                (child_thread_id,),
            ).fetchall()
        finally:
            connection.close()
        if len(rows) > 1:
            raise CompatibilityError(f"Multiple parent edges found for {child_thread_id}")
        return str(rows[0][0]) if rows else None

    def spawn_edges(self) -> list[tuple[str, str]]:
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                "SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges"
            ).fetchall()
        finally:
            connection.close()
        return [(str(row[0]), str(row[1])) for row in rows]

    def candidate_parents(self, child: ThreadInfo, limit: int = 10) -> list[ThreadInfo]:
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                """
                SELECT id FROM threads
                WHERE id <> ? AND cwd = ? AND created_at <= ?
                ORDER BY updated_at DESC LIMIT ?
                """,
                (child.id, child.cwd, child.created_at, limit),
            ).fetchall()
        finally:
            connection.close()
        return [self.get_thread(str(row[0])) for row in rows]

    def list_threads(self, *, cwd: str | None = None, include_archived: bool = False) -> list[ThreadInfo]:
        clauses: list[str] = []
        params: list[Any] = []
        if cwd is not None:
            clauses.append("cwd = ?")
            params.append(cwd)
        if not include_archived:
            clauses.append("archived = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                f"SELECT id FROM threads {where} ORDER BY updated_at DESC", params
            ).fetchall()
        finally:
            connection.close()
        return [self.get_thread(str(row[0])) for row in rows]

    def threads_for_cwd(
        self, cwd: str | Path, *, include_archived: bool = False
    ) -> list[ThreadInfo]:
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                "SELECT id, cwd, archived FROM threads ORDER BY created_at, id"
            ).fetchall()
        finally:
            connection.close()
        matches = [
            str(row["id"])
            for row in rows
            if (include_archived or not bool(row["archived"]))
            and same_path(str(row["cwd"]), cwd)
        ]
        return [self.get_thread(thread_id) for thread_id in matches]

    def backup_rows(self, thread_ids: list[str]) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in thread_ids)
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                f"SELECT * FROM threads WHERE id IN ({placeholders})", thread_ids
            ).fetchall()
        finally:
            connection.close()
        return [dict(row) for row in rows]

    def commit_merge(self, target_id: str, source_id: str, *, archive_source: bool) -> None:
        now_s = int(time.time())
        now_ms = int(time.time() * 1000)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            target_update = connection.execute(
                """
                UPDATE threads
                SET updated_at = ?, updated_at_ms = ?, recency_at = ?, recency_at_ms = ?,
                    archived = 0, archived_at = NULL
                WHERE id = ?
                """,
                (now_s, now_ms, now_s, now_ms, target_id),
            )
            if target_update.rowcount != 1:
                raise MergeConflictError(f"Target thread disappeared during merge: {target_id}")
            if archive_source:
                source_update = connection.execute(
                    "UPDATE threads SET archived = 1, archived_at = ? WHERE id = ?",
                    (now_s, source_id),
                )
                if source_update.rowcount != 1:
                    raise MergeConflictError(
                        f"Source thread disappeared during merge: {source_id}"
                    )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def restore_rows(self, rows: list[dict[str, Any]]) -> None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            for row in rows:
                columns = [column for column in row if column != "id"]
                assignments = ", ".join(f'"{column}" = ?' for column in columns)
                values = [row[column] for column in columns]
                values.append(row["id"])
                restored = connection.execute(
                    f'UPDATE threads SET {assignments} WHERE id = ?', values
                )
                if restored.rowcount != 1:
                    raise MergeConflictError(
                        f"Thread disappeared while restoring merge state: {row['id']}"
                    )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
