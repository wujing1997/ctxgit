from __future__ import annotations

import os
import re
from pathlib import Path

from .errors import CompatibilityError


def codex_home() -> Path:
    value = os.environ.get("CODEX_HOME")
    return Path(value).expanduser() if value else Path.home() / ".codex"


def data_home() -> Path:
    override = os.environ.get("CTXGIT_DATA_HOME")
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "ctxgit"
    xdg = os.environ.get("XDG_DATA_HOME")
    return Path(xdg).expanduser() / "ctxgit" if xdg else Path.home() / ".local" / "share" / "ctxgit"


def current_thread_id() -> str | None:
    return os.environ.get("CODEX_THREAD_ID")


def normalized_path(value: str | Path) -> str:
    text = str(value)
    if text.startswith("\\\\?\\"):
        text = text[4:]
    return os.path.normcase(os.path.abspath(os.path.normpath(text)))


def same_path(left: str | Path, right: str | Path) -> bool:
    return normalized_path(left) == normalized_path(right)


def find_state_db(home: Path | None = None) -> Path:
    root = home or codex_home()
    candidates: list[tuple[int, Path]] = []
    for path in root.glob("state_*.sqlite"):
        match = re.fullmatch(r"state_(\d+)\.sqlite", path.name)
        if match:
            candidates.append((int(match.group(1)), path))
    if not candidates:
        raise CompatibilityError(f"No state_*.sqlite database found under {root}")
    return max(candidates, key=lambda item: item[0])[1]


def ensure_data_dirs() -> Path:
    root = data_home()
    (root / "backups").mkdir(parents=True, exist_ok=True)
    (root / "state").mkdir(parents=True, exist_ok=True)
    return root
