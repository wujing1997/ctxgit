from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .errors import RolloutError
from .models import JsonRecord, ParsedRollout, TurnBlock

_FINGERPRINT_TYPES = {
    "message",
    "custom_tool_call",
    "custom_tool_call_output",
    "function_call",
    "function_call_output",
}
_FINGERPRINT_EVENT_TYPES = {
    "mcp_tool_call_end",
    "item_completed",
}
_COPY_RESPONSE_TYPES = _FINGERPRINT_TYPES
_COPY_EVENT_TYPES = {
    "task_started",
    "task_complete",
    "turn_aborted",
    "user_message",
    "agent_message",
    "mcp_tool_call_end",
    "item_completed",
}
_TRANSIENT_KEYS = {
    "id",
    "call_id",
    "client_id",
    "encrypted_content",
    "internal_chat_message_metadata_passthrough",
}
_INJECTED_USER_PREFIXES = (
    "<recommended_plugins>",
    "<environment_context>",
    "<in-app-browser-context",
    "<turn_aborted>",
)


def _payload(record: JsonRecord) -> dict[str, Any]:
    value = record.get("payload")
    return value if isinstance(value, dict) else {}


def record_subtype(record: JsonRecord) -> str | None:
    value = _payload(record).get("type")
    return value if isinstance(value, str) else None


def task_turn_id(record: JsonRecord) -> str | None:
    value = _payload(record).get("turn_id")
    return value if isinstance(value, str) else None


