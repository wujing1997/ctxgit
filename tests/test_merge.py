from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctxgit.errors import CompatibilityError, JournalError, MergeConflictError
from ctxgit.journal import MergeJournal
from ctxgit.merge import Merger
from ctxgit.rollout import parse_rollout
from ctxgit.store import ThreadStore

from support import (
    add_edge,
    add_thread,
    aborted_turn,
    append_records,
    completed_turn,
    create_state_db,
    incomplete_turn,
    write_rollout,
)


class FailingStore(ThreadStore):
    def commit_merge(self, target_id: str, source_id: str, *, archive_source: bool) -> None:
        raise sqlite3.OperationalError("synthetic failure")


class MergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.codex_home = self.root / "codex"
        self.data_home = self.root / "ctxgit-data"
        self.codex_home.mkdir()
        self.rollouts = self.codex_home / "sessions"
        self.rollouts.mkdir()
        self.env = patch.dict(
            os.environ,
            {"CODEX_HOME": str(self.codex_home), "CTXGIT_DATA_HOME": str(self.data_home)},
        )
        self.env.start()
        self.state_db = self.codex_home / "state_5.sqlite"
        self.connection = create_state_db(self.state_db)
        self.target_path = self.rollouts / "target.jsonl"
        self.source_path = self.rollouts / "source.jsonl"

    def tearDown(self) -> None:
        self.connection.close()
        self.env.stop()
        self.temp.cleanup()

    def seed(
        self,
        *,
        target_turns: list[list[dict]],
        source_turns: list[list[dict]],
        target_version: str = "0.145.1",
        source_version: str = "0.145.1",
        add_parent_edge: bool = True,
    ) -> ThreadStore:
        write_rollout(self.target_path, target_turns, target_version)
        write_rollout(self.source_path, source_turns, source_version)
        add_thread(
            self.connection, "main", self.target_path, created_at=1, updated_at=20, title="Main"
        )
        add_thread(
            self.connection, "fork", self.source_path, created_at=10, updated_at=30, title="Fork"
        )
        if add_parent_edge:
            add_edge(self.connection, "main", "fork")
        self.connection.commit()
        return ThreadStore(self.state_db)

    def test_merge_interleaves_exclusive_turns_and_archives_source(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        target = completed_turn("target", "2026-01-01T00:00:04Z", "main work", "main done")
        source = completed_turn("source", "2026-01-01T00:00:03Z", "fork work", "fork done")
        store = self.seed(target_turns=[common, target], source_turns=[common, source])

        merger = Merger(store)
        plan = merger.plan("fork", None)
        self.assertEqual(plan.common_turns, 1)
        self.assertEqual(plan.source_turns_added, 1)
        self.assertEqual([turn.turn_id for turn in plan.ordered_turns], ["common", "source", "target"])

        merge_id = merger.execute(plan)
        self.assertIsNotNone(merge_id)
        parsed = parse_rollout(self.target_path)
        self.assertEqual([turn.turn_id for turn in parsed.turns], ["common", "source", "target"])
        archived = self.connection.execute(
            "SELECT archived FROM threads WHERE id = 'fork'"
        ).fetchone()[0]
        self.assertEqual(archived, 1)

    def test_repeated_merge_is_idempotent(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:03Z", "fork", "answer")
        store = self.seed(target_turns=[common], source_turns=[common, source])
        merger = Merger(store)
        merger.execute(merger.plan("fork", "main"), archive_source=False)

        second = merger.plan("fork", "main")
        self.assertEqual(second.source_turns_added, 0)
        self.assertEqual(second.common_turns, 2)
        self.assertIsNone(merger.execute(second, archive_source=False))

    def test_equal_text_at_different_times_is_not_a_common_turn(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        target = completed_turn("target", "2026-01-01T00:00:04Z", "same", "same answer")
        source = completed_turn("source", "2026-01-01T00:00:03Z", "same", "same answer")
        store = self.seed(target_turns=[common, target], source_turns=[common, source])

        plan = Merger(store).plan("fork", "main")
        self.assertEqual(plan.common_turns, 1)
        self.assertEqual(plan.source_turns_added, 1)
        self.assertEqual([turn.turn_id for turn in plan.ordered_turns], ["common", "source", "target"])

    def test_incomplete_target_is_rejected(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        active = incomplete_turn("active", "2026-01-01T00:00:02Z", "still running")
        store = self.seed(target_turns=[common, active], source_turns=[common])
        with self.assertRaisesRegex(MergeConflictError, "Target thread has an incomplete turn"):
            Merger(store).plan("fork", "main")

    def test_incomplete_non_control_source_is_rejected(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        active = incomplete_turn("active", "2026-01-01T00:00:02Z", "ordinary request")
        store = self.seed(target_turns=[common], source_turns=[common, active])
        with self.assertRaisesRegex(MergeConflictError, "incomplete non-control turn"):
            Merger(store).plan("fork", "main")

    def test_incomplete_marked_control_source_is_ignored(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        control = incomplete_turn(
            "control", "2026-01-01T00:00:03Z", "# CTXGIT_CONTROL:merge"
        )
        store = self.seed(target_turns=[common], source_turns=[common, source, control])
        plan = Merger(store).plan("fork", "main")
        self.assertEqual(plan.source_turns_added, 1)
        self.assertTrue(any("control turn" in warning for warning in plan.warnings))

    def test_incomplete_natural_merge_command_is_ignored(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        control = incomplete_turn("control", "2026-01-01T00:00:03Z", "合并")
        store = self.seed(target_turns=[common], source_turns=[common, source, control])

        plan = Merger(store).plan("fork", "main")
        self.assertEqual(plan.source_turns_added, 1)
        self.assertTrue(any("control turn" in warning for warning in plan.warnings))

    def test_unknown_rollout_version_is_rejected(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        store = self.seed(
            target_turns=[common], source_turns=[common], source_version="9.999.0"
        )
        with self.assertRaises(CompatibilityError):
            Merger(store).plan("fork", "main")

    def test_observed_0146_alpha_version_is_supported(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        store = self.seed(
            target_turns=[common],
            source_turns=[common, source],
            target_version="0.146.0-alpha.3.1",
            source_version="0.146.0-alpha.3.1",
        )
        plan = Merger(store).plan("fork", "main")
        self.assertEqual(plan.source_turns_added, 1)

    def test_auto_detection_refuses_to_guess_a_parent_from_shared_history(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        store = self.seed(
            target_turns=[common],
            source_turns=[common, source],
            add_parent_edge=False,
        )
        extended_cwd = "\\\\?\\C:\\work\\demo"
        self.connection.execute("UPDATE threads SET cwd = ?", (extended_cwd,))
        self.connection.commit()

        with self.assertRaisesRegex(MergeConflictError, "Candidates: none"):
            Merger(store).plan_from_cwd("C:\\work\\demo")

    def test_native_nested_fork_merges_into_its_immediate_parent(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        middle = completed_turn("middle", "2026-01-01T00:00:02Z", "middle", "done")
        nested = completed_turn("nested", "2026-01-01T00:00:03Z", "nested", "done")
        root_path = self.rollouts / "root.jsonl"
        middle_path = self.rollouts / "middle.jsonl"
        nested_path = self.rollouts / "nested.jsonl"
        write_rollout(root_path, [common])
        write_rollout(middle_path, [common, middle], forked_from_id="root")
        write_rollout(nested_path, [common, middle, nested], forked_from_id="middle")
        add_thread(
            self.connection, "root", root_path, created_at=1, updated_at=10, title="Root"
        )
        add_thread(
            self.connection,
            "middle",
            middle_path,
            created_at=2,
            updated_at=20,
            title="Middle",
        )
        add_thread(
            self.connection,
            "nested",
            nested_path,
            created_at=3,
            updated_at=30,
            title="Nested",
        )
        self.connection.commit()

        plan = Merger(ThreadStore(self.state_db)).plan("nested", None)
        self.assertEqual(plan.target.id, "middle")
        self.assertEqual(plan.source_turns_added, 1)

    def test_recorded_edge_allows_a_fork_before_the_first_completed_turn(self) -> None:
        main_turn = completed_turn("main-only", "2026-01-01T00:00:02Z", "main", "0")
        fork_turn = completed_turn("fork-only", "2026-01-01T00:00:03Z", "fork", "1")
        store = self.seed(target_turns=[main_turn], source_turns=[fork_turn])

        plan = Merger(store).plan("fork", "main")
        self.assertEqual(plan.common_turns, 0)
        self.assertEqual(plan.source_turns_added, 1)

    def test_non_prefix_shared_history_is_deduplicated_by_turn_id(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "0")
        shared = completed_turn("shared", "2026-01-01T00:00:03Z", "shared", "1")
        main_only = completed_turn("main-only", "2026-01-01T00:00:04Z", "main", "2")
        fork_only = completed_turn("fork-only", "2026-01-01T00:00:02Z", "fork", "2")
        store = self.seed(
            target_turns=[common, shared, main_only],
            source_turns=[common, fork_only, shared],
        )

        plan = Merger(store).plan("fork", "main")
        self.assertEqual(plan.common_prefix_turns, 1)
        self.assertEqual(plan.common_turns, 2)
        self.assertEqual(
            [turn.turn_id for turn in plan.ordered_turns],
            ["common", "fork-only", "shared", "main-only"],
        )

    def test_auto_detection_refuses_more_than_two_tasks(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        store = self.seed(
            target_turns=[common],
            source_turns=[common, source],
            add_parent_edge=False,
        )
        third_path = self.rollouts / "third.jsonl"
        write_rollout(third_path, [common, source])
        add_thread(
            self.connection,
            "third",
            third_path,
            created_at=11,
            updated_at=31,
            title="Third",
        )
        self.connection.commit()

        with self.assertRaisesRegex(MergeConflictError, "exactly one unmerged branch"):
            Merger(store).plan_from_cwd("C:\\work\\demo")

    def test_aborted_source_turn_is_preserved(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        aborted = aborted_turn(
            "aborted",
            "2026-01-01T00:00:02Z",
            "keep this question",
            "partial answer",
        )
        store = self.seed(target_turns=[common], source_turns=[common, aborted])
        merger = Merger(store)
        plan = merger.plan("fork", "main")
        self.assertEqual(plan.source_turns_added, 1)
        self.assertEqual(plan.ordered_turns[-1].status, "aborted")
        merger.execute(plan)
        parsed = parse_rollout(self.target_path)
        self.assertEqual(parsed.turns[-1].status, "aborted")
        self.assertEqual(parsed.turns[-1].turn_id, "aborted")

    def test_source_compaction_after_fork_is_rejected(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:03Z", "fork", "done")
        store = self.seed(target_turns=[common], source_turns=[common, source])
        records = self.source_path.read_text(encoding="utf-8").splitlines()
        import json

        compacted = json.dumps(
            {
                "timestamp": "2026-01-01T00:00:02Z",
                "type": "compacted",
                "payload": {"message": "branch summary", "replacement_history": []},
            },
            separators=(",", ":"),
        )
        records.insert(5, compacted)
        self.source_path.write_text("\n".join(records) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(MergeConflictError, "branch compaction"):
            Merger(store).plan("fork", "main")

    def test_sqlite_failure_restores_target_file(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        self.seed(target_turns=[common], source_turns=[common, source])
        original = self.target_path.read_bytes()
        merger = Merger(FailingStore(self.state_db))
        plan = merger.plan("fork", "main")

        with self.assertRaises(sqlite3.OperationalError):
            merger.execute(plan)
        self.assertEqual(self.target_path.read_bytes(), original)
        manifest = MergeJournal.list_manifests()[0]
        self.assertEqual(manifest["status"], "rolled_back")

    def test_execute_rejects_a_stale_plan(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        store = self.seed(target_turns=[common], source_turns=[common, source])
        merger = Merger(store)
        plan = merger.plan("fork", "main")
        append_records(
            self.target_path,
            completed_turn("later", "2026-01-01T00:00:05Z", "later", "changed"),
        )
        with self.assertRaisesRegex(MergeConflictError, "Target changed"):
            merger.execute(plan)

    def test_undo_requires_unchanged_post_merge_file(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "start", "base")
        source = completed_turn("source", "2026-01-01T00:00:02Z", "fork", "done")
        store = self.seed(target_turns=[common], source_turns=[common, source])
        original = self.target_path.read_bytes()
        merger = Merger(store)
        first_id = merger.execute(merger.plan("fork", "main"), archive_source=False)
        assert first_id is not None
        merger.undo(first_id)
        self.assertEqual(self.target_path.read_bytes(), original)

        second_id = merger.execute(merger.plan("fork", "main"), archive_source=False)
        assert second_id is not None
        append_records(
            self.target_path,
            completed_turn("later", "2026-01-01T00:00:05Z", "later", "changed"),
        )
        with self.assertRaisesRegex(JournalError, "changed after merge"):
            merger.undo(second_id)


if __name__ == "__main__":
    unittest.main()
