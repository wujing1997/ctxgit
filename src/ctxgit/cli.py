from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Sequence

from . import __version__
from .ancestry import AncestryResolver
from .doctor import run_doctor
from .errors import CtxgitError
from .index import ContextIndex, hits_as_dicts
from .journal import MergeJournal
from .merge import Merger
from .paths import current_thread_id


def _print(value: Any, *, json_output: bool = False) -> None:
    if json_output or not isinstance(value, str):
        print(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        print(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ctxgit", description="Merge a Codex child task into its recorded direct parent."
    )
    parser.add_argument("--version", action="version", version=f"ctxgit {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser("doctor", help="check Codex storage compatibility")
    doctor.add_argument("--json", action="store_true")

    plan = subparsers.add_parser(
        "plan", help="show the direct parent or direct child merge candidates"
    )
    plan.add_argument("current", nargs="?", help="current Codex task id")
    plan.add_argument("--source", help="selected direct child task id")
    plan.add_argument("--json", action="store_true")

    merge = subparsers.add_parser(
        "merge", aliases=["合并"], help="merge a child task into its direct parent"
    )
    merge.add_argument(
        "source",
        nargs="?",
        help="source task id (otherwise detect from CODEX_THREAD_ID or current directory)",
    )
    merge.add_argument("--into", dest="target", help="asserted direct parent task id")
    merge.add_argument("--dry-run", action="store_true", help="plan without writing")
    merge.add_argument("--keep-source", action="store_true", help="do not archive source task")
    merge.add_argument("--allow-cross-worktree", action="store_true")
    merge.add_argument("--allow-unknown-version", action="store_true")
    merge.add_argument("--json", action="store_true")

    undo = subparsers.add_parser("undo", help="restore a safely reversible merge")
    undo.add_argument("merge_id")
    undo.add_argument("--json", action="store_true")

    log = subparsers.add_parser("log", help="show merge journals")
    log.add_argument("--json", action="store_true")

    index = subparsers.add_parser("index", help="refresh the local context index")
    index.add_argument("--force", action="store_true")
    index.add_argument("--json", action="store_true")

    search = subparsers.add_parser("search", help="search indexed task history")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--no-refresh", action="store_true")
    search.add_argument("--json", action="store_true")

    outline = subparsers.add_parser("outline", help="show compact task turn previews")
    outline.add_argument("thread_id")
    outline.add_argument("--json", action="store_true")

    turns = subparsers.add_parser("turns", help="read a bounded range of task turns")
    turns.add_argument("thread_id")
    turns.add_argument("--start", type=int, default=1)
    turns.add_argument("--count", type=int, default=5)
    turns.add_argument("--include-tools", action="store_true")
    turns.add_argument("--json", action="store_true")

    return parser


def _run(args: argparse.Namespace) -> int:
    if args.command == "doctor":
        report = run_doctor()
        _print(report, json_output=args.json)
        return 0 if report["ok"] else 1
    if args.command == "plan":
        current = args.current or current_thread_id()
        if not current:
            raise ValueError("CURRENT is required when CODEX_THREAD_ID is unavailable")
        _print(
            AncestryResolver().plan_direct(
                current,
                selected_source_id=args.source,
            ),
            json_output=args.json,
        )
        return 0
    if args.command in {"merge", "合并"}:
        source_id = args.source or current_thread_id()
        merger = Merger()
        auto_detected = source_id is None
        if source_id:
            plan = merger.plan(
                source_id,
                args.target,
                allow_unknown_version=args.allow_unknown_version,
                allow_cross_worktree=args.allow_cross_worktree,
            )
        else:
            plan = merger.plan_from_cwd(
                os.getcwd(),
                args.target,
                allow_unknown_version=args.allow_unknown_version,
                allow_cross_worktree=args.allow_cross_worktree,
            )
        result = plan.summary()
        result["dry_run"] = args.dry_run
        result["auto_detected"] = auto_detected
        if not args.dry_run:
            merge_id = merger.execute(plan, archive_source=not args.keep_source)
            result["merge_id"] = merge_id
            result["changed"] = merge_id is not None
        _print(result, json_output=args.json)
        return 0
    if args.command == "undo":
        Merger().undo(args.merge_id)
        _print({"merge_id": args.merge_id, "status": "undone"}, json_output=args.json)
        return 0
    if args.command == "log":
        _print(MergeJournal.list_manifests(), json_output=args.json)
        return 0
    if args.command == "index":
        _print(ContextIndex().refresh(force=args.force), json_output=args.json)
        return 0
    if args.command == "search":
        index = ContextIndex()
        if not args.no_refresh:
            index.refresh()
        _print(hits_as_dicts(index.search(args.query, limit=args.limit)), json_output=args.json)
        return 0
    if args.command == "outline":
        _print(ContextIndex().outline(args.thread_id), json_output=args.json)
        return 0
    if args.command == "turns":
        _print(
            ContextIndex().read_turns(
                args.thread_id,
                start=args.start,
                count=args.count,
                include_tools=args.include_tools,
            ),
            json_output=args.json,
        )
        return 0
    raise AssertionError(f"Unhandled command: {args.command}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (CtxgitError, OSError, RuntimeError, ValueError) as exc:
        print(f"ctxgit: {exc}", file=sys.stderr)
        return 2
