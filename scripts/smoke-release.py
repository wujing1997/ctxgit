from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from typing import Any


def _message(role: str, text: str, timestamp: str) -> dict[str, Any]:
    content_type = "input_text" if role == "user" else "output_text"
    return {
        "timestamp": timestamp,
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": role,
            "content": [{"type": content_type, "text": text}],
        },
    }


def _turn(turn_id: str, timestamp: str, user: str, assistant: str) -> list[dict[str, Any]]:
    return [
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": turn_id},
        },
        _message("user", user, timestamp),
        _message("assistant", assistant, timestamp),
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": turn_id},
        },
    ]


def _write_rollout(
    path: Path,
    thread_id: str,
    turns: list[list[dict[str, Any]]],
    *,
    parent_id: str | None = None,
) -> None:
    payload: dict[str, Any] = {"id": thread_id, "cli_version": "0.145.1"}
    if parent_id is not None:
        payload["forked_from_id"] = parent_id
    records: list[dict[str, Any]] = [
        {
            "timestamp": "2026-01-01T00:00:00Z",
            "type": "session_meta",
            "payload": payload,
        }
    ]
    for turn in turns:
        records.extend(turn)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")


def _create_state(path: Path, main_rollout: Path, branch_rollout: Path) -> None:
    connection = sqlite3.connect(path)
    try:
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
        rows = [
            ("main", str(main_rollout), 1, 10, "Main"),
            ("branch", str(branch_rollout), 2, 20, "Branch"),
        ]
        for thread_id, rollout, created, updated, title in rows:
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
                    rollout,
                    created,
                    updated,
                    updated * 1000,
                    updated,
                    updated * 1000,
                    r"C:\ctxgit-smoke",
                    title,
                    "0.145.1",
                    "smoke",
                    "main",
                    "full",
                ),
            )
        connection.execute(
            "INSERT INTO thread_spawn_edges(parent_thread_id, child_thread_id) VALUES (?, ?)",
            ("main", "branch"),
        )
        connection.commit()
    finally:
        connection.close()


def _run_json(command: list[str], environment: dict[str, str]) -> dict[str, Any]:
    result = subprocess.run(
        command,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(command)}\n{result.stderr}"
        )
    return json.loads(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test a frozen ctxgit release runtime.")
    parser.add_argument("executable", type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    executable = args.executable.resolve()
    if not executable.is_file():
        raise SystemExit(f"Runtime does not exist: {executable}")

    version = subprocess.run(
        [str(executable), "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if version.returncode != 0 or version.stdout.strip() != f"ctxgit {args.version}":
        raise RuntimeError(f"Unexpected version output: {version.stdout}{version.stderr}")

    with tempfile.TemporaryDirectory(prefix="ctxgit-release-smoke-") as directory:
        root = Path(directory)
        codex_home = root / "codex"
        data_home = root / "data"
        runtime_home = root / "runtimes"
        sessions = codex_home / "sessions"
        sessions.mkdir(parents=True)
        main_rollout = sessions / "main.jsonl"
        branch_rollout = sessions / "branch.jsonl"
        common = _turn("common", "2026-01-01T00:00:01Z", "start", "base")
        branch_only = _turn("branch-only", "2026-01-01T00:00:02Z", "fork", "done")
        _write_rollout(main_rollout, "main", [common])
        _write_rollout(branch_rollout, "branch", [common, branch_only], parent_id="main")
        _create_state(codex_home / "state_5.sqlite", main_rollout, branch_rollout)

        environment = os.environ.copy()
        environment.update(
            {
                "CODEX_HOME": str(codex_home),
                "CTXGIT_DATA_HOME": str(data_home),
                "CTXGIT_RUNTIME_HOME": str(runtime_home),
            }
        )
        environment.pop("CODEX_THREAD_ID", None)

        doctor = _run_json([str(executable), "doctor", "--json"], environment)
        if not doctor.get("ok") or doctor.get("ctxgit_version") != args.version:
            raise RuntimeError(f"Doctor did not pass: {json.dumps(doctor)}")

        dry_run = _run_json(
            [
                str(executable),
                "merge",
                "branch",
                "--into",
                "main",
                "--dry-run",
                "--json",
            ],
            environment,
        )
        if not dry_run.get("dry_run") or dry_run.get("source_turns_added") != 1:
            raise RuntimeError(f"Unexpected dry-run plan: {json.dumps(dry_run)}")

        merged = _run_json(
            [str(executable), "merge", "branch", "--into", "main", "--json"],
            environment,
        )
        if (
            not merged.get("changed")
            or merged.get("source_thread_id") != "branch"
            or merged.get("target_thread_id") != "main"
        ):
            raise RuntimeError(f"Unexpected merge result: {json.dumps(merged)}")
        main_text = main_rollout.read_text(encoding="utf-8")
        if "branch-only" not in main_text or "fork" not in main_text:
            raise RuntimeError("Merged parent rollout does not contain the child-only turn")
        connection = sqlite3.connect(codex_home / "state_5.sqlite")
        try:
            source_archived = connection.execute(
                "SELECT archived FROM threads WHERE id = 'branch'"
            ).fetchone()[0]
            target_archived = connection.execute(
                "SELECT archived FROM threads WHERE id = 'main'"
            ).fetchone()[0]
        finally:
            connection.close()
        if source_archived != 1 or target_archived != 0:
            raise RuntimeError("Merge did not archive the child and restore the parent")

        repeated = _run_json(
            [str(executable), "merge", "branch", "--into", "main", "--json"],
            environment,
        )
        if repeated.get("changed") is not False:
            raise RuntimeError(f"Repeated merge was not idempotent: {json.dumps(repeated)}")

    print(
        json.dumps(
            {
                "ok": True,
                "version": args.version,
                "doctor": True,
                "offline_dry_run": True,
                "direct_merge": True,
                "repeat_no_changes": True,
            },
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
