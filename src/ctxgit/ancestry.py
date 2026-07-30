from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import MergeConflictError
from .models import ParsedRollout, ThreadInfo, TurnBlock
from .paths import same_path
from .rollout import (
    is_injected_user_message,
    is_merge_control_turn,
    parse_rollout,
    record_subtype,
)
from .store import ThreadStore


@dataclass(slots=True)
class ThreadHistory:
    thread: ThreadInfo
    rollout: ParsedRollout
    turns_by_id: dict[str, TurnBlock]


def _turns_by_id(turns: list[TurnBlock], thread_id: str) -> dict[str, TurnBlock]:
    result: dict[str, TurnBlock] = {}
    for turn in turns:
        if turn.turn_id in result:
            raise MergeConflictError(
                f"Thread {thread_id} contains duplicate turn id {turn.turn_id}"
            )
        result[turn.turn_id] = turn
    return result


def thread_history(thread: ThreadInfo, rollout: ParsedRollout) -> ThreadHistory:
    return ThreadHistory(thread, rollout, _turns_by_id(rollout.turns, thread.id))


def visible_message_count(turns: list[TurnBlock]) -> int:
    count = 0
    for turn in turns:
        response_messages = 0
        for record in turn.records:
            payload = record.get("payload")
            if not isinstance(payload, dict):
                continue
            if (
                record.get("type") == "response_item"
                and record_subtype(record) == "message"
                and payload.get("role") in {"user", "assistant"}
                and not is_injected_user_message(payload)
            ):
                response_messages += 1
        if response_messages:
            count += response_messages
            continue
        count += sum(
            1
            for record in turn.records
            if record.get("type") == "event_msg"
            and record_subtype(record) in {"user_message", "agent_message"}
        )
    return count


def delta_turns(
    source: ThreadHistory,
    target: ThreadHistory,
    *,
    imported_turn_ids: dict[str, tuple[str, str]] | None = None,
) -> tuple[list[TurnBlock], int]:
    imported = imported_turn_ids or {}
    exclusive: list[TurnBlock] = []
    duplicates = 0
    for turn in source.rollout.turns:
        target_turn = target.turns_by_id.get(turn.turn_id)
        if target_turn is not None:
            if (
                target_turn.fingerprint != turn.fingerprint
                or target_turn.status != turn.status
            ):
                raise MergeConflictError(
                    f"Shared turn id {turn.turn_id} has different content or status"
                )
            duplicates += 1
            continue
        if is_merge_control_turn(turn):
            duplicates += 1
            continue
        if imported.get(turn.turn_id) == (turn.fingerprint, turn.status):
            duplicates += 1
            continue
        exclusive.append(turn)
    return exclusive, duplicates


