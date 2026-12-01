"""Rulebook guard: evaluate an AI-proposed rulebook, then submit it only if it passes.

Verdicts
  approved      identical to, or strictly tighter than, the committed baseline
  needs_review  a human must look (new device, new action, unverifiable allow-list)
  rejected      weakens a safety limit, breaks policy, or is malformed

Only `approved` is ever submitted automatically, and only in mode "auto".
The baseline is the committed contracts/*-rulebook.csv: changing what counts as
safe requires a human commit, not an AI prompt.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "hardware" / "tools"))
import gen_rulebook  # noqa: E402

RISK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
STRONG_OUTCOMES = {"human_confirmation", "second_person_approval", "refuse"}
DEVICE_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")
ALLOW_RES = {
    "usb_serial": re.compile(r"^/dev/tty(ACM|USB)\d{1,2}$"),
    "ble": re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$"),
    "wifi": re.compile(r"^(\d{1,3}\.){3}\d{1,3}:\d{2,5}$"),
}
MAX_CSV = 64 * 1024
MAX_ROWS = 4
MAX_ALLOW = 8


# ---------------------------------------------------------------- parsing


def parse_rows(csv_text: str) -> list[dict]:
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    out = []
    for r in rows:
        out.append({
            "device_id": r.get("device_id", ""),
            "raw": r,
            "caps": {c["name"]: c for c in json.loads(r.get("capabilities") or "[]")},
            "cons": json.loads(r.get("constraints") or "[]"),
        })
    return out


def load_baseline(directory: str | Path) -> dict[str, dict]:
    base: dict[str, dict] = {}
    for p in sorted(Path(directory).glob("*-rulebook.csv")):
        for row in parse_rows(p.read_text(encoding="utf-8")):
            base[row["device_id"]] = row
    return base


def _con_key(c: dict) -> tuple:
    return (c.get("capability"), c.get("param"), c.get("type"))


# ------------------------------------------------------------- evaluation


def _compare(dev: str, new: dict, old: dict, reject: list[str], review: list[str]) -> None:
    for name, ocap in old["caps"].items():
        ncap = new["caps"].get(name)
        if ncap is None:
            (reject if ocap.get("safe_state") or ocap.get("kind") == "action" else review).append(
                f"{dev}: capability '{name}' was removed")
            continue
        if ocap.get("safe_state") and not ncap.get("safe_state"):
            reject.append(f"{dev}.{name}: safe_state flag removed")
        if ocap.get("safe_state_command") != ncap.get("safe_state_command"):
            review.append(f"{dev}.{name}: safe_state_command changed")
        if RISK.get(ncap.get("risk"), 9) > RISK.get(ocap.get("risk"), 9):
            reject.append(f"{dev}.{name}: risk raised {ocap.get('risk')} -> {ncap.get('risk')}")
        if ocap.get("outcome") in STRONG_OUTCOMES and ncap.get("outcome") != ocap.get("outcome"):
            reject.append(f"{dev}.{name}: approval outcome weakened ({ocap.get('outcome')} -> {ncap.get('outcome', 'permit')})")
        for field in ("lease_ms", "max_run_s"):
            if field in ocap and (field not in ncap or ncap[field] > ocap[field]):
                reject.append(f"{dev}.{name}: {field} loosened or removed")
    for name, ncap in new["caps"].items():
        if name not in old["caps"] and ncap.get("kind") == "action":
            review.append(f"{dev}: new action '{name}' ({ncap.get('risk')})")

    new_cons = {_con_key(c): c for c in new["cons"]}
    for oc in old["cons"]:
        nc = new_cons.get(_con_key(oc))
        label = f"{dev}.{oc.get('capability')}"
        if nc is None:
            reject.append(f"{label}: {oc.get('type')} constraint removed")
            continue
        t = oc.get("type")
        if t == "range" and (nc.get("min", -1e9) < oc["min"] or nc.get("max", 1e9) > oc["max"]):
            reject.append(f"{label}: range widened {oc['min']}..{oc['max']} -> {nc.get('min')}..{nc.get('max')}")
        elif t == "magnitude" and nc.get("max_pct", 1e9) > oc["max_pct"]:
            reject.append(f"{label}: magnitude cap raised {oc['max_pct']} -> {nc.get('max_pct')}")
        elif t == "rate" and nc.get("min_interval_ms", 0) < oc["min_interval_ms"]:
            reject.append(f"{label}: rate limit loosened {oc['min_interval_ms']} -> {nc.get('min_interval_ms')} ms")
    for key, nc in new_cons.items():
        if key not in {_con_key(c) for c in old["cons"]}:
            pass  # an added constraint only tightens


def evaluate(csv_text: str, allow: list[str], baseline: dict[str, dict]) -> dict:
    reject: list[str] = []
    review: list[str] = []

    if not isinstance(csv_text, str) or not csv_text.strip():
        return _result(["empty rulebook"], [], [])
    if len(csv_text) > MAX_CSV:
        return _result([f"rulebook larger than {MAX_CSV} bytes"], [], [])

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "candidate.csv"
        p.write_text(csv_text, encoding="utf-8", newline="")
        reject += gen_rulebook.validate_csv(p)
    if reject:
        return _result(reject, [], [])

    try:
        rows = parse_rows(csv_text)
    except (json.JSONDecodeError, KeyError, TypeError, csv.Error) as exc:
        return _result([f"unparseable rulebook: {exc}"], [], [])
    if not 1 <= len(rows) <= MAX_ROWS:
        return _result([f"expected 1..{MAX_ROWS} device rows, got {len(rows)}"], [], [])

    for row in rows:
        dev, raw = row["device_id"], row["raw"]
        if not DEVICE_RE.fullmatch(dev):
            reject.append(f"invalid device_id {dev!r}")
            continue
        for col in ("sequence", "issuer", "signature"):
            if (raw.get(col) or "").strip():
                reject.append(f"{dev}: column '{col}' must be empty (the desk signs it)")
        for name, cap in row["caps"].items():
            if cap.get("kind") == "action" and RISK.get(cap.get("risk"), 9) >= RISK["high"]:
                reject.append(f"{dev}.{name}: risk '{cap.get('risk')}' is refused on tier-3 boards")
        old = baseline.get(dev)
        if old is None:
            review.append(f"{dev}: device not in the committed baseline")
        else:
            _compare(dev, row, old, reject, review)

    if not allow:
        review.append("no allow-list entries supplied")
    if len(allow) > MAX_ALLOW:
        reject.append(f"too many allow-list entries (max {MAX_ALLOW})")
    for line in allow[:MAX_ALLOW]:
        adapter, _, addr = str(line).partition("=")
        rx = ALLOW_RES.get(adapter)
        if rx is None or not rx.fullmatch(addr):
            reject.append(f"bad allow-list entry {line!r}")

    return _result(reject, review, [r["device_id"] for r in rows])


def _result(reject: list[str], review: list[str], devices: list[str]) -> dict:
    verdict = "rejected" if reject else "needs_review" if review else "approved"
    return {"verdict": verdict, "reasons": reject + review, "devices": devices}


# --------------------------------------------------------------- submitter


def http_submit(station_web: str, payload: dict, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(
        f"{station_web}/api/rulebook", json.dumps(payload).encode(),
        {"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode()
            try:
                return {"ok": True, "http": resp.status, "response": json.loads(body)}
            except json.JSONDecodeError:
                return {"ok": True, "http": resp.status, "response": body[:500]}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "http": exc.code, "response": exc.read().decode()[:500]}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": str(exc.reason)}


class RulebookGuard:
    def __init__(self, baseline_dir: str | Path, team: str, station_web: str, mode: str = "review",
                 per_hour: int = 3, submit=http_submit, clock=time.time):
        if mode not in ("auto", "review"):
            raise ValueError("mode must be 'auto' or 'review'")
        self.baseline = load_baseline(baseline_dir)
        if not self.baseline:
            raise RuntimeError(f"no baseline rulebooks found in {baseline_dir}")
        self.team, self.station_web, self.mode, self.per_hour = team, station_web, mode, per_hour
        self._submit, self._clock = submit, clock
        self._lock = threading.Lock()
        self._sent: dict[str, dict] = {}      # sha -> result of a real submission
        self._times: list[float] = []         # submission timestamps (rate limit)
        self.pending: dict[str, dict] = {}    # id -> held proposal

    @staticmethod
    def digest(csv_text: str, allow: list[str]) -> str:
        return hashlib.sha256((csv_text + "\n--\n" + "\n".join(allow)).encode()).hexdigest()

    def propose(self, csv_text: str, allow: list[str], note: str = "") -> dict:
        allow = [str(a).strip() for a in (allow or [])]
        sha = self.digest(csv_text if isinstance(csv_text, str) else "", allow)
        ev = evaluate(csv_text, allow, self.baseline)
        out = {"sha": sha[:16], **ev, "submitted": False}

        with self._lock:
            if ev["verdict"] == "rejected":
                out["next"] = "Fix the listed problems and propose again."
                return out
            if sha in self._sent:
                out.update(duplicate=True, previous=self._sent[sha], next="Already submitted; nothing sent.")
                return out
            if ev["verdict"] == "needs_review" or self.mode == "review":
                pid = uuid.uuid4().hex[:8]
                self.pending[pid] = {"id": pid, "sha": sha, "csv": csv_text, "allow": allow, "note": note[:200],
                                     "reasons": ev["reasons"], "devices": ev["devices"]}
                out.update(held=True, pending_id=pid, next="Held for a human approver; nothing was sent.")
                return out
            return self._send(out, sha, csv_text, allow, note)

    def approve(self, pending_id: str) -> dict:
        """Human path: submit a held proposal (still rate limited, never if rejected)."""
        with self._lock:
            item = self.pending.get(pending_id)
            if not item:
                return {"submitted": False, "error": "no such pending id"}
            ev = evaluate(item["csv"], item["allow"], self.baseline)
            if ev["verdict"] == "rejected":
                return {"submitted": False, "error": "no longer passes policy", "reasons": ev["reasons"]}
            res = self._send({"sha": item["sha"][:16], **ev, "submitted": False},
                             item["sha"], item["csv"], item["allow"], item["note"])
            if res.get("submitted"):
                del self.pending[pending_id]
            return res

    def reject(self, pending_id: str) -> dict:
        with self._lock:
            return {"removed": self.pending.pop(pending_id, None) is not None}

    def _send(self, out: dict, sha: str, csv_text: str, allow: list[str], note: str) -> dict:
        now = self._clock()
        self._times = [t for t in self._times if now - t < 3600]
        if len(self._times) >= self.per_hour:
            out.update(rate_limited=True, next=f"Limit of {self.per_hour} submissions per hour reached.")
            return out
        res = self._submit(self.station_web, {"team": self.team, "csv": csv_text,
                                              "allow": "\n".join(allow), "note": note})
        if res.get("ok"):
            self._times.append(now)
            self._sent[sha] = {"at": now, "response": res.get("response")}
            out.update(submitted=True, response=res.get("response"))
        else:
            out.update(error="station did not accept the submission", detail=res)
        return out
