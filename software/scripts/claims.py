#!/usr/bin/env python3
"""Draft the challenge's claims list from real station records, and verify it against the station's own log.

    python3 scripts/claims.py draft  --out ../submission/CLAIMS.csv --report ../submission/CLAIMS_GAPS.md
    python3 scripts/claims.py verify --claims ../submission/CLAIMS.csv        # needs the station online

Why: "if it is not in your log, it did not happen". Every row here is a correlation id taken from a record the
station itself wrote (we read our collector's copy of the station's activity feed). Nothing is invented: a
requirement with no record behind it is listed as a GAP and gets no row.

Output columns are exactly the challenge's: requirement,shows,correlation_id,what happened
Standard library only (Python 3.8+); `verify` also imports mdp_client from this repository.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLUMNS = ["requirement", "shows", "correlation_id", "what happened"]
LIMIT_WORDS = re.compile(r"(exceeds|above maximum|below minimum|outside|too frequent|rate limit|range)", re.I)
HELD = "held for a person"
STATION_CLOCK_NOTE = "times are the station's clock (about 3 h 19 min behind real time)"


# ----------------------------------------------------------------------------- reading records

def load_events(url: str, token: str, limit: int = 500) -> list[dict]:
    req = urllib.request.Request(f"{url.rstrip('/')}/events?limit={limit}", headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())["events"]


def to_records(events: list[dict]) -> list[dict]:
    """Collector events that came from the station -> flat, time-ordered records."""
    out = []
    for e in events:
        tool = e.get("tool", "")
        if e.get("client") != "mdp-poller" or not tool.startswith("mdp:"):
            continue
        a = e.get("args") or {}
        out.append({"kind": tool[4:], "cid": a.get("correlation_id"), "device": a.get("device_id"),
                    "at": a.get("at") or "", "text": (e.get("detail") or "").strip()})
    return sorted(out, key=lambda r: r["at"])


def _seconds(at: str) -> int:
    try:
        h, m, s = at[11:19].split(":")
        d = int(at[8:10])
        return d * 86400 + int(h) * 3600 + int(m) * 60 + int(s)
    except (ValueError, IndexError):
        return -10**9


# ----------------------------------------------------------------------------- drafting

def approval_chains(recs: list[dict], failed: set[str]) -> list[dict]:
    """hold -> approval -> send, matched by device, command and time (they have three DIFFERENT correlation ids).

    A hold waits at most about 2 minutes for a person; the send follows the approval within seconds.
    Chains whose send failed (or never happened) are dropped: they prove nothing.
    """
    chains, used_approvals = [], set()
    for i, h in enumerate(recs):
        if h["kind"] != "actuation.denied" or HELD not in h["text"] or not h["cid"]:
            continue
        m = re.match(r"^(\S+) on (\S+),", h["text"])
        if not m:
            continue
        inv, device = m.group(1), m.group(2)
        cap = inv.split(":")[0]
        a = next((r for r in recs[i + 1:] if r["kind"] == "approval.granted" and r["cid"] not in used_approvals
                  and r["device"] == device and f"approved {cap} " in r["text"]
                  and 0 <= _seconds(r["at"]) - _seconds(h["at"]) <= 150), None)
        if not a:
            continue
        s = next((r for r in recs if r["kind"] == "actuation.dispatched" and r["device"] == device
                  and f"sent {inv} " in r["text"] and 0 <= _seconds(r["at"]) - _seconds(a["at"]) <= 15), None)
        if not s or s["cid"] in failed:
            continue
        used_approvals.add(a["cid"])
        chains.append({"inv": inv, "device": device, "hold": h, "approval": a, "send": s})
    return chains


def draft(recs: list[dict]) -> tuple[list[dict], list[str]]:
    rows: list[dict] = []
    gaps: list[str] = []
    failed = {r["cid"] for r in recs if r["kind"] == "action.failed" and r["cid"]}

    def add(req, shows, r, what=None):
        rows.append({"requirement": req, "shows": shows, "correlation_id": r["cid"],
                     "what happened": what or f"{r['text']} ({r['at']})"})

    # Core 1: three adapters. A device counts when a command to it went out and did not fail.
    adapters = {"press_cell": "usb_serial", "conveyor_line": "ble"}
    for dev, adapter in adapters.items():
        sent = [r for r in recs if r["kind"] == "actuation.dispatched" and r["device"] == dev and r["cid"] not in failed]
        if sent:
            add("Core 1 Three adapters", "working", sent[-1], f"{adapter}: {sent[-1]['text']} ({sent[-1]['at']})")
        else:
            gaps.append(f"Core 1: no successful command on {dev} ({adapter}) in the records.")
    gaps.append("Core 1: only 2 adapters (usb_serial, ble) have records. A third (wifi) is needed, or say plainly in the scenario that it was not available.")

    # Core 2: safe limits. Refusals that name a limit, one per distinct kind of refusal.
    seen = set()
    for r in recs:
        if r["kind"] != "actuation.denied" or "was refused" not in r["text"] or not LIMIT_WORDS.search(r["text"]):
            continue
        key = re.sub(r"\d+(\.\d+)?", "N", r["text"].split("was refused")[0] + r["text"].split("was refused")[-1])[:90]
        if key in seen or not r["cid"]:
            continue
        seen.add(key)
        add("Core 2 Safe limits", "refusing", r, f"{r['text']} Nothing was sent. ({r['at']})")
    if not seen:
        gaps.append("Core 2: no limit refusal recorded yet (try a press angle above 120 or a beep above 1000 ms).")
    for dev in adapters:
        ok = [r for r in recs if r["kind"] == "actuation.dispatched" and r["device"] == dev and r["cid"] not in failed]
        if ok:
            add("Core 2 Safe limits", "working", ok[-1], f"{ok[-1]['text']} (a command inside the limits went through) ({ok[-1]['at']})")

    # Core 3: human approval, three records per approved command.
    chains = approval_chains(recs, failed)
    for c in chains[-2:]:
        add("Core 3 Human approval", "refusing", c["hold"], f"{c['inv']} was held for a person to approve; nothing moved yet (1 of 3) ({c['hold']['at']})")
        add("Core 3 Human approval", "working", c["approval"], f"{c['approval']['text']} (2 of 3) ({c['approval']['at']})")
        add("Core 3 Human approval", "working", c["send"], f"{c['send']['text']} only after the approval (3 of 3) ({c['send']['at']})")
    if not chains:
        gaps.append("Core 3: no complete hold, approval and send chain recorded.")

    # Core 4: interlock (a rule where one device's state controls another).
    fired = [r for r in recs if r["kind"] == "rule.fired"]
    for r in fired[-2:]:
        add("Core 4 Interlock", "failing safe", r)
    if not fired:
        gaps.append("Core 4: NO rule.fired record. The interlock rule is not registered or has not triggered. This requirement is not demonstrated.")

    # Optional features, only when the station recorded them.
    optional = [("device.lease_expired", "Optional: Lost connection", "failing safe"),
                ("telemetry.stale", "Optional: Stale data", "failing safe"),
                ("stop_all.finished", "Optional: Emergency stop", "failing safe"),
                ("actuation.simulated", "Optional: Dry run", "working")]
    for kind, req, shows in optional:
        got = [r for r in recs if r["kind"] == kind]
        for r in got[-1:]:
            add(req, shows, r)
        if not got:
            gaps.append(f"{req}: no {kind} record yet.")
    return rows, gaps


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


def gaps_report(rows: list[dict], gaps: list[str], total: int) -> str:
    reqs = {}
    for r in rows:
        reqs.setdefault(r["requirement"], 0)
        reqs[r["requirement"]] += 1
    lines = ["# Claims draft: what is backed by records and what is not", "",
             f"Built from {total} station records ({STATION_CLOCK_NOTE}). Rows below come from records the station wrote; "
             "nothing is invented. Before submitting, run `python3 scripts/claims.py verify` while the station is online.", "",
             "## Rows by requirement", ""]
    lines += [f"- {k}: {v} row(s)" for k, v in sorted(reqs.items())] or ["- none"]
    lines += ["", "## Gaps (no record, so no row)", ""] + [f"- {g}" for g in gaps]
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- verifying

def verify_rows(rows: list[dict], trail) -> list[tuple[str, bool, str]]:
    """trail(correlation_id) -> the MDP's get_audit_trail answer. Returns (id, ok, note) per row."""
    out = []
    for r in rows:
        cid = r["correlation_id"]
        try:
            t = trail(cid)
        except Exception as exc:  # station offline etc.
            out.append((cid, False, f"could not ask the station: {str(exc)[:80]}"))
            continue
        recs = t.get("records") if isinstance(t, dict) else None
        events = {x.get("event") for x in recs or [] if isinstance(x, dict)}
        if not recs or t.get("found") is False:
            out.append((cid, False, "not found in the station's audit trail"))
            continue
        # a "working" row that describes a command being sent must also show the board acknowledging it
        if r["shows"] == "working" and re.search(r"\bsent \S+ on \S+\.", r["what happened"]):
            if "action.acknowledged" in events:
                out.append((cid, True, "found; the board acknowledged it"))
            elif "action.failed" in events:
                out.append((cid, False, "found, but the command FAILED on the board"))
            else:
                out.append((cid, True, "found; no acknowledgement recorded (check by hand)"))
        else:
            out.append((cid, True, "found"))
    return out


