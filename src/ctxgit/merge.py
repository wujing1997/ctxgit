from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from .ancestry import AncestryResolver, delta_turns, thread_history
from .compatibility import inspect_rollout
from .errors import JournalError, MergeConflictError, RolloutError
from .journal import MergeJournal, sha256_file
from .models import MergePlan, ThreadInfo, TurnBlock
from .paths import same_path
from .rollout import (
    parse_rollout,
    record_ids,
    record_subtype,
    records_are_merge_control,
    sanitize_source_turn,
    source_header_copy_issue,
    source_turn_copy_issue,
    task_turn_id,
    visible_record,
    write_jsonl,
)
from .store import ThreadStore


def _common_prefix(target: list[TurnBlock], source: list[TurnBlock]) -> int:
    count = 0
    for target_turn, source_turn in zip(target, source):
        if (
            target_turn.turn_id != source_turn.turn_id
            or target_turn.fingerprint != source_turn.fingerprint
            or target_turn.status != source_turn.status
        ):
            break
        count += 1
    return count


def _source_tail_issue(records: list[dict]) -> str | None:
    safe_events = {
        "token_count",
        "thread_settings_applied",
        "thread_rolled_back",
        "agent_reasoning",
        "patch_apply_end",
    }
    for record in records:
        top_type = record.get("type")
        subtype = record_subtype(record)
        if top_type == "compacted" or (
            top_type == "event_msg" and subtype == "context_compacted"
        ):
            return "source tail contains a branch compaction"
        if visible_record(record):
            return "source tail contains visible history outside a terminated turn"
        if top_type in {"world_state", "turn_context"}:
            continue
        if top_type == "response_item" and subtype == "reasoning":
            continue
        if top_type == "event_msg" and subtype in safe_events:
            continue
        return f"source tail contains unsupported record {top_type!r}/{subtype!r}"
    return None


def _control_tail_prefix(records: list[dict], incomplete_turn_id: str) -> list[dict]:
    for index, record in enumerate(records):
        if (
            record.get("type") == "event_msg"
            and record_subtype(record) == "task_started"
            and task_turn_id(record) == incomplete_turn_id
        ):
            return records[:index]
    return records


def _thread_git_mismatch(source: ThreadInfo, target: ThreadInfo) -> list[str]:
    mismatches: list[str] = []
    if not same_path(source.cwd, target.cwd):
        mismatches.append(f"cwd differs: {source.cwd!r} != {target.cwd!r}")
    if source.git_branch and target.git_branch and source.git_branch != target.git_branch:
        mismatches.append(f"git branch differs: {source.git_branch!r} != {target.git_branch!r}")
    if source.git_sha and target.git_sha and source.git_sha != target.git_sha:
        mismatches.append("git SHA differs")
    return mismatches