class AncestryResolver:
    def __init__(self, store: ThreadStore | None = None) -> None:
        self.store = store or ThreadStore()

    def _histories_for(self, current: ThreadInfo) -> dict[str, ThreadHistory]:
        histories: dict[str, ThreadHistory] = {}
        for thread in self.store.threads_for_cwd(current.cwd, include_archived=True):
            if not same_path(thread.cwd, current.cwd):
                continue
            rollout = parse_rollout(thread.rollout_path, tolerate_trailing_partial=True)
            histories[thread.id] = thread_history(thread, rollout)
        return histories

    def _validate_native_chain(
        self,
        start_id: str,
        histories: dict[str, ThreadHistory],
        cwd: str,
    ) -> None:
        seen: set[str] = set()
        child_id = start_id
        while True:
            if child_id in seen:
                raise MergeConflictError(
                    f"Native fork parent chain contains a cycle at {child_id}"
                )
            seen.add(child_id)
            parent_id = histories[child_id].rollout.forked_from_id
            if parent_id is None:
                return
            if parent_id == child_id:
                raise MergeConflictError(
                    f"Thread {child_id} claims itself as its fork parent"
                )
            if parent_id not in histories:
                try:
                    parent = self.store.get_thread(parent_id)
                except MergeConflictError as exc:
                    raise MergeConflictError(
                        f"Fork parent is unavailable: {parent_id}"
                    ) from exc
                if not same_path(parent.cwd, cwd):
                    raise MergeConflictError(
                        "Fork parent uses a different working directory: "
                        f"{parent_id} ({parent.cwd})"
                    )
                raise MergeConflictError(
                    f"Fork parent is unavailable in the current workspace scan: {parent_id}"
                )
            child_id = parent_id

    def resolve_family(self, current_id: str) -> tuple[dict[str, ThreadHistory], str, list[str]]:
        current = self.store.get_thread(current_id)
        histories = self._histories_for(current)
        if current_id not in histories:
            raise MergeConflictError(f"Current thread is not available in its workspace: {current_id}")

        adjacency = {thread_id: set() for thread_id in histories}
        native_parents = {
            child_id: history.rollout.forked_from_id
            for child_id, history in histories.items()
            if history.rollout.forked_from_id is not None
        }
        self._validate_native_chain(current_id, histories, current.cwd)

        recorded_by_child: dict[str, set[str]] = {}
        for parent_id, child_id in self.store.spawn_edges():
            recorded_by_child.setdefault(child_id, set()).add(parent_id)

        recorded_edges: list[tuple[str, str]] = []
        ignored_recorded_edges = 0
        legacy_parent_conflicts: dict[str, set[str]] = {}
        ignored_native_conflicts: set[tuple[str, str]] = set()
        for child_id, parent_ids in recorded_by_child.items():
            native_parent = native_parents.get(child_id)
            if native_parent is not None:
                ignored_recorded_edges += len(parent_ids)
                ignored_native_conflicts.update(
                    (child_id, parent_id)
                    for parent_id in parent_ids
                    if parent_id != native_parent
                )
                continue
            if len(parent_ids) > 1:
                legacy_parent_conflicts[child_id] = parent_ids
            for parent_id in parent_ids:
                if parent_id not in histories or child_id not in histories:
                    continue
                adjacency[parent_id].add(child_id)
                adjacency[child_id].add(parent_id)
                recorded_edges.append((parent_id, child_id))

        session_edges: list[tuple[str, str]] = []
        for child_id, history in histories.items():
            parent_id = history.rollout.forked_from_id
            if parent_id is None:
                continue
            if parent_id not in histories:
                continue
            adjacency[parent_id].add(child_id)
            adjacency[child_id].add(parent_id)
            session_edges.append((parent_id, child_id))

        ids = list(histories)
        inferred_edges = 0
        for index, left_id in enumerate(ids):
            left = histories[left_id]
            for right_id in ids[index + 1 :]:
                right = histories[right_id]
                if (
                    (left_id, right_id) in ignored_native_conflicts
                    or (right_id, left_id) in ignored_native_conflicts
                ):
                    continue
                shared = set(left.turns_by_id) & set(right.turns_by_id)
                if not shared:
                    continue
                conflicts = [
                    turn_id
                    for turn_id in shared
                    if (
                        left.turns_by_id[turn_id].fingerprint
                        != right.turns_by_id[turn_id].fingerprint
                        or left.turns_by_id[turn_id].status
                        != right.turns_by_id[turn_id].status
                    )
                ]
                if conflicts:
                    raise MergeConflictError(
                        "Threads reuse turn IDs with different content: "
                        f"{left_id}, {right_id}, {conflicts[:5]}"
                    )
                shared_completed = [
                    turn_id
                    for turn_id in shared
                    if left.turns_by_id[turn_id].status == "completed"
                    and right.turns_by_id[turn_id].status == "completed"
                ]
                if not shared_completed:
                    continue
                adjacency[left_id].add(right_id)
                adjacency[right_id].add(left_id)
                inferred_edges += 1

        component: set[str] = set()
        pending = [current_id]
        while pending:
            thread_id = pending.pop()
            if thread_id in component:
                continue
            component.add(thread_id)
            pending.extend(adjacency[thread_id] - component)

        for thread_id in component:
            self._validate_native_chain(thread_id, histories, current.cwd)
        for child_id, parent_ids in legacy_parent_conflicts.items():
            if child_id in component:
                raise MergeConflictError(
                    "Multiple legacy fork parents found for "
                    f"{child_id}: {sorted(parent_ids)}"
                )

        family = {thread_id: histories[thread_id] for thread_id in component}
        component_recorded = [
            edge for edge in recorded_edges if edge[0] in component and edge[1] in component
        ]
        component_session = [
            edge for edge in session_edges if edge[0] in component and edge[1] in component
        ]
        main_id = min(
            component,
            key=lambda thread_id: (
                histories[thread_id].thread.created_at,
                thread_id,
            ),
        )
        evidence = ["oldest member of strong fork family"]
        evidence.append(f"recorded_edges={len(component_recorded)}")
        evidence.append(f"ignored_recorded_edges={ignored_recorded_edges}")
        evidence.append(f"session_fork_edges={len(component_session)}")
        evidence.append(f"shared_turn_links={inferred_edges}")
        return family, main_id, evidence

    def _direct_parent_id(
        self,
        child_id: str,
        histories: dict[str, ThreadHistory],
    ) -> tuple[str | None, str]:
        child = histories[child_id]
        native_parent = child.rollout.forked_from_id
        recorded_parents = {
            parent_id
            for parent_id, recorded_child_id in self.store.spawn_edges()
            if recorded_child_id == child_id
        }
        if native_parent is not None:
            if native_parent == child_id:
                raise MergeConflictError(
                    f"Thread {child_id} claims itself as its fork parent"
                )
            if native_parent not in histories:
                try:
                    parent = self.store.get_thread(native_parent)
                except MergeConflictError as exc:
                    raise MergeConflictError(
                        f"Fork parent is unavailable: {native_parent}"
                    ) from exc
                if not same_path(parent.cwd, child.thread.cwd):
                    raise MergeConflictError(
                        "Fork parent uses a different working directory: "
                        f"{native_parent} ({parent.cwd})"
                    )
                raise MergeConflictError(
                    f"Fork parent is unavailable in the current workspace scan: {native_parent}"
                )
            return native_parent, "session_meta.forked_from_id"
        if len(recorded_parents) > 1:
            raise MergeConflictError(
                "Multiple legacy fork parents found for "
                f"{child_id}: {sorted(recorded_parents)}"
            )
        if not recorded_parents:
            return None, "no recorded parent"
        parent_id = next(iter(recorded_parents))
        if parent_id not in histories:
            try:
                parent = self.store.get_thread(parent_id)
            except MergeConflictError as exc:
                raise MergeConflictError(
                    f"Fork parent is unavailable: {parent_id}"
                ) from exc
            if not same_path(parent.cwd, child.thread.cwd):
                raise MergeConflictError(
                    "Fork parent uses a different working directory: "
                    f"{parent_id} ({parent.cwd})"
                )
            raise MergeConflictError(
                f"Fork parent is unavailable in the current workspace scan: {parent_id}"
            )
        return parent_id, "thread_spawn_edges"

    def _validate_direct_chain_cycles(
        self,
        start_id: str,
        histories: dict[str, ThreadHistory],
    ) -> None:
        seen: set[str] = set()
        current_id = start_id
        while current_id in histories:
            if current_id in seen:
                raise MergeConflictError(
                    f"Fork parent chain contains a cycle at {current_id}"
                )
            seen.add(current_id)
            history = histories[current_id]
            parent_id = history.rollout.forked_from_id
            if parent_id is None:
                recorded = {
                    candidate_parent
                    for candidate_parent, candidate_child in self.store.spawn_edges()
                    if candidate_child == current_id
                }
                if len(recorded) != 1:
                    return
                parent_id = next(iter(recorded))
            if parent_id is None or parent_id not in histories:
                return
            current_id = parent_id

    def resolve_direct_parent(
        self,
        child_id: str,
    ) -> tuple[ThreadHistory, ThreadHistory | None, str]:
        child = self.store.get_thread(child_id)
        histories = self._histories_for(child)
        if child_id not in histories:
            raise MergeConflictError(
                f"Current thread is not available in its workspace: {child_id}"
            )
        self._validate_direct_chain_cycles(child_id, histories)
        parent_id, evidence = self._direct_parent_id(child_id, histories)
        return histories[child_id], histories.get(parent_id), evidence

    def plan_direct(
        self,
        current_id: str,
        *,
        selected_source_id: str | None = None,
    ) -> dict[str, Any]:
        current_thread = self.store.get_thread(current_id)
        histories = self._histories_for(current_thread)
        if current_id not in histories:
            raise MergeConflictError(
                f"Current thread is not available in its workspace: {current_id}"
            )
        self._validate_direct_chain_cycles(current_id, histories)
        current = histories[current_id]
        direct_parent_id, current_evidence = self._direct_parent_id(
            current_id, histories
        )

        def summary(history: ThreadHistory, turns: list[TurnBlock]) -> dict[str, Any]:
            parent_id = history.rollout.forked_from_id
            return {
                "id": history.thread.id,
                "title": history.thread.title,
                "cwd": history.thread.cwd,
                "created_at": history.thread.created_at,
                "updated_at": history.thread.updated_at,
                "archived": history.thread.archived,
                "fork_parent_id": parent_id,
                "fork_parent_title": (
                    histories[parent_id].thread.title if parent_id in histories else None
                ),
                "delta_turns": len(turns),
                "delta_messages": visible_message_count(turns),
            }

        if direct_parent_id is not None:
            if selected_source_id and selected_source_id != current_id:
                raise MergeConflictError(
                    "A child task can only merge itself; omit --source or use the current ID"
                )
            parent = histories[direct_parent_id]
            turns, duplicates = delta_turns(
                current,
                parent,
            )
            return {
                "current": summary(current, turns),
                "role": "child",
                "action": "merge_current" if turns else "no_changes",
                "parent": summary(parent, []),
                "source": summary(current, turns),
                "candidates": [],
                "duplicate_turns": duplicates,
                "evidence": [current_evidence],
            }

        candidates: list[dict[str, Any]] = []
        candidate_turns: dict[str, list[TurnBlock]] = {}
        candidate_evidence: dict[str, str] = {}
        for thread_id, history in histories.items():
            if thread_id == current_id:
                continue
            try:
                parent_id, evidence = self._direct_parent_id(thread_id, histories)
            except MergeConflictError:
                continue
            if parent_id != current_id:
                continue
            turns, _ = delta_turns(
                history,
                current,
            )
            if not turns:
                continue
            candidate_turns[thread_id] = turns
            candidate_evidence[thread_id] = evidence
            candidates.append(summary(history, turns))
        candidates.sort(
            key=lambda item: (
                bool(item["archived"]),
                -int(item["updated_at"]),
                str(item["id"]),
            )
        )

        if selected_source_id is None:
            return {
                "current": summary(current, []),
                "role": "parent",
                "action": "select_child" if candidates else "no_changes",
                "parent": None,
                "source": None,
                "candidates": candidates,
                "duplicate_turns": 0,
                "evidence": [current_evidence],
            }
        if selected_source_id not in candidate_turns:
            raise MergeConflictError(
                "Selected source is not an unmerged direct child of the current task: "
                f"{selected_source_id}"
            )
        turns = candidate_turns[selected_source_id]
        source = histories[selected_source_id]
        return {
            "current": summary(current, []),
            "role": "parent",
            "action": "merge_selected",
            "parent": summary(current, []),
            "source": summary(source, turns),
            "candidates": candidates,
            "duplicate_turns": len(source.rollout.turns) - len(turns),
            "evidence": [candidate_evidence[selected_source_id]],
        }

    def histories_for_pair(self, source_id: str, target_id: str) -> tuple[ThreadHistory, ThreadHistory]:
        source = self.store.get_thread(source_id)
        target = self.store.get_thread(target_id)
        if not same_path(source.cwd, target.cwd):
            raise MergeConflictError("Source and target use different working directories")
        source_rollout = parse_rollout(source.rollout_path, tolerate_trailing_partial=True)
        target_rollout = parse_rollout(target.rollout_path, tolerate_trailing_partial=True)
        return (
            thread_history(source, source_rollout),
            thread_history(target, target_rollout),
        )