# ----------------------------------------------------------------------------- command line

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft", help="write the claims CSV and a gaps report from the collector's copy of the station log")
    d.add_argument("--collector", default="http://127.0.0.1:9200")
    d.add_argument("--token-file", default=str(ROOT / "secrets" / "viewer_token"))
    d.add_argument("--from-file", help="read a saved /events JSON instead of calling the collector")
    d.add_argument("--out", default=str(ROOT.parent / "submission" / "CLAIMS.csv"))
    d.add_argument("--report", default=str(ROOT.parent / "submission" / "CLAIMS_GAPS.md"))
    v = sub.add_parser("verify", help="check every claim against the station's own audit trail (station must be online)")
    v.add_argument("--claims", default=str(ROOT.parent / "submission" / "CLAIMS.csv"))
    a = ap.parse_args()

    if a.cmd == "draft":
        if a.from_file:
            events = json.loads(Path(a.from_file).read_text())["events"]
        else:
            try:
                events = load_events(a.collector, Path(a.token_file).read_text().strip())
            except (urllib.error.URLError, OSError) as exc:
                print(f"cannot read the collector at {a.collector}: {exc}\nstart the stack first (make up-all)", file=sys.stderr)
                return 2
        recs = to_records(events)
        rows, gaps = draft(recs)
        write_csv(rows, Path(a.out))
        Path(a.report).write_text(gaps_report(rows, gaps, len(recs)), encoding="utf-8")
        print(f"{len(rows)} claim rows -> {a.out}\n{len(gaps)} gaps -> {a.report}")
        for g in gaps:
            print("  GAP:", g)
        return 0

    sys.path.insert(0, str(ROOT))
    from mdp_client import MDPClient, MDPError  # noqa: E402
    rows = list(csv.DictReader(Path(a.claims).open(encoding="utf-8")))
    try:
        client = MDPClient()
        client.connect()
    except MDPError as exc:
        print(f"the station is not reachable: {exc}\nrun this again when it is back", file=sys.stderr)
        return 2
    results = verify_rows(rows, lambda cid: client.call("get_audit_trail", {"correlation_id": cid}))
    bad = 0
    for (cid, ok, note), r in zip(results, rows):
        print(f"[{'ok' if ok else 'FAIL'}] {cid}  {r['requirement']} / {r['shows']}: {note}")
        bad += not ok
    print(f"\n{len(rows) - bad} of {len(rows)} claims confirmed by the station's own audit trail")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
