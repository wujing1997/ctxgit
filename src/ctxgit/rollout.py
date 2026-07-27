from __future__ import annotations

import copy
import hashlib
import json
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
_COPY_RESPONSE_TYPES = _FINGERPRINT_TYPES
_COPY_EVENT_TYPES = {
    "task_started",
    "task_complete",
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


def _payload(record: JsonRecord) -> dict[str, Any]:
    value = record.get("payload")
    return value if isinstance(value, dict) else {}


def record_subtype(record: JsonRecord) -> str | None:
    value = _payload(record).get("type")
    return value if isinstance(value, str) else None


def task_turn_id(record: JsonRecord) -> str | None:
    value = _payload(record).get("turn_id")
    return value if isinstance(value, str) else None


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
            items.append(_canonicalize(payload))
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

    while cursor < len(records):
        record = records[cursor]
        if not (record.get("type") == "event_msg" and record_subtype(record) == "task_started"):
            pending.append(record)
            cursor += 1
            continue

        turn_id = task_turn_id(record)
        if not turn_id:
            raise RolloutError(f"task_started without turn_id in {path}")
        end_index: int | None = None
        completed = False
        next_start: int | None = None
        for index in range(cursor + 1, len(records)):
            candidate = records[index]
            subtype = record_subtype(candidate)
            if candidate.get("type") == "event_msg" and subtype == "task_started":
                next_start = index
                break
            if candidate.get("type") == "event_msg" and subtype in {"task_complete", "turn_aborted"}:
                candidate_turn = task_turn_id(candidate)
                if candidate_turn == turn_id:
                    end_index = index
                    completed = subtype == "task_complete"
                    break

        if end_index is None:
            incomplete_turn_id = turn_id
            pending.extend(records[cursor:])
            cursor = len(records)
            break

        block_records = records[cursor : end_index + 1]
        if completed:
            started_at = str(record.get("timestamp") or "")
            turn = TurnBlock(
                turn_id=turn_id,
                started_at=started_at,
                records=block_records,
                preamble=pending,
                fingerprint=turn_fingerprint(block_records),
            )
            turns.append(turn)
            pending = []
        else:
            pending.extend(block_records)
        cursor = end_index + 1
        if next_start is not None and next_start < cursor:
            raise RolloutError(f"Overlapping turn boundaries in {path}")

    session_meta = next((record for record in records if record.get("type") == "session_meta"), None)
    cli_version = ""
    if session_meta:
        value = _payload(session_meta).get("cli_version")
        cli_version = value if isinstance(value, str) else ""
    return ParsedRollout(
        path=path,
        records=records,
        header=header,
        turns=turns,
        tail=pending,
        incomplete_turn_id=incomplete_turn_id,
        ignored_partial_line=ignored_partial,
        cli_version=cli_version,
    )


def sanitize_source_turn(turn: TurnBlock) -> TurnBlock:
    kept: list[JsonRecord] = []
    for record in turn.records:
        top_type = record.get("type")
        subtype = record_subtype(record)
        if top_type == "response_item" and subtype in _COPY_RESPONSE_TYPES:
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
        fingerprint=turn.fingerprint,
    )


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
