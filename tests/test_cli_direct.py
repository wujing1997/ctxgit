from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ctxgit.cli import main
from ctxgit.rollout import parse_rollout

from support import (
    add_thread,
    completed_turn,
    create_state_db,
    incomplete_turn,
    write_rollout,
)


class DirectCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.codex_home = self.root / "codex"
        self.data_home = self.root / "data"
        self.sessions = self.codex_home / "sessions"
        self.sessions.mkdir(parents=True)
        self.env = patch.dict(
            os.environ,
            {
                "CODEX_HOME": str(self.codex_home),
                "CTXGIT_DATA_HOME": str(self.data_home),
            },
        )
        self.env.start()
        self.state_db = self.codex_home / "state_5.sqlite"
        self.connection = create_state_db(self.state_db)
        self.parent_path = self.sessions / "parent.jsonl"
        self.child_path = self.sessions / "child.jsonl"
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        child = completed_turn("child-only", "2026-01-01T00:00:02Z", "fork", "done")
        control = incomplete_turn("merge-control", "2026-01-01T00:00:03Z", "合并")
        write_rollout(self.parent_path, [common])
        write_rollout(
            self.child_path,
            [common, child, control],
            forked_from_id="parent",
        )
        add_thread(
            self.connection,
            "parent",
            self.parent_path,
            created_at=1,
            updated_at=10,
            title="Parent",
        )
        add_thread(
            self.connection,
            "child",
            self.child_path,
            created_at=2,
            updated_at=20,
            title="Child",
        )
        self.connection.execute(
            "UPDATE threads SET archived = 1, archived_at = 5 WHERE id = 'parent'"
        )
        self.connection.commit()

    def tearDown(self) -> None:
        self.connection.close()
        self.env.stop()
        self.temp.cleanup()

    def run_json(self, arguments: list[str]) -> tuple[int, dict]:
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(arguments)
        return result, json.loads(output.getvalue())

    def test_plan_reports_direct_parent_and_parent_reports_child(self) -> None:
        status, child_plan = self.run_json(["plan", "child", "--json"])
        self.assertEqual(status, 0)
        self.assertEqual(child_plan["role"], "child")
        self.assertEqual(child_plan["parent"]["id"], "parent")
        self.assertEqual(child_plan["source"]["delta_turns"], 1)

        status, parent_plan = self.run_json(["plan", "parent", "--json"])
        self.assertEqual(status, 0)
        self.assertEqual(parent_plan["role"], "parent")
        self.assertEqual(parent_plan["action"], "select_child")
        self.assertEqual([item["id"] for item in parent_plan["candidates"]], ["child"])

    def test_chinese_merge_alias_writes_parent_and_archives_child(self) -> None:
        status, result = self.run_json(["合并", "child", "--json"])
        self.assertEqual(status, 0)
        self.assertTrue(result["changed"])
        self.assertEqual(result["source_thread_id"], "child")
        self.assertEqual(result["target_thread_id"], "parent")
        self.assertEqual(
            [turn.turn_id for turn in parse_rollout(self.parent_path).turns],
            ["common", "child-only"],
        )
        rows = dict(
            self.connection.execute(
                "SELECT id, archived FROM threads WHERE id IN ('parent', 'child')"
            ).fetchall()
        )
        self.assertEqual(rows, {"parent": 0, "child": 1})


if __name__ == "__main__":
    unittest.main()
