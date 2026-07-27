from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from .errors import JournalError
from .paths import ensure_data_dirs


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


class MergeJournal:
    def __init__(self, merge_id: str, directory: Path, manifest: dict[str, Any]) -> None:
        self.merge_id = merge_id
        self.directory = directory
        self.manifest_path = directory / "manifest.json"
        self.manifest = manifest

    @classmethod
    def prepare(
        cls,
        *,
        target_path: Path,
        target_id: str,
        source_id: str,
        state_rows: list[dict[str, Any]],
        plan_summary: dict[str, Any],
    ) -> "MergeJournal":
        root = ensure_data_dirs()
        merge_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:8]
        directory = root / "backups" / merge_id
        directory.mkdir(parents=True, exist_ok=False)
        backup_path = directory / "target.jsonl"
        shutil.copy2(target_path, backup_path)
        atomic_json(directory / "thread_rows.json", state_rows)
        manifest = {
            "version": 1,
            "merge_id": merge_id,
            "status": "prepared",
            "created_at": int(time.time()),
            "source_thread_id": source_id,
            "target_thread_id": target_id,
            "target_path": str(target_path),
            "backup_path": str(backup_path),
            "pre_sha256": sha256_file(target_path),
            "post_sha256": None,
            "plan": plan_summary,
        }
        journal = cls(merge_id, directory, manifest)
        journal.save()
        return journal

    @classmethod
    def load(cls, merge_id: str) -> "MergeJournal":
        directory = ensure_data_dirs() / "backups" / merge_id
        manifest_path = directory / "manifest.json"
        if not manifest_path.exists():
            raise JournalError(f"Unknown merge journal: {merge_id}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        return cls(merge_id, directory, manifest)

    def save(self) -> None:
        atomic_json(self.manifest_path, self.manifest)

    def set_status(self, status: str, **values: Any) -> None:
        self.manifest["status"] = status
        self.manifest.update(values)
        self.save()

    def state_rows(self) -> list[dict[str, Any]]:
        value = json.loads((self.directory / "thread_rows.json").read_text(encoding="utf-8"))
        if not isinstance(value, list):
            raise JournalError(f"Invalid thread row backup for {self.merge_id}")
        return value

    @staticmethod
    def list_manifests() -> list[dict[str, Any]]:
        root = ensure_data_dirs() / "backups"
        manifests: list[dict[str, Any]] = []
        for path in sorted(root.glob("*/manifest.json"), reverse=True):
            try:
                manifests.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                manifests.append({"merge_id": path.parent.name, "status": "invalid"})
        return manifests

