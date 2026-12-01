"""Ship our services' audit events to the collector, without ever losing one.

submit() appends the event to a local spool file (JSON lines) and returns at once, so a slow or dead collector
never blocks a request. A background thread sends spooled events in order, removes each one only after the
collector accepted it, and backs off while the collector is down. Events the collector rejects as invalid are
dropped (they would never succeed), and the spool is capped so a long outage cannot fill the disk.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

EVENT_RE = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")
ID_RE = re.compile(r"[A-Za-z0-9_\-]{1,64}")
STATUS_BAD = re.compile(r"[^a-z_]")


# The console's poller and tool runner make a steady stream of routine read calls. The guard keeps them in its own
# local log, but they would bury the events that matter in the master audit; the console reports its meaningful
# actions (dry runs, sends, chat) itself. Everything else, from any client, is shipped.
ROUTINE_READS = frozenset({"pull_telemetry", "list_connected_devices", "get_device_contract", "list_device_interfaces",
                           "list_device_capabilities", "list_adapters", "get_rule_schema", "list_input_rules",
                           "simulate_invocation", "get_audit_trail"})


def should_ship(client: str, tool: str) -> bool:
    return not (client == "console" and tool in ROUTINE_READS)


def make_event(source: str, tool: str, client: str, status: str, detail: str = "", args: dict | None = None) -> dict:
    """Turn one audit record into a collector-ingest payload that the collector will accept."""
    event = f"{source}:{tool}"
    event = EVENT_RE.fullmatch(event) and event or f"{source}:event"
    status = STATUS_BAD.sub("_", str(status).lower())[:24] or "ok"
    corr = (args or {}).get("correlation_id")
    data = {"client": client}
    if args:
        text = json.dumps(args, default=str)
        data["args"] = args if len(text) < 3000 else {"truncated": text[:500]}
    payload = {"event": event, "status": status, "summary": (f"{client}: {detail}" if detail else client)[:300],
               "data": data}
    if isinstance(corr, str) and ID_RE.fullmatch(corr):
        payload["correlation_id"] = corr
    return payload


def http_post(url: str, token: str, payload: dict, timeout: float = 5.0) -> str:
    """'ok' | 'rejected' (never retry) | 'retry' (collector down or busy)."""
    req = urllib.request.Request(url.rstrip("/") + "/ingest", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return "ok" if resp.status == 201 else "retry"
    except urllib.error.HTTPError as exc:
        return "rejected" if exc.code in (400, 413, 422) else "retry"
    except (urllib.error.URLError, TimeoutError, OSError):
        return "retry"


class Shipper:
    def __init__(self, url: str, token: str, spool_path: str | Path, post=http_post, interval: float = 3.0,
                 max_spool: int = 5000, batch: int = 50, clock=time.monotonic, start_thread: bool = True):
        self.url, self.token, self.post = url, token, post
        self.spool = Path(spool_path)
        self.spool.parent.mkdir(parents=True, exist_ok=True)
        self.interval, self.max_spool, self.batch, self.clock = interval, max_spool, batch, clock
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stats = {"sent": 0, "rejected": 0, "dropped": 0, "failures": 0}
        self.backoff = 0.0
        self._stop = False
        self._thread = None
        if start_thread:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="audit-shipper")
            self._thread.start()

    # ---- producer side --------------------------------------------------
    def submit(self, payload: dict) -> None:
        with self.lock:
            lines = self._read()
            lines.append(json.dumps(payload, separators=(",", ":")))
            if len(lines) > self.max_spool:                      # keep the newest, count what we had to drop
                self.stats["dropped"] += len(lines) - self.max_spool
                lines = lines[-self.max_spool:]
            self._write(lines)
        self.wake.set()

    def pending(self) -> int:
        with self.lock:
            return len(self._read())

    # ---- delivery -------------------------------------------------------
    def flush_once(self) -> int:
        """Try to deliver up to `batch` events in order. Returns how many left the spool."""
        with self.lock:
            lines = self._read()[: self.batch]
        done = 0
        for line in lines:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                result = "rejected"
            else:
                result = self.post(self.url, self.token, payload)
            if result == "retry":
                self.stats["failures"] += 1
                break
            self.stats["sent" if result == "ok" else "rejected"] += 1
            done += 1
        if done:
            with self.lock:                                     # new events may have been appended meanwhile
                self._write(self._read()[done:])
        return done

    def _loop(self) -> None:
        while not self._stop:
            self.wake.wait(self.interval if not self.backoff else self.backoff)
            self.wake.clear()
            try:
                had = self.pending()
                moved = self.flush_once()
                self.backoff = 0.0 if moved or not had else min(60.0, (self.backoff or self.interval) * 2)
            except Exception:                                   # never let delivery crash the service
                self.backoff = min(60.0, (self.backoff or self.interval) * 2)

    def close(self) -> None:
        self._stop = True
        self.wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    # ---- spool file -------------------------------------------------------
    def _read(self) -> list[str]:
        try:
            return [l for l in self.spool.read_text(encoding="utf-8").splitlines() if l.strip()]
        except FileNotFoundError:
            return []

    def _write(self, lines: list[str]) -> None:
        tmp = self.spool.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        os.replace(tmp, self.spool)
