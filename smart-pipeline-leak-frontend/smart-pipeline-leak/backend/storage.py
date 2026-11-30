"""Append-only JSON Lines storage for raw node readings and analysis records."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

_lock = threading.Lock()


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, separators=(",", ":"), allow_nan=False)
    with _lock, path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(line + "\n")


def read_jsonl(path: Path, limit: int = 100) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows[-max(0, min(limit, 1000)):]


def iso_utc() -> str:
    return datetime.now(timezone.utc).isoformat()
