from __future__ import annotations

import os
import sqlite3
import sys
from typing import Any

from . import __version__
from .compatibility import SUPPORTED_CLI_PREFIXES, inspect_rollout
from .journal import MergeJournal
from .paths import codex_home, data_home, find_state_db
from .rollout import parse_rollout
from .store import ThreadStore


def run_doctor() -> dict[str, Any]:
    runtime_source = os.environ.get("CTXGIT_RUNTIME_SOURCE")
    expected_version = os.environ.get("CTXGIT_EXPECTED_VERSION")
    hash_verified = os.environ.get("CTXGIT_HASH_VERIFIED") == "1"
    report: dict[str, Any] = {
        "ok": True,
        "ctxgit_version": __version__,
        "codex_home": str(codex_home()),
        "data_home": str(data_home()),
        "supported_cli_prefixes": list(SUPPORTED_CLI_PREFIXES),
        "runtime": {
            "source": runtime_source or "direct",
            "plugin_root": os.environ.get("CTXGIT_PLUGIN_ROOT"),
            "executable_path": os.environ.get("CTXGIT_RUNTIME_PATH") or sys.executable,
            "launcher_version": os.environ.get("CTXGIT_LAUNCHER_VERSION"),
            "expected_version": expected_version,
            "actual_version": __version__,
            "expected_sha256": os.environ.get("CTXGIT_EXPECTED_SHA256"),
            "hash_verified": hash_verified if runtime_source == "managed-cache" else None,
        },
        "checks": [],
    }

    def add(name: str, ok: bool, detail: str) -> None:
        report["checks"].append({"name": name, "ok": ok, "detail": detail})
        if not ok:
            report["ok"] = False

    add(
        "runtime_version",
        expected_version is None or expected_version == __version__,
        (
            __version__
            if expected_version is None or expected_version == __version__
            else f"expected {expected_version}, running {__version__}"
        ),
    )
    if runtime_source == "managed-cache":
        add(
            "runtime_integrity",
            hash_verified,
            "SHA-256 verified by plugin launcher" if hash_verified else "not verified",
        )

    try:
        state_db = find_state_db()
        add("state_db", True, str(state_db))
        store = ThreadStore(state_db)
        warnings = store.check_schema()
        add("state_schema", True, "; ".join(warnings) if warnings else "compatible")
        threads = store.list_threads(include_archived=True)
        add("threads", True, f"{len(threads)} indexed by Codex")
        checked = 0
        invalid: list[str] = []
        unsupported: list[str] = []
        for thread in threads[:25]:
            try:
                parsed = parse_rollout(thread.rollout_path, tolerate_trailing_partial=True)
                inspect_rollout(parsed, allow_unknown_version=True)
            except Exception as exc:
                invalid.append(f"{thread.id}: {exc}")
                checked += 1
                continue
            if not parsed.cli_version.startswith(SUPPORTED_CLI_PREFIXES):
                unsupported.append(f"{thread.id}: {parsed.cli_version}")
            checked += 1
        detail = f"checked {checked}"
        if unsupported:
            detail += (
                f"; {len(unsupported)} use unsupported versions and remain read-only "
                "for merge/undo"
            )
        add(
            "rollout_sample",
            not invalid,
            detail if not invalid else "; ".join(invalid[:3]),
        )
        report["unsupported_rollout_samples"] = unsupported[:10]
    except Exception as exc:
        add("codex_storage", False, str(exc))

    target = data_home()
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".write-test"
        probe.write_text("ctxgit", encoding="ascii")
        probe.unlink()
        add("journal_directory", True, str(target))
    except OSError as exc:
        add("journal_directory", False, str(exc))

    try:
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE VIRTUAL TABLE test_fts USING fts5(content)")
        connection.close()
        add("sqlite_fts5", True, "available")
    except sqlite3.Error as exc:
        add("sqlite_fts5", False, str(exc))

    report["recent_merges"] = MergeJournal.list_manifests()[:5]
    report["environment"] = {
        "CODEX_THREAD_ID": os.environ.get("CODEX_THREAD_ID"),
        "CODEX_HOME_overridden": "CODEX_HOME" in os.environ,
        "CTXGIT_DATA_HOME_overridden": "CTXGIT_DATA_HOME" in os.environ,
    }
    return report