def message_text(payload: dict[str, Any]) -> str:
    content = payload.get("content")
    chunks: list[str] = []
    if isinstance(content, str):
        chunks.append(content)
    elif isinstance(content, list):
        chunks.extend(
            str(item["text"])
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    elif isinstance(payload.get("message"), str):
        chunks.append(str(payload["message"]))
    return "\n".join(chunks)


def is_injected_user_message(payload: dict[str, Any]) -> bool:
    if payload.get("role") != "user":
        return False
    return message_text(payload).lstrip().startswith(_INJECTED_USER_PREFIXES)


def _canonicalize(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _canonicalize(item)
            for key, item in sorted(value.items())
            if key not in _TRANSIENT_KEYS
        }
    if isinstance(value, list):
        return [_canonicalize(item) for item in value]
    return value


def turn_fingerprint(records: list[JsonRecord]) -> str:
    items: list[Any] = []
    for record in records:
        if record.get("type") != "response_item":
            continue
        payload = _payload(record)
        if payload.get("type") in _FINGERPRINT_TYPES:
            if payload.get("type") == "message" and is_injected_user_message(payload):
                continue
            items.append(_canonicalize(payload))
    for record in records:
        if (
            record.get("type") == "event_msg"
            and record_subtype(record) in _FINGERPRINT_EVENT_TYPES
        ):
            items.append(_canonicalize(_payload(record)))
    if not items:
        for record in records:
            if record.get("type") == "event_msg" and record_subtype(record) in {
                "user_message",
                "agent_message",
            }:
                items.append(_canonicalize(_payload(record)))
    encoded = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def read_jsonl(path: Path, *, tolerate_trailing_partial: bool = False) -> tuple[list[JsonRecord], bool]:
    raw = path.read_bytes()
    lines = raw.splitlines()
    records: list[JsonRecord] = []
    ignored_partial = False
    for index, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            is_last = index == len(lines)
            if tolerate_trailing_partial and is_last and raw and not raw.endswith((b"\n", b"\r")):
                ignored_partial = True
                break
            raise RolloutError(f"Invalid JSONL at {path}:{index}: {exc}") from exc
        if not isinstance(value, dict):
            raise RolloutError(f"Expected an object at {path}:{index}")
        records.append(value)
    if not records:
        raise RolloutError(f"Rollout is empty: {path}")
    return records, ignored_partial


def parse_rollout(path: Path, *, tolerate_trailing_partial: bool = False) -> ParsedRollout:
    records, ignored_partial = read_jsonl(path, tolerate_trailing_partial=tolerate_trailing_partial)
    first_start = next(
        (
            index
            for index, record in enumerate(records)
            if record.get("type") == "event_msg" and record_subtype(record) == "task_started"
        ),
        len(records),
    )
    header = records[:first_start]
    turns: list[TurnBlock] = []
    pending: list[JsonRecord] = []
    cursor = first_start
    incomplete_turn_id: str | None = None
    active_turn_id: str | None = None
    active_started_at = ""
    active_preamble: list[JsonRecord] = []
    active_records: list[JsonRecord] = []

    while cursor < len(records):
        record = records[cursor]
        subtype = record_subtype(record)
        is_event = record.get("type") == "event_msg"

        if is_event and subtype == "thread_rolled_back":
            payload = _payload(record)
            num_turns = payload.get("num_turns")
            if not isinstance(num_turns, int) or isinstance(num_turns, bool) or num_turns < 1:
                raise RolloutError(f"thread_rolled_back without positive num_turns in {path}")

            discarded: list[JsonRecord] = []
            remaining = num_turns
            if active_turn_id is not None:
                discarded.extend(active_preamble)
                discarded.extend(active_records)
                active_turn_id = None
                active_started_at = ""
                active_preamble = []
                active_records = []
                remaining -= 1
            if remaining > len(turns):
                raise RolloutError(
                    f"thread_rolled_back removes {num_turns} turns beyond available history in {path}"
                )
            if remaining:
                rolled_back = turns[-remaining:]
                del turns[-remaining:]
                prefix: list[JsonRecord] = []
                for turn in rolled_back:
                    prefix.extend(turn.preamble)
                    prefix.extend(turn.records)
                discarded = [*prefix, *discarded]
            pending = [*discarded, *pending, record]
            cursor += 1
            continue

        if is_event and subtype == "task_started":
            if active_turn_id is not None:
                incomplete_turn_id = active_turn_id
                pending = [*active_preamble, *active_records, *records[cursor:]]
                cursor = len(records)
                break
            turn_id = task_turn_id(record)
            if not turn_id:
                raise RolloutError(f"task_started without turn_id in {path}")
            active_turn_id = turn_id
            active_started_at = str(record.get("timestamp") or "")
            active_preamble = pending
            active_records = [record]
            pending = []
            cursor += 1
            continue

        if active_turn_id is None:
            pending.append(record)
            cursor += 1
            continue

        active_records.append(record)
        if is_event and subtype in {"task_complete", "turn_aborted"}:
            candidate_turn = task_turn_id(record)
            if candidate_turn == active_turn_id:
                turns.append(
                    TurnBlock(
                        turn_id=active_turn_id,
                        started_at=active_started_at,
                        records=active_records,
                        preamble=active_preamble,
                        status="completed" if subtype == "task_complete" else "aborted",
                        fingerprint=turn_fingerprint(active_records),
                    )
                )
                active_turn_id = None
                active_started_at = ""
                active_preamble = []
                active_records = []
        cursor += 1

    if active_turn_id is not None:
        incomplete_turn_id = active_turn_id
        pending = [*active_preamble, *active_records]

    session_meta = next((record for record in records if record.get("type") == "session_meta"), None)
    cli_version = ""
    forked_from_id: str | None = None
    if session_meta:
        session_payload = _payload(session_meta)
        value = session_payload.get("cli_version")
        cli_version = value if isinstance(value, str) else ""
        parent = session_payload.get("forked_from_id")
        if isinstance(parent, str) and parent:
            forked_from_id = parent
    return ParsedRollout(
        path=path,
        records=records,
        header=header,
        turns=turns,
        tail=pending,
        incomplete_turn_id=incomplete_turn_id,
        ignored_partial_line=ignored_partial,
        cli_version=cli_version,
        forked_from_id=forked_from_id,
    )


def sanitize_source_turn(turn: TurnBlock) -> TurnBlock:
    kept: list[JsonRecord] = []
    for record in turn.records:
        top_type = record.get("type")
        subtype = record_subtype(record)
        if (
            top_type == "response_item"
            and subtype in _COPY_RESPONSE_TYPES
            and not (subtype == "message" and is_injected_user_message(_payload(record)))
        ):
            kept.append(copy.deepcopy(record))
        elif top_type == "event_msg" and subtype in _COPY_EVENT_TYPES:
            kept.append(copy.deepcopy(record))
        elif top_type == "turn_context":
            kept.append(copy.deepcopy(record))
    return TurnBlock(
        turn_id=turn.turn_id,
        started_at=turn.started_at,
        records=kept,
        preamble=[],
        origin="source",
        status=turn.status,
        fingerprint=turn.fingerprint,
    )


def visible_record(record: JsonRecord) -> bool:
    """Return whether dropping a record could remove user-visible branch history."""
    top_type = record.get("type")
    subtype = record_subtype(record)
    if top_type == "response_item":
        return subtype in _COPY_RESPONSE_TYPES
    if top_type == "event_msg":
        return subtype in {
            "user_message",
            "agent_message",
            "mcp_tool_call_end",
            "item_completed",
        }
    return False


def source_turn_copy_issue(turn: TurnBlock) -> str | None:
    """Describe records that cannot be safely composed into an offline target."""
    last_rollback = max(
        (
            index
            for index, record in enumerate(turn.preamble)
            if record.get("type") == "event_msg"
            and record_subtype(record) == "thread_rolled_back"
        ),
        default=-1,
    )
    for index, record in enumerate(turn.preamble):
        if record.get("type") == "compacted" or (
            record.get("type") == "event_msg"
            and record_subtype(record) == "context_compacted"
        ):
            return f"source turn {turn.turn_id} follows a branch compaction"
        if visible_record(record) and index > last_rollback:
            return f"source turn {turn.turn_id} has visible history outside its boundary"

    known_top_types = {"response_item", "event_msg", "turn_context", "world_state"}
    safe_response_types = _COPY_RESPONSE_TYPES | {"reasoning"}
    safe_event_types = _COPY_EVENT_TYPES | {
        "agent_reasoning",
        "token_count",
        "patch_apply_end",
    }
    for record in turn.records:
        top_type = record.get("type")
        subtype = record_subtype(record)
        if top_type == "compacted" or (
            top_type == "event_msg" and subtype == "context_compacted"
        ):
            return f"source turn {turn.turn_id} contains a branch compaction"
        if top_type not in known_top_types:
            return f"source turn {turn.turn_id} contains unsupported record type {top_type!r}"
        if top_type == "response_item" and subtype not in safe_response_types:
            return f"source turn {turn.turn_id} contains unsupported response item {subtype!r}"
        if top_type == "event_msg" and subtype not in safe_event_types:
            return f"source turn {turn.turn_id} contains unsupported event {subtype!r}"
    return None


def source_header_copy_issue(records: list[JsonRecord]) -> str | None:
    """Reject source-only history that would be silently lost before the first turn."""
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
        payload = _payload(record)
        if top_type == "compacted" or (
            top_type == "event_msg" and subtype == "context_compacted"
        ):
            return "source header contains a branch compaction"
        if top_type in {"session_meta", "world_state", "turn_context"}:
            continue
        if top_type == "response_item" and subtype == "reasoning":
            continue
        if (
            top_type == "response_item"
            and subtype == "message"
            and payload.get("role") in {"system", "developer"}
        ):
            continue
        if top_type == "event_msg" and subtype in safe_events:
            continue
        if visible_record(record):
            return "source header contains visible history outside a terminated turn"
        return f"source header contains unsupported record {top_type!r}/{subtype!r}"
    return None


def record_ids(records: list[JsonRecord]) -> set[str]:
    values: set[str] = set()
    for record in records:
        payload = _payload(record)
        for key in ("id", "turn_id"):
            value = payload.get(key)
            if isinstance(value, str):
                values.add(value)
        meta = payload.get("internal_chat_message_metadata_passthrough")
        if isinstance(meta, dict) and isinstance(meta.get("turn_id"), str):
            values.add(meta["turn_id"])
    return values


def write_jsonl(path: Path, records: list[JsonRecord]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")
        handle.flush()
        import os

        os.fsync(handle.fileno())


def extract_turn_text(turn: TurnBlock, *, include_tools: bool = True) -> str:
    chunks: list[str] = []
    for record in turn.records:
        if record.get("type") != "response_item":
            continue
        payload = _payload(record)
        subtype = payload.get("type")
        if subtype == "message":
            role = payload.get("role", "message")
            content = payload.get("content")
            text_parts: list[str] = []
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict):
                        text = item.get("text")
                        if isinstance(text, str):
                            text_parts.append(text)
            elif isinstance(content, str):
                text_parts.append(content)
            if text_parts:
                chunks.append(f"[{role}] {' '.join(text_parts)}")
        elif include_tools and subtype in {
            "custom_tool_call",
            "custom_tool_call_output",
            "function_call",
            "function_call_output",
        }:
            chunks.append(f"[{subtype}] {json.dumps(_canonicalize(payload), ensure_ascii=False)}")
    return "\n".join(chunks)


def records_contain_text(records: list[JsonRecord], marker: str) -> bool:
    """Return whether visible message content contains a control marker."""
    for record in records:
        payload = _payload(record)
        if record.get("type") == "response_item" and payload.get("type") == "message":
            content = payload.get("content")
            if isinstance(content, str) and marker in content:
                return True
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and marker in str(item.get("text", "")):
                        return True
        if record.get("type") == "event_msg" and record_subtype(record) == "user_message":
            if marker in str(payload.get("message", "")):
                return True
    return False


def records_are_merge_control(records: list[JsonRecord]) -> bool:
    """Return whether the last user message is a direct ctxgit merge command."""
    if records_contain_text(records, "CTXGIT_CONTROL:merge"):
        return True
    texts: list[str] = []
    for record in records:
        payload = _payload(record)
        if (
            record.get("type") == "response_item"
            and payload.get("type") == "message"
            and payload.get("role") == "user"
            and not is_injected_user_message(payload)
        ):
            content = payload.get("content")
            chunks: list[str] = []
            if isinstance(content, str):
                chunks.append(content)
            elif isinstance(content, list):
                chunks.extend(
                    str(item.get("text"))
                    for item in content
                    if isinstance(item, dict) and isinstance(item.get("text"), str)
                )
            text = "\n".join(chunks).strip()
            if text and not text.startswith("<turn_aborted>"):
                texts.append(text)
        elif record.get("type") == "event_msg" and record_subtype(record) == "user_message":
            text = str(payload.get("message") or "").strip()
            if text and not text.startswith("<turn_aborted>"):
                texts.append(text)
    if not texts:
        return False
    request = texts[-1]
    if request.startswith("$merge-current-fork"):
        return True
    if request.lower() in {"merge", "merge this fork", "merge into main"}:
        return True
    return bool(
        re.fullmatch(
            r"(?:合并|合并到主任务|把当前分支合回去)(?:\s+[0-9a-fA-F-]{8,})?",
            request,
        )
    )


def is_merge_control_turn(turn: TurnBlock) -> bool:
    return records_are_merge_control(turn.records)
