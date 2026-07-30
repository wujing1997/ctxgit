from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctxgit.ancestry import AncestryResolver
from ctxgit.errors import MergeConflictError
from ctxgit.store import ThreadStore

from support import (
    aborted_turn,
    add_edge,
    add_thread,
    completed_turn,
    create_state_db,
    incomplete_turn,
    injected_user_message,
    rollback,
    write_rollout,
)


class AncestryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.codex_home = self.root / "codex"
        self.codex_home.mkdir()
        self.rollouts = self.codex_home / "sessions"
        self.rollouts.mkdir()
        self.env = patch.dict(
            os.environ,
            {
                "CODEX_HOME": str(self.codex_home),
                "CTXGIT_DATA_HOME": str(self.root / "data"),
            },
        )
        self.env.start()
        self.connection = create_state_db(self.codex_home / "state_5.sqlite")

    def tearDown(self) -> None:
        self.connection.close()
        self.env.stop()
        self.temp.cleanup()

    def add(self, thread_id: str, created_at: int, turns: list[list[dict]], *, archived: int = 0) -> None:
        path = self.rollouts / f"{thread_id}.jsonl"
        write_rollout(path, turns)
        add_thread(
            self.connection,
            thread_id,
            path,
            created_at=created_at,
            updated_at=created_at + 100,
            title=f"Same title {thread_id}",
        )
        if archived:
            self.connection.execute(
                "UPDATE threads SET archived = 1, archived_at = ? WHERE id = ?",
                (created_at + 200, thread_id),
            )

    def seed_family(self) -> ThreadStore:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "base", "0")
        main_only = completed_turn("main-only", "2026-01-01T00:00:04Z", "main", "1")
        branch = completed_turn("branch", "2026-01-01T00:00:02Z", "branch", "1")
        nested = completed_turn("nested", "2026-01-01T00:00:03Z", "nested", "2")
        self.add("main", 1, [common, main_only], archived=1)
        self.add("zero", 2, [common])
        self.add("branch", 3, [common, branch])
        self.add("nested", 4, [common, branch, nested])
        unrelated = completed_turn("other", "2026-01-01T00:00:01Z", "base", "0")
        self.add("unrelated", 0, [unrelated])
        add_edge(self.connection, "main", "zero")
        add_edge(self.connection, "main", "branch")
        add_edge(self.connection, "branch", "nested")
        self.connection.commit()
        return ThreadStore(self.codex_home / "state_5.sqlite")

    def test_parent_lists_only_direct_children_with_a_delta(self) -> None:
        resolver = AncestryResolver(self.seed_family())
        plan = resolver.plan_direct("main")
        self.assertEqual(plan["role"], "parent")
        self.assertEqual(plan["action"], "select_child")
        self.assertTrue(plan["current"]["archived"])
        self.assertEqual([item["id"] for item in plan["candidates"]], ["branch"])
        self.assertEqual([item["delta_turns"] for item in plan["candidates"]], [1])

    def test_nested_child_targets_its_immediate_parent(self) -> None:
        resolver = AncestryResolver(self.seed_family())
        plan = resolver.plan_direct("nested")
        self.assertEqual(plan["role"], "child")
        self.assertEqual(plan["action"], "merge_current")
        self.assertEqual(plan["parent"]["id"], "branch")
        self.assertFalse(plan["parent"]["archived"])
        self.assertEqual(plan["source"]["delta_turns"], 1)

    def test_selected_child_must_be_direct(self) -> None:
        resolver = AncestryResolver(self.seed_family())
        plan = resolver.plan_direct("main", selected_source_id="branch")
        self.assertEqual(plan["action"], "merge_selected")
        self.assertEqual(plan["source"]["id"], "branch")
        with self.assertRaises(MergeConflictError):
            resolver.plan_direct("main", selected_source_id="unrelated")

    def test_shared_turn_id_with_different_content_is_a_conflict(self) -> None:
        left = completed_turn("same", "2026-01-01T00:00:01Z", "left", "0")
        right = completed_turn("same", "2026-01-01T00:00:01Z", "right", "0")
        self.add("left", 1, [left])
        self.add("right", 2, [right])
        self.connection.commit()
        with self.assertRaisesRegex(MergeConflictError, "reuse turn IDs"):
            AncestryResolver(ThreadStore(self.codex_home / "state_5.sqlite")).resolve_family(
                "left"
            )

    def test_recorded_edges_link_family_but_oldest_member_is_main(self) -> None:
        parent_turn = completed_turn("parent-only", "2026-01-01T00:00:02Z", "p", "1")
        child_turn = completed_turn("child-only", "2026-01-01T00:00:01Z", "c", "1")
        self.add("recorded-parent", 20, [parent_turn])
        self.add("older-child", 10, [child_turn])
        add_edge(self.connection, "recorded-parent", "older-child")
        self.connection.commit()

        family, main_id, evidence = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).resolve_family("recorded-parent")
        self.assertEqual(set(family), {"recorded-parent", "older-child"})
        self.assertEqual(main_id, "older-child")
        self.assertIn("recorded_edges=1", evidence)

    def test_shared_aborted_turn_alone_is_not_fork_evidence(self) -> None:
        shared = aborted_turn("aborted", "2026-01-01T00:00:01Z", "same", "partial")
        self.add("left", 1, [shared])
        self.add("right", 2, [shared])
        self.connection.commit()

        family, main_id, _ = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).resolve_family("left")
        self.assertEqual(set(family), {"left"})
        self.assertEqual(main_id, "left")

    def test_session_meta_fork_edge_links_family_without_shared_turns(self) -> None:
        parent_path = self.rollouts / "native-parent.jsonl"
        child_path = self.rollouts / "native-child.jsonl"
        write_rollout(
            parent_path,
            [completed_turn("parent-only", "2026-01-01T00:00:01Z", "p", "0")],
        )
        write_rollout(
            child_path,
            [completed_turn("child-only", "2026-01-01T00:00:02Z", "c", "1")],
            forked_from_id="native-parent",
        )
        add_thread(
            self.connection,
            "native-parent",
            parent_path,
            created_at=1,
            updated_at=10,
            title="Parent",
        )
        add_thread(
            self.connection,
            "native-child",
            child_path,
            created_at=2,
            updated_at=20,
            title="Child",
        )
        self.connection.commit()

        plan = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).plan_direct("native-child")
        self.assertEqual(plan["role"], "child")
        self.assertEqual(plan["parent"]["id"], "native-parent")
        self.assertEqual(plan["source"]["fork_parent_id"], "native-parent")
        self.assertEqual(plan["source"]["fork_parent_title"], "Parent")
        self.assertEqual(plan["evidence"], ["session_meta.forked_from_id"])

    def test_native_parent_overrides_a_stale_legacy_parent(self) -> None:
        native_path = self.rollouts / "native-root.jsonl"
        legacy_path = self.rollouts / "legacy-root.jsonl"
        child_path = self.rollouts / "native-child.jsonl"
        write_rollout(
            native_path,
            [completed_turn("native", "2026-01-01T00:00:01Z", "native", "root")],
        )
        write_rollout(
            legacy_path,
            [completed_turn("legacy", "2026-01-01T00:00:01Z", "legacy", "root")],
        )
        write_rollout(
            child_path,
            [completed_turn("child", "2026-01-01T00:00:02Z", "child", "branch")],
            forked_from_id="native-root",
        )
        add_thread(
            self.connection,
            "native-root",
            native_path,
            created_at=10,
            updated_at=10,
            title="Native root",
        )
        add_thread(
            self.connection,
            "legacy-root",
            legacy_path,
            created_at=1,
            updated_at=10,
            title="Stale legacy root",
        )
        add_thread(
            self.connection,
            "native-child",
            child_path,
            created_at=20,
            updated_at=20,
            title="Child",
        )
        add_edge(self.connection, "legacy-root", "native-child")
        self.connection.commit()

        plan = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).plan_direct("native-child")
        self.assertEqual(plan["parent"]["id"], "native-root")
        self.assertEqual(plan["source"]["fork_parent_id"], "native-root")
        self.assertEqual(plan["evidence"], ["session_meta.forked_from_id"])

    def test_direct_parent_merge_does_not_require_an_available_grandparent(self) -> None:
        parent_path = self.rollouts / "orphan-parent.jsonl"
        child_path = self.rollouts / "orphan-grandchild.jsonl"
        write_rollout(
            parent_path,
            [completed_turn("parent", "2026-01-01T00:00:01Z", "p", "0")],
            forked_from_id="missing-root",
        )
        write_rollout(
            child_path,
            [completed_turn("child", "2026-01-01T00:00:02Z", "c", "1")],
            forked_from_id="orphan-parent",
        )
        add_thread(
            self.connection,
            "orphan-parent",
            parent_path,
            created_at=1,
            updated_at=10,
            title="Parent",
        )
        add_thread(
            self.connection,
            "orphan-grandchild",
            child_path,
            created_at=2,
            updated_at=20,
            title="Child",
        )
        self.connection.commit()

        plan = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).plan_direct("orphan-grandchild")
        self.assertEqual(plan["role"], "child")
        self.assertEqual(plan["parent"]["id"], "orphan-parent")

    def test_native_chain_refuses_a_cycle(self) -> None:
        first_path = self.rollouts / "cycle-first.jsonl"
        second_path = self.rollouts / "cycle-second.jsonl"
        write_rollout(
            first_path,
            [completed_turn("first", "2026-01-01T00:00:01Z", "first", "0")],
            forked_from_id="cycle-second",
        )
        write_rollout(
            second_path,
            [completed_turn("second", "2026-01-01T00:00:02Z", "second", "1")],
            forked_from_id="cycle-first",
        )
        add_thread(
            self.connection,
            "cycle-first",
            first_path,
            created_at=1,
            updated_at=10,
            title="First",
        )
        add_thread(
            self.connection,
            "cycle-second",
            second_path,
            created_at=2,
            updated_at=20,
            title="Second",
        )
        self.connection.commit()

        with self.assertRaisesRegex(MergeConflictError, "contains a cycle"):
            AncestryResolver(
                ThreadStore(self.codex_home / "state_5.sqlite")
            ).plan_direct("cycle-second")

    def test_multiple_legacy_parents_are_rejected(self) -> None:
        first = completed_turn("first", "2026-01-01T00:00:01Z", "first", "0")
        second = completed_turn("second", "2026-01-01T00:00:01Z", "second", "0")
        child = completed_turn("child", "2026-01-01T00:00:02Z", "child", "1")
        self.add("legacy-first", 1, [first])
        self.add("legacy-second", 2, [second])
        self.add("legacy-child", 3, [child])
        add_edge(self.connection, "legacy-first", "legacy-child")
        add_edge(self.connection, "legacy-second", "legacy-child")
        self.connection.commit()

        with self.assertRaisesRegex(MergeConflictError, "Multiple legacy fork parents"):
            AncestryResolver(
                ThreadStore(self.codex_home / "state_5.sqlite")
            ).plan_direct("legacy-child")

    def test_current_native_fork_refuses_an_unavailable_parent(self) -> None:
        child_path = self.rollouts / "orphan-child.jsonl"
        write_rollout(
            child_path,
            [completed_turn("child-only", "2026-01-01T00:00:02Z", "c", "1")],
            forked_from_id="missing-parent",
        )
        add_thread(
            self.connection,
            "orphan-child",
            child_path,
            created_at=2,
            updated_at=20,
            title="Child",
        )
        self.connection.commit()

        with self.assertRaisesRegex(MergeConflictError, "Fork parent is unavailable"):
            AncestryResolver(
                ThreadStore(self.codex_home / "state_5.sqlite")
            ).plan_direct("orphan-child")

    def test_current_native_fork_refuses_a_cross_directory_parent(self) -> None:
        parent_path = self.rollouts / "other-parent.jsonl"
        child_path = self.rollouts / "local-child.jsonl"
        write_rollout(
            parent_path,
            [completed_turn("parent", "2026-01-01T00:00:01Z", "p", "0")],
        )
        write_rollout(
            child_path,
            [completed_turn("child", "2026-01-01T00:00:02Z", "c", "1")],
            forked_from_id="other-parent",
        )
        add_thread(
            self.connection,
            "other-parent",
            parent_path,
            created_at=1,
            updated_at=10,
            title="Parent",
            cwd="C:\\other",
        )
        add_thread(
            self.connection,
            "local-child",
            child_path,
            created_at=2,
            updated_at=20,
            title="Child",
        )
        self.connection.commit()

        with self.assertRaisesRegex(MergeConflictError, "different working directory"):
            AncestryResolver(
                ThreadStore(self.codex_home / "state_5.sqlite")
            ).plan_direct("local-child")

    def test_injected_environment_does_not_change_shared_turn_fingerprint(self) -> None:
        left = completed_turn("common", "2026-01-01T00:00:01Z", "question", "answer")
        right = completed_turn("common", "2026-01-01T00:00:02Z", "question", "answer")
        left.insert(
            1,
            injected_user_message(
                "<environment_context><cwd>C:\\one</cwd></environment_context>"
            ),
        )
        right.insert(
            1,
            injected_user_message(
                "<environment_context><cwd>C:\\two</cwd></environment_context>"
            ),
        )
        self.add("left-environment", 1, [left])
        self.add("right-environment", 2, [right])
        self.connection.commit()

        family, main_id, _ = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).resolve_family("right-environment")
        self.assertEqual(set(family), {"left-environment", "right-environment"})
        self.assertEqual(main_id, "left-environment")

    def test_different_turn_ids_are_not_semantically_deduplicated(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "base", "0")
        main_copy = completed_turn("main-copy", "2026-01-01T00:00:02Z", "same", "answer")
        branch_copy = completed_turn(
            "branch-copy", "2026-01-01T00:00:02Z", "same", "answer"
        )
        self.add("semantic-main", 1, [common, main_copy])
        self.add("semantic-branch", 2, [common, branch_copy])
        add_edge(self.connection, "semantic-main", "semantic-branch")
        self.connection.commit()

        plan = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).plan_direct("semantic-branch")
        self.assertEqual(plan["parent"]["id"], "semantic-main")
        self.assertEqual(plan["source"]["delta_turns"], 1)
        self.assertEqual(plan["source"]["delta_messages"], 2)

    def test_rollback_attempts_do_not_hide_later_completed_fork_history(self) -> None:
        parent_path = self.rollouts / "rollback-parent.jsonl"
        child_path = self.rollouts / "rollback-child.jsonl"
        abandoned = incomplete_turn("retry", "2026-01-01T00:00:02Z", "retry")
        common = completed_turn("apple", "2026-01-01T00:00:04Z", "a", "apple")
        parent_only = completed_turn("banana", "2026-01-01T00:00:05Z", "next", "banana")
        branch_only = completed_turn("bear", "2026-01-01T00:00:06Z", "b words", "bear bee")
        branch_only.insert(
            1,
            injected_user_message(
                "<environment_context><cwd>C:\\work\\demo</cwd></environment_context>",
                "2026-01-01T00:00:06Z",
            ),
        )
        write_rollout(
            parent_path,
            [
                [*abandoned, rollback("2026-01-01T00:00:03Z")],
                common,
                parent_only,
            ],
        )
        write_rollout(
            child_path,
            [
                [*abandoned, rollback("2026-01-01T00:00:03Z")],
                common,
                [
                    *aborted_turn("banana", "2026-01-01T00:00:05Z", "next"),
                    rollback("2026-01-01T00:00:05Z"),
                ],
                branch_only,
            ],
            forked_from_id="rollback-parent",
        )
        add_thread(
            self.connection,
            "rollback-parent",
            parent_path,
            created_at=1,
            updated_at=10,
            title="Parent",
        )
        add_thread(
            self.connection,
            "rollback-child",
            child_path,
            created_at=2,
            updated_at=20,
            title="Child",
        )
        self.connection.commit()

        resolver = AncestryResolver(ThreadStore(self.codex_home / "state_5.sqlite"))
        plan = resolver.plan_direct("rollback-child")
        source, target = resolver.histories_for_pair(
            "rollback-child", "rollback-parent"
        )
        self.assertEqual(plan["role"], "child")
        self.assertEqual(plan["parent"]["id"], "rollback-parent")
        self.assertEqual(plan["source"]["delta_turns"], 1)
        self.assertEqual(plan["source"]["delta_messages"], 2)
        self.assertEqual([turn.turn_id for turn in source.rollout.turns], ["apple", "bear"])
        self.assertEqual([turn.turn_id for turn in target.rollout.turns], ["apple", "banana"])
        self.assertIsNone(source.rollout.incomplete_turn_id)
        for history in (source, target):
            flattened = list(history.rollout.header)
            for turn in history.rollout.turns:
                flattened.extend(turn.preamble)
                flattened.extend(turn.records)
            flattened.extend(history.rollout.tail)
            self.assertEqual(flattened, history.rollout.records)

    def test_terminated_merge_control_turn_is_not_branch_context(self) -> None:
        common = completed_turn("common", "2026-01-01T00:00:01Z", "base", "0")
        first = completed_turn("first", "2026-01-01T00:00:02Z", "work", "1")
        second = completed_turn("second", "2026-01-01T00:00:03Z", "more", "2")
        control = aborted_turn("control", "2026-01-01T00:00:04Z", "合并", "starting")
        control.insert(
            -1,
            {
                "timestamp": "2026-01-01T00:00:04Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": "<turn_aborted> The user interrupted the previous turn.",
                        }
                    ],
                },
            },
        )
        self.add("main", 1, [common])
        self.add("branch", 2, [common, first, second, control])
        add_edge(self.connection, "main", "branch")
        self.connection.commit()

        plan = AncestryResolver(
            ThreadStore(self.codex_home / "state_5.sqlite")
        ).plan_direct("branch")
        self.assertEqual(plan["source"]["delta_turns"], 2)
        self.assertEqual(plan["source"]["delta_messages"], 4)


if __name__ == "__main__":
    unittest.main()
