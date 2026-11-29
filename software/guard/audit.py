"""Append-only, hash-chained JSONL audit log.

Each line: {"ts", "client", "tool", "args", "status", "detail", "prev", "hash"}
hash = sha256(prev + canonical_json(record without "hash")). Editing, deleting
or reordering any earlier line breaks every later hash, which verify() reports.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

GENESIS = "0" * 64


def _digest(prev: str, record: dict) -> str:
    body = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((prev + body).encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._prev = self._last_hash()

    def _last_hash(self) -> str:
        if not self.path.exists():
            return GENESIS
        last = GENESIS
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    last = json.loads(line)["hash"]
        return last

    def write(self, client: str, tool: str, args: dict, status: str, detail: str = "") -> dict:
        with self._lock:
            record = {
                "ts": round(time.time(), 3),
                "client": client,
                "tool": tool,
                "args": args,
                "status": status,
                "detail": detail[:500],
                "prev": self._prev,
            }
            record["hash"] = _digest(self._prev, record)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._prev = record["hash"]
            return record


def verify(path: str | Path) -> dict:
    """Check the whole chain. Returns {"ok", "entries", "error"?, "line"?}."""
    p = Path(path)
    if not p.exists():
        return {"ok": True, "entries": 0}
    prev, n = GENESIS, 0
    with p.open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                return {"ok": False, "entries": n - 1, "line": n, "error": "unparseable line"}
            claimed = rec.pop("hash", None)
            if rec.get("prev") != prev:
                return {"ok": False, "entries": n - 1, "line": n, "error": "chain broken (prev mismatch)"}
            if _digest(prev, rec) != claimed:
                return {"ok": False, "entries": n - 1, "line": n, "error": "entry altered (hash mismatch)"}
            prev = claimed
    return {"ok": True, "entries": n}
