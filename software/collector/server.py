"""Master audit collector.

One append-only, hash-chained log that merges:
  * events pushed by our own services (guard, backends, watchdogs) via POST /ingest
  * the station's own activity feed, polled from GET <station>/api/activity

It is a consolidated copy for us. The station's log stays authoritative; we
record the station's integrity status whenever it changes.

Env / files:
  COLLECTOR_AUDIT_PATH    default /data/master.jsonl
  COLLECTOR_INGEST_FILE   JSON {"sender": "token", ...}   one token per sender
  COLLECTOR_VIEWER_FILE   JSON {"viewer": "token", ...}   read-only tokens
  STATION_WEB             default https://mdp-station-1.tail1f333f.ts.net
  COLLECTOR_POLL_SECONDS  default 5 (0 disables polling)
  COLLECTOR_HOST / COLLECTOR_PORT   default 0.0.0.0 / 9200
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "guard"))  # shared hash-chain implementation
from audit import AuditLog, verify  # noqa: E402

POLLER = "mdp-poller"  # reserved sender name, used only by the internal poller
MAX_BODY = 16 * 1024
EVENT_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
STATUS_RE = re.compile(r"^[a-z_]{1,24}$")


class Rejected(ValueError):
    """Raised for malformed ingest payloads."""


def _load_tokens(path: Path, what: str) -> dict[str, str]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read {what} file {path}: {exc}") from None
    if not data or any(len(str(v)) < 24 for v in data.values()):
        raise RuntimeError(f"every {what} token must be at least 24 characters")
    if POLLER in data:
        raise RuntimeError(f"'{POLLER}' is a reserved sender name")
    return {str(k): str(v) for k, v in data.items()}


def _match(tokens: dict[str, str], header: str | None) -> str | None:
    """Constant-time Bearer match; returns the token's owner or None."""
    if not header or not header.startswith("Bearer "):
        return None
    presented = header[7:].strip().encode()
    found = None
    for name, token in tokens.items():  # no early exit
        if hmac.compare_digest(presented, token.encode()):
            found = name
    return found


class Collector:
    def __init__(self, audit_path: str | Path, seen_limit: int = 5000):
        self.log = AuditLog(audit_path)
        self.audit_path = Path(audit_path)
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._seen_limit = seen_limit
        self._integrity: str | None = None
        self.station_up: bool | None = None

    # ---- events pushed by our services ----------------------------------
    def ingest(self, sender: str, payload: object) -> dict:
        if not isinstance(payload, dict):
            raise Rejected("body must be a JSON object")
        event = payload.get("event")
        if not isinstance(event, str) or not EVENT_RE.fullmatch(event):
            raise Rejected("invalid event name")
        status = payload.get("status", "ok")
        if not isinstance(status, str) or not STATUS_RE.fullmatch(status):
            raise Rejected("invalid status")
        summary = payload.get("summary", "")
        if not isinstance(summary, str) or len(summary) > 300:
            raise Rejected("summary must be a string of at most 300 characters")
        corr = payload.get("correlation_id")
        if corr is not None and (not isinstance(corr, str) or not ID_RE.fullmatch(corr)):
            raise Rejected("invalid correlation_id")
        data = payload.get("data", {})
        if not isinstance(data, dict) or len(json.dumps(data)) > 4096:
            raise Rejected("data must be an object of at most 4 KB")
        # the sender name comes from the token, never from the body
        return self.log.write(sender, event, {"correlation_id": corr, "data": data}, status, summary)

    # ---- the station's own feed -----------------------------------------
    def _remember(self, key: str) -> bool:
        """True if key is new."""
        if key in self._seen:
            return False
        self._seen[key] = None
        while len(self._seen) > self._seen_limit:
            self._seen.popitem(last=False)
        return True

    def ingest_station(self, feed: dict) -> int:
        """Record new station records (oldest first) and integrity changes."""
        written = 0
        for rec in reversed(feed.get("records", [])):  # feed is newest-first
            key = hashlib.sha256(
                json.dumps([rec.get("at"), rec.get("event"), rec.get("correlation_id"), rec.get("summary")]).encode()
            ).hexdigest()
            if not self._remember(key):
                continue
            self.log.write(
                POLLER,
                "mdp:" + str(rec.get("event", "unknown"))[:56],
                {k: rec.get(k) for k in ("correlation_id", "device_id", "at", "actor", "group")},
                "observed",
                str(rec.get("summary", "")),
            )
            written += 1

        integ = feed.get("integrity")
        if isinstance(integ, dict):
            anchors = integ.get("anchors") or {}
            # Compare only state-defining fields. Counters and timestamps
            # (records, anchors.count, anchors.last_at) grow normally and
            # would otherwise log a spurious change on every poll.
            snap = json.dumps(
                [integ.get("chain_ok"), integ.get("complete"), integ.get("broken_at"),
                 anchors.get("ok"), anchors.get("problems")],
                sort_keys=True,
            )
            if snap != self._integrity:
                self._integrity = snap
                ok = bool(integ.get("chain_ok")) and bool(anchors.get("ok", True))
                self.log.write(
                    POLLER,
                    "mdp:integrity",
                    {k: integ.get(k) for k in ("chain_ok", "records", "complete", "broken_at")}
                    | {"anchors_ok": anchors.get("ok")},
                    "ok" if ok else "broken",
                    str(integ.get("reason") or (anchors.get("problems") or [""])[0])[:300],
                )
                written += 1
        return written

    def station_state(self, up: bool, detail: str = "") -> None:
        """Log reachability transitions only (not every failed poll)."""
        if up != self.station_up:
            self.station_up = up
            self.log.write(POLLER, "station:reachable" if up else "station:unreachable", {}, "ok" if up else "down", detail[:300])

    # ---- reads -----------------------------------------------------------
    def tail(self, limit: int = 50, source: str | None = None) -> list[dict]:
        if not self.audit_path.exists():
            return []
        rows = []
        with self.audit_path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    r = json.loads(line)
                    if source is None or r["client"] == source:
                        rows.append(r)
        return rows[-max(1, min(limit, 500)):]

    def verify(self) -> dict:
        return verify(self.audit_path)