def _restore_file_atomically(backup_path: Path, target_path: Path) -> None:
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.restore-", dir=target_path.parent
    )
    os.close(descriptor)
    temp_path = Path(temp_name)
    try:
        shutil.copy2(backup_path, temp_path)
        os.replace(temp_path, target_path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def build_merge_plan(
    source: ThreadInfo,
    target: ThreadInfo,
    *,
    allow_unknown_version: bool = False,
    allow_cross_worktree: bool = False,
    allow_recorded_edge_without_common_turn: bool = False,
) -> MergePlan:
    if source.id == target.id:
        raise MergeConflictError("Source and target are the same thread")
    target_sha256 = sha256_file(target.rollout_path)
    source_sha256 = sha256_file(source.rollout_path)
    target_rollout = parse_rollout(target.rollout_path)
    source_rollout = parse_rollout(source.rollout_path, tolerate_trailing_partial=True)
    if sha256_file(target.rollout_path) != target_sha256:
        raise MergeConflictError("Target changed while its rollout was being read; try again")
    if sha256_file(source.rollout_path) != source_sha256:
        raise MergeConflictError("Source changed while its rollout was being read; try again")
    warnings = inspect_rollout(target_rollout, allow_unknown_version=allow_unknown_version)
    warnings.extend(inspect_rollout(source_rollout, allow_unknown_version=allow_unknown_version))
    if source_rollout.ignored_partial_line:
        raise MergeConflictError("Source rollout ends with an incomplete JSON record")
    header_issue = source_header_copy_issue(source_rollout.header)
    if header_issue:
        raise MergeConflictError(
            f"Offline merge would discard meaningful source history: {header_issue}"
        )
    if target_rollout.incomplete_turn_id:
        raise MergeConflictError(
            f"Target thread has an incomplete turn: {target_rollout.incomplete_turn_id}"
        )
    if source_rollout.incomplete_turn_id:
        if not records_are_merge_control(source_rollout.tail):
            raise MergeConflictError(
                "Source thread has an incomplete non-control turn: "
                f"{source_rollout.incomplete_turn_id}"
            )
        prefix_issue = _source_tail_issue(
            _control_tail_prefix(
                source_rollout.tail,
                source_rollout.incomplete_turn_id,
            )
        )
        if prefix_issue:
            raise MergeConflictError(prefix_issue)
    else:
        tail_issue = _source_tail_issue(source_rollout.tail)
        if tail_issue:
            raise MergeConflictError(tail_issue)
    mismatches = _thread_git_mismatch(source, target)
    if mismatches and not allow_cross_worktree:
        raise MergeConflictError(
            "Thread workspace state differs; pass --allow-cross-worktree for context-only merge: "
            + "; ".join(mismatches)
        )
    warnings.extend(mismatches)

    common_prefix = _common_prefix(target_rollout.turns, source_rollout.turns)
    source_history = thread_history(source, source_rollout)
    target_history = thread_history(target, target_rollout)
    raw_source_exclusive, duplicates = delta_turns(source_history, target_history)
    shared_turn_ids = {
        turn_id
        for turn_id in set(source_history.turns_by_id) & set(target_history.turns_by_id)
        if source_history.turns_by_id[turn_id].status == "completed"
        and target_history.turns_by_id[turn_id].status == "completed"
    }
    if not shared_turn_ids and not allow_recorded_edge_without_common_turn:
        raise MergeConflictError("No common completed-turn ancestor was found")

    target_exclusive = target_rollout.turns[common_prefix:]
    source_exclusive: list[TurnBlock] = []
    for turn in raw_source_exclusive:
        issue = source_turn_copy_issue(turn)
        if issue:
            raise MergeConflictError(
                f"Offline merge would discard meaningful source history: {issue}"
            )
        source_exclusive.append(sanitize_source_turn(turn))

    for turn in target_exclusive:
        turn.origin = "target"
    ordered_exclusive = sorted(
        [*target_exclusive, *source_exclusive],
        key=lambda turn: (turn.started_at, 0 if turn.origin == "target" else 1, turn.turn_id),
    )
    ordered_turns = [*target_rollout.turns[:common_prefix], *ordered_exclusive]

    target_ids = record_ids(target_rollout.records)
    copied_ids = record_ids([record for turn in source_exclusive for record in turn.records])
    collisions = sorted(target_ids & copied_ids)
    if collisions:
        raise MergeConflictError(
            f"Source-exclusive events reuse target IDs; refusing to rewrite: {collisions[:5]}"
        )

    merged_records = list(target_rollout.header)
    for turn in ordered_turns:
        merged_records.extend(turn.preamble)
        merged_records.extend(turn.records)
    merged_records.extend(target_rollout.tail)

    if source_rollout.incomplete_turn_id:
        warnings.append(
            f"Ignored incomplete source control turn {source_rollout.incomplete_turn_id}"
        )
    return MergePlan(
        source=source,
        target=target,
        common_turns=len(shared_turn_ids),
        source_turns_total=len(source_rollout.turns),
        target_turns_total=len(target_rollout.turns),
        source_turns_added=len(source_exclusive),
        duplicate_source_turns=duplicates,
        merged_records=merged_records,
        ordered_turns=ordered_turns,
        source_sha256=source_sha256,
        target_sha256=target_sha256,
        warnings=warnings,
        common_prefix_turns=common_prefix,
    )


class Merger:
    def __init__(self, store: ThreadStore | None = None) -> None:
        self.store = store or ThreadStore()

    def resolve_target(self, source: ThreadInfo, explicit_target: str | None) -> ThreadInfo:
        resolver = AncestryResolver(self.store)
        _, parent, _ = resolver.resolve_direct_parent(source.id)
        if parent is None:
            route = resolver.plan_direct(source.id)
            candidates = route["candidates"]
            details = ", ".join(
                f"{item['id']} ({item['title']})" for item in candidates[:8]
            ) or "none"
            raise MergeConflictError(
                "The supplied source has no recorded fork parent. Run merge from a child "
                "task or explicitly choose one of its direct children. Candidates: " + details
            )
        if explicit_target and explicit_target != parent.thread.id:
            raise MergeConflictError(
                "Merge target must be the source task's direct parent "
                f"{parent.thread.id}, got {explicit_target}"
            )
        return parent.thread

    def plan_from_cwd(
        self,
        cwd: str | Path,
        target_id: str | None = None,
        *,
        allow_unknown_version: bool = False,
        allow_cross_worktree: bool = False,
    ) -> MergePlan:
        self.store.check_schema()
        threads = self.store.threads_for_cwd(cwd)
        if target_id:
            target = self.store.get_thread(target_id)
            sources = [thread for thread in threads if thread.id != target.id]
            if len(sources) != 1:
                details = ", ".join(
                    f"{thread.id} ({thread.title})" for thread in sources[:8]
                ) or "none"
                raise MergeConflictError(
                    "Could not uniquely infer SOURCE from the current directory. "
                    f"Candidates: {details}"
                )
            source = sources[0]
            target = self.resolve_target(source, target.id)
        else:
            pairs: dict[tuple[str, str], tuple[ThreadInfo, ThreadInfo]] = {}
            resolver = AncestryResolver(self.store)
            for candidate in threads:
                try:
                    route = resolver.plan_direct(candidate.id)
                except MergeConflictError:
                    continue
                if route["role"] != "child" or route["action"] != "merge_current":
                    continue
                parent_id = str(route["parent"]["id"])
                pairs[(candidate.id, parent_id)] = (
                    candidate,
                    self.store.get_thread(parent_id),
                )
            if len(pairs) != 1:
                details = ", ".join(
                    f"{source_id} -> {target_id}" for source_id, target_id in list(pairs)[:8]
                ) or "none"
                raise MergeConflictError(
                    "Automatic detection requires exactly one unmerged branch in the current "
                    f"task family. Candidates: {details}"
                )
            source, target = next(iter(pairs.values()))
        return build_merge_plan(
            source,
            target,
            allow_unknown_version=allow_unknown_version,
            allow_cross_worktree=allow_cross_worktree,
            allow_recorded_edge_without_common_turn=True,
        )

    def plan(
        self,
        source_id: str,
        target_id: str | None,
        *,
        allow_unknown_version: bool = False,
        allow_cross_worktree: bool = False,
    ) -> MergePlan:
        self.store.check_schema()
        source = self.store.get_thread(source_id)
        target = self.resolve_target(source, target_id)
        return build_merge_plan(
            source,
            target,
            allow_unknown_version=allow_unknown_version,
            allow_cross_worktree=allow_cross_worktree,
            allow_recorded_edge_without_common_turn=True,
        )

    def execute(self, plan: MergePlan, *, archive_source: bool = True) -> str | None:
        if plan.source_turns_added == 0:
            return None
        if sha256_file(plan.target.rollout_path) != plan.target_sha256:
            raise MergeConflictError("Target changed after the merge plan was created; plan again")
        if sha256_file(plan.source.rollout_path) != plan.source_sha256:
            raise MergeConflictError("Source changed after the merge plan was created; plan again")
        state_rows = self.store.backup_rows([plan.target.id, plan.source.id])
        if {str(row.get("id")) for row in state_rows} != {plan.target.id, plan.source.id}:
            raise MergeConflictError("Source or target disappeared after the merge plan was created")
        journal = MergeJournal.prepare(
            target_path=plan.target.rollout_path,
            target_id=plan.target.id,
            source_id=plan.source.id,
            state_rows=state_rows,
            plan_summary=plan.summary(),
        )
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{plan.target.rollout_path.name}.ctxgit-",
            dir=plan.target.rollout_path.parent,
        )
        os.close(descriptor)
        temp_path = Path(temp_name)
        rollout_replaced = False
        sqlite_committed = False
        try:
            write_jsonl(temp_path, plan.merged_records)
            validated = parse_rollout(temp_path)
            if validated.incomplete_turn_id:
                raise RolloutError(
                    f"Generated merge contains incomplete turn {validated.incomplete_turn_id}"
                )
            journal.set_status("validated", generated_sha256=sha256_file(temp_path))
            if sha256_file(plan.target.rollout_path) != plan.target_sha256:
                raise MergeConflictError("Target changed while preparing the merge; plan again")
            if sha256_file(plan.source.rollout_path) != plan.source_sha256:
                raise MergeConflictError("Source changed while preparing the merge; plan again")
            try:
                os.replace(temp_path, plan.target.rollout_path)
            except PermissionError as replace_exc:
                raise MergeConflictError(
                    "Windows has locked the target rollout. Fully exit Codex Desktop "
                    "and retry the same merge command from an external terminal."
                ) from replace_exc
            rollout_replaced = True
            journal.set_status("rollout_replaced")
            self.store.commit_merge(
                plan.target.id,
                plan.source.id,
                archive_source=archive_source,
            )
            sqlite_committed = True
            post_hash = sha256_file(plan.target.rollout_path)
            journal.set_status(
                "complete",
                post_sha256=post_hash,
                archive_source=archive_source,
            )
            return journal.merge_id
        except Exception as exc:
            if temp_path.exists():
                temp_path.unlink()
            rollback_errors: list[str] = []
            if sqlite_committed:
                try:
                    self.store.restore_rows(state_rows)
                except Exception as rollback_exc:
                    rollback_errors.append(f"SQLite rollback failed: {rollback_exc}")
            if rollout_replaced:
                try:
                    _restore_file_atomically(
                        Path(journal.manifest["backup_path"]), plan.target.rollout_path
                    )
                except Exception as rollback_exc:
                    rollback_errors.append(f"rollout rollback failed: {rollback_exc}")
            status = "rollback_needs_repair" if rollback_errors else (
                "rolled_back" if rollout_replaced or sqlite_committed else "failed"
            )
            try:
                journal.set_status(
                    status,
                    error=str(exc),
                    rollback_errors=rollback_errors,
                )
            except Exception as journal_exc:
                rollback_errors.append(f"journal update failed: {journal_exc}")
            if rollback_errors:
                raise JournalError(
                    f"Merge failed and recovery needs repair: {'; '.join(rollback_errors)}"
                ) from exc
            raise

    def undo(self, merge_id: str) -> None:
        journal = MergeJournal.load(merge_id)
        if journal.manifest.get("status") != "complete":
            raise JournalError(
                f"Merge {merge_id} is not complete: {journal.manifest.get('status')}"
            )
        target_path = Path(journal.manifest["target_path"])
        expected = journal.manifest.get("post_sha256")
        if not target_path.exists() or sha256_file(target_path) != expected:
            raise JournalError(
                "Target changed after merge; automatic undo would discard later work"
            )
        backup_path = Path(journal.manifest["backup_path"])
        if sha256_file(backup_path) != journal.manifest.get("pre_sha256"):
            raise JournalError("Backup hash does not match the journal")
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{target_path.name}.undo-", dir=target_path.parent
        )
        os.close(descriptor)
        temp_path = Path(temp_name)
        post_descriptor, post_name = tempfile.mkstemp(
            prefix=f".{target_path.name}.post-merge-", dir=target_path.parent
        )
        os.close(post_descriptor)
        post_path = Path(post_name)
        try:
            shutil.copy2(target_path, post_path)
            shutil.copy2(backup_path, temp_path)
            parse_rollout(temp_path)
            os.replace(temp_path, target_path)
            try:
                self.store.restore_rows(journal.state_rows())
            except Exception:
                os.replace(post_path, target_path)
                raise
            journal.set_status("undone")
        finally:
            if temp_path.exists():
                temp_path.unlink()
            if post_path.exists():
                post_path.unlink()
