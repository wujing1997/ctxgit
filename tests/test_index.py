from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctxgit.index import ContextIndex
from ctxgit.store import ThreadStore

from support import add_thread, completed_turn, create_state_db, write_rollout


class IndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.codex_home = self.root / "codex"
        self.data_home = self.root / "data"
        self.codex_home.mkdir()
        self.env = patch.dict(
            os.environ,
            {"CODEX_HOME": str(self.codex_home), "CTXGIT_DATA_HOME": str(self.data_home)},
        )
        self.env.start()
        self.state_db = self.codex_home / "state_5.sqlite"
        connection = create_state_db(self.state_db)
        self.rollout = self.codex_home / "history.jsonl"
        write_rollout(
            self.rollout,
            [
                completed_turn(
                    "one", "2026-01-01T00:00:01Z", "choose database", "Use SQLite FTS5"
                ),
                completed_turn(
                    "two", "2026-01-01T00:00:02Z", "needle requirement", "implemented"
                ),
            ],
        )
        add_thread(
            connection,
            "history",
            self.rollout,
            created_at=1,
            updated_at=2,
            title="Old project",
        )
        connection.commit()
        connection.close()
        self.index = ContextIndex(self.data_home / "context.sqlite", ThreadStore(self.state_db))

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def test_refresh_search_outline_and_bounded_read(self) -> None:
        result = self.index.refresh()
        self.assertEqual(result, {"indexed": 1, "skipped": 0, "removed": 0})
        self.assertEqual(self.index.refresh()["skipped"], 1)

        hits = self.index.search("needle")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].thread_id, "history")
        self.assertEqual(hits[0].turn_no, 2)

        outline = self.index.outline("history")
        self.assertEqual(outline["turn_count"], 2)
        self.assertIn("choose database", outline["turns"][0]["preview"])

        turns = self.index.read_turns("history", start=2, count=1)
        self.assertEqual(turns["count"], 1)
        self.assertEqual(turns["turns"][0]["turn_no"], 2)
        self.assertIn("needle requirement", turns["turns"][0]["text"])

        with self.assertRaisesRegex(ValueError, "Invalid FTS5"):
            self.index.search('"unterminated')


if __name__ == "__main__":
    unittest.main()