def _fetch_activity(station_web: str, timeout: float = 8.0) -> dict:
    req = urllib.request.Request(f"{station_web}/api/activity", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


async def poll_forever(col: Collector, station_web: str, seconds: float, fetch=_fetch_activity) -> None:
    while True:
        try:
            feed = await asyncio.to_thread(fetch, station_web)
            col.station_state(True)
            col.ingest_station(feed)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            col.station_state(False, str(getattr(exc, "reason", exc)))
        await asyncio.sleep(seconds)


def build_app(col: Collector, ingest_tokens: dict[str, str], viewer_tokens: dict[str, str],
              station_web: str = "", poll_seconds: float = 0):
    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            task = None
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    if poll_seconds > 0:
                        task = asyncio.create_task(poll_forever(col, station_web, poll_seconds))
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    if task:
                        task.cancel()
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return

        request = Request(scope, receive)
        path, method = scope["path"], scope["method"]
        auth = request.headers.get("authorization")

        if path == "/healthz":
            return await JSONResponse({"ok": True})(scope, receive, send)

        if path == "/ingest" and method == "POST":
            sender = _match(ingest_tokens, auth)
            if sender is None:
                return await _unauth(scope, receive, send)
            declared = request.headers.get("content-length", "0")
            if declared.isdigit() and int(declared) > MAX_BODY:
                return await JSONResponse({"error": "body too large"}, status_code=413)(scope, receive, send)
            body = await request.body()
            if len(body) > MAX_BODY:
                return await JSONResponse({"error": "body too large"}, status_code=413)(scope, receive, send)
            try:
                rec = col.ingest(sender, json.loads(body or b"null"))
            except json.JSONDecodeError:
                return await JSONResponse({"error": "invalid JSON"}, status_code=400)(scope, receive, send)
            except Rejected as exc:
                return await JSONResponse({"error": str(exc)}, status_code=422)(scope, receive, send)
            return await JSONResponse({"ok": True, "hash": rec["hash"]}, status_code=201)(scope, receive, send)

        if path in ("/verify", "/events", "/status") and method == "GET":
            if _match(viewer_tokens, auth) is None:
                return await _unauth(scope, receive, send)
            if path == "/verify":
                return await JSONResponse(col.verify())(scope, receive, send)
            if path == "/events":
                q = request.query_params
                try:
                    limit = int(q.get("limit", "50"))
                except ValueError:
                    limit = 50
                return await JSONResponse({"events": col.tail(limit, q.get("source"))})(scope, receive, send)
            return await JSONResponse(
                {"station_reachable": col.station_up, "poll_seconds": poll_seconds, "chain": col.verify()}
            )(scope, receive, send)

        return await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)

    return app


async def _unauth(scope, receive, send):
    return await JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})(
        scope, receive, send
    )


if __name__ == "__main__":
    ingest = _load_tokens(Path(os.getenv("COLLECTOR_INGEST_FILE", "/run/secrets/collector_ingest")), "ingest")
    viewer = _load_tokens(Path(os.getenv("COLLECTOR_VIEWER_FILE", "/run/secrets/collector_viewer")), "viewer")
    collector = Collector(os.getenv("COLLECTOR_AUDIT_PATH", "/data/master.jsonl"))
    app = build_app(
        collector, ingest, viewer,
        os.getenv("STATION_WEB", "https://mdp-station-1.tail1f333f.ts.net"),
        float(os.getenv("COLLECTOR_POLL_SECONDS", "5")),
    )
    uvicorn.run(app, host=os.getenv("COLLECTOR_HOST", "0.0.0.0"), port=int(os.getenv("COLLECTOR_PORT", "9200")), log_level="warning")
