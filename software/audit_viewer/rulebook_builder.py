"""Turn an AI answer into an MDP rulebook CSV row, following MDP-rulebook-guide.md.

Accepted input (pasted AI output or a chat reply):
  * a ```rulebook block holding a small JSON description of ONE device (see ASK_PROMPT), or
  * a finished rulebook CSV (header + one row), optionally inside a ```csv block.

The result is a CSV row in the exact shape the station's Rulebook page expects (11 columns, JSON in quoted fields with doubled
quotes, sequence/issuer/signature empty), a list of plain-language checks, and the guard's comparison with the committed rulebooks.

This module only BUILDS and CHECKS. Nothing here sends anything: a person submits the CSV on the station's Rulebook page.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HEADERS = ["device_id", "device_name", "model", "manufacturer", "version", "capabilities", "policies", "constraints",
           "sequence", "issuer", "signature"]
MAX_TEXT = 20000
MAX_CSV = 64 * 1024
DEVICE_RE = re.compile(r"[A-Za-z0-9_]{1,40}")
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
RISKS = ("low", "medium", "high", "critical")
OUTCOMES = ("permit", "human_confirmation", "second_person_approval", "refuse")
CAP_KEYS = {"name", "kind", "description", "usage", "risk", "params", "safe_state_command", "safe_state", "outcome",
            "lease_ms", "max_run_s", "expected_load"}
BLOCK_RE = re.compile(r"```\s*(rulebook|csv|json)[^\n]*\n(.*?)\n\s*```", re.DOTALL | re.IGNORECASE)
ALLOW_FALLBACK = {
    "usb_serial": re.compile(r"/dev/tty(ACM|USB)\d{1,2}"),
    "ble": re.compile(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}"),
    "wifi": re.compile(r"(\d{1,3}\.){3}\d{1,3}:\d{2,5}"),
}

ASK_PROMPT = """Write an MDP rulebook for ONE device. Reply with a short explanation, then ONE block in exactly this form (valid JSON):

```rulebook
{"device_id":"press_cell","device_name":"Press cell","model":"uno","manufacturer":"Team 102","version":"0.1",
 "capabilities":[
  {"name":"press_stop","kind":"action","description":"Stop the press (safe state)","usage":"invoke press_stop","risk":"low","params":[],"safe_state":true},
  {"name":"press_set","kind":"action","description":"Move the press to an angle, 0-120","usage":"invoke press_set:{angle}","risk":"medium",
   "params":[{"name":"angle","type":"int"}],"safe_state_command":"press_stop","outcome":"human_confirmation"},
  {"name":"distance_cm","kind":"telemetry","description":"Distance in cm (0 = no echo)","usage":"read distance_cm","risk":"low","params":[]}],
 "constraints":[
  {"capability":"press_set","param":"angle","type":"range","min":0,"max":120},
  {"capability":"press_set","type":"rate","min_interval_ms":2000}],
 "policies":[{"key":"press","value":"Never past 120 degrees"}],
 "allow":["usb_serial=/dev/ttyACM0"]}
```

Rules: device_id uses letters, digits and _ only (no dots). Every action has risk low or medium (higher is refused on our boards). Exactly the safe-state action carries "safe_state": true and the others name it in "safe_state_command". Every numeric parameter needs a "range" constraint. Constraint types: range (param, min, max), magnitude (scale_max, max_pct), rate (min_interval_ms), time_window (start, end, tz). "outcome" is permit, human_confirmation, second_person_approval or refuse. Policies are notes only: put real limits in constraints. A person reviews and submits it; you cannot send it.

My device: """


# ----------------------------------------------------------------------------- helpers

def _tools():
    """(gen_rulebook, rulebook_guard) or (None, None) when they are not importable here."""
    for p in (REPO / "hardware" / "tools", REPO / "software" / "guard"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    try:
        import gen_rulebook
    except Exception:
        gen_rulebook = None
    try:
        import rulebook_guard
    except Exception:
        rulebook_guard = None
    return gen_rulebook, rulebook_guard


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def _s(v, cap=200) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", v).strip()[:cap] if isinstance(v, str) else ""


class Checks:
    def __init__(self):
        self.items: list[dict] = []

    def ok(self, text):   self.items.append({"level": "ok", "text": text})
    def warn(self, text): self.items.append({"level": "warn", "text": text})
    def bad(self, text):  self.items.append({"level": "bad", "text": text})
    @property
    def failed(self): return any(i["level"] == "bad" for i in self.items)


# ----------------------------------------------------------------------------- the guide's rules

def check_parts(meta: dict, caps: object, pols: object, cons: object, c: Checks) -> None:
    did = meta.get("device_id", "")
    if isinstance(did, str) and DEVICE_RE.fullmatch(did):
        c.ok(f"device_id '{did}' is valid")
    else:
        c.bad("device_id must be 1-40 letters, digits or _ (no dots, no spaces)")
    for key in ("device_name", "model", "manufacturer", "version"):
        if not _s(meta.get(key), 120):
            c.warn(f"{key} is empty (it is descriptive, but fill it in)")

    if not isinstance(caps, list) or not caps:
        c.bad("capabilities must be a list with at least one entry")
        return
    if len(caps) > 30:
        c.bad("too many capabilities (max 30)")
        return
    by_name: dict[str, dict] = {}
    for i, cap in enumerate(caps, 1):
        if not isinstance(cap, dict):
            c.bad(f"capability #{i} is not an object")
            continue
        n = cap.get("name")
        label = f"'{n}'" if isinstance(n, str) else f"#{i}"
        if not isinstance(n, str) or not NAME_RE.fullmatch(n):
            c.bad(f"capability {label}: name must be lowercase letters, digits and _")
            continue
        if n in by_name:
            c.bad(f"capability '{n}' is listed twice")
            continue
        by_name[n] = cap
        extra = sorted(set(cap) - CAP_KEYS)
        if extra:
            c.warn(f"{n}: unknown field(s) {', '.join(map(str, extra[:4]))} (the MDP may ignore them)")
        kind = cap.get("kind")
        if kind not in ("action", "telemetry"):
            c.bad(f"{n}: kind must be 'action' or 'telemetry'")
        risk = cap.get("risk")
        if risk not in RISKS:
            c.bad(f"{n}: risk must be low, medium, high or critical")
        elif kind == "action" and risk in ("high", "critical"):
            c.bad(f"{n}: risk '{risk}' is refused on your own boards (device_tier_insufficient). Use medium or below")
        params = cap.get("params", [])
        pnames: list[str] = []
        if not isinstance(params, list):
            c.bad(f"{n}: params must be a list")
        else:
            for p in params:
                if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not NAME_RE.fullmatch(p.get("name", "")):
                    c.bad(f"{n}: each param needs a lowercase name")
                    continue
                pnames.append(p["name"])
                if p.get("type") != "int":
                    c.warn(f"{n}.{p['name']}: the guide only documents type 'int'")
        usage = cap.get("usage")
        if not isinstance(usage, str) or not usage.strip():
            c.bad(f"{n}: usage is missing (e.g. 'invoke {n}')")
        else:
            holes = PLACEHOLDER_RE.findall(usage)
            if sorted(holes) != sorted(pnames):
                c.bad(f"{n}: usage placeholders {holes or 'none'} do not match params {pnames or 'none'}")
            if n not in usage:
                c.warn(f"{n}: usage does not mention the command name")
        if not _s(cap.get("description")):
            c.warn(f"{n}: no description")
        if kind == "telemetry" and pnames:
            c.warn(f"{n}: a telemetry reading normally has no params")
        if "outcome" in cap:
            if cap["outcome"] not in OUTCOMES:
                c.bad(f"{n}: outcome must be one of {', '.join(OUTCOMES)}")
            elif kind != "action":
                c.warn(f"{n}: outcome only applies to actions")
        for key, hi in (("lease_ms", 600000), ("max_run_s", 3600)):
            if key in cap and not (isinstance(cap[key], int) and not isinstance(cap[key], bool) and 1 <= cap[key] <= hi):
                c.bad(f"{n}: {key} must be a whole number from 1 to {hi}")
        if "expected_load" in cap and not _is_num(cap["expected_load"]):
            c.warn(f"{n}: expected_load should be a number")

    actions = {n: x for n, x in by_name.items() if x.get("kind") == "action"}
    safe = [n for n, x in actions.items() if x.get("safe_state") is True]
    if actions and not safe:
        c.bad("no action is marked \"safe_state\": true (the action that makes the device safe)")
    elif safe:
        c.ok(f"safe-state action: {', '.join(safe)}")
    for n, x in actions.items():
        ref = x.get("safe_state_command")
        if ref is not None and (ref not in actions):
            c.bad(f"{n}: safe_state_command '{ref}' is not an action in this rulebook")
        elif ref is None and x.get("safe_state") is not True and x.get("risk") != "low":
            c.warn(f"{n}: a {x.get('risk')} action should name its safe_state_command")
    for n, x in by_name.items():
        if x.get("kind") == "telemetry" and x.get("safe_state") is True:
            c.bad(f"{n}: only an action can be the safe state")

    if not isinstance(cons, list):
        c.bad("constraints must be a list")
        cons = []
    covered: set[tuple[str, str]] = set()
    for i, k in enumerate(cons, 1):
        if not isinstance(k, dict):
            c.bad(f"constraint #{i} is not an object")
            continue
        cap_name, typ = k.get("capability"), k.get("type")
        label = f"{cap_name}/{typ}"
        cap = by_name.get(cap_name) if isinstance(cap_name, str) else None
        if cap is None:
            c.bad(f"constraint {label}: capability '{cap_name}' is not in this rulebook")
            continue
        if cap.get("kind") != "action":
            c.bad(f"constraint {label}: limits only apply to actions")
            continue
        pn = [p.get("name") for p in cap.get("params", []) if isinstance(p, dict)]
        if typ == "range":
            if k.get("param") not in pn:
                c.bad(f"constraint {label}: param '{k.get('param')}' is not a param of {cap_name}")
            elif not (_is_num(k.get("min")) and _is_num(k.get("max"))):
                c.bad(f"constraint {label}: range needs numeric min and max")
            elif k["min"] > k["max"]:
                c.bad(f"constraint {label}: min is above max")
            else:
                covered.add((cap_name, k["param"]))
        elif typ == "magnitude":
            if not (_is_num(k.get("scale_max")) and _is_num(k.get("max_pct"))):
                c.bad(f"constraint {label}: magnitude needs numeric scale_max and max_pct")
            elif not (0 < k["max_pct"] <= 100):
                c.bad(f"constraint {label}: max_pct must be above 0 and at most 100")
        elif typ == "rate":
            if not (isinstance(k.get("min_interval_ms"), int) and not isinstance(k.get("min_interval_ms"), bool) and k["min_interval_ms"] >= 0):
                c.bad(f"constraint {label}: rate needs a whole-number min_interval_ms (0 or more)")
        elif typ == "time_window":
            if not (isinstance(k.get("start"), str) and isinstance(k.get("end"), str) and isinstance(k.get("tz"), str) and k.get("tz")
                    and TIME_RE.fullmatch(k["start"]) and TIME_RE.fullmatch(k["end"])):
                c.bad(f"constraint {label}: time_window needs start and end as HH:MM and a tz")
            else:
                c.warn(f"constraint {label}: the exact time_window format is not shown in the docs; compare it with the station's sample")
        else:
            c.bad(f"constraint on {cap_name}: type must be range, magnitude, rate or time_window")
    for n, x in actions.items():
        for p in x.get("params", []) if isinstance(x.get("params"), list) else []:
            if isinstance(p, dict) and p.get("name") and (n, p["name"]) not in covered:
                c.warn(f"{n}.{p['name']} has no range limit, so the MDP will accept any value")
    if cons and not c.failed:
        c.ok(f"{len(cons)} limit(s) check out")

    if pols is not None:
        if not isinstance(pols, list) or not all(isinstance(p, dict) and isinstance(p.get("key"), str) and isinstance(p.get("value"), str) for p in pols):
            c.bad("policies must be a list of {key, value} text notes")
        elif pols:
            c.warn("policies are notes only: the MDP does not enforce them (the limits above do)")


def check_allow(allow: list[str], c: Checks, guard_mod) -> list[str]:
    rx = getattr(guard_mod, "ALLOW_RES", ALLOW_FALLBACK) if guard_mod else ALLOW_FALLBACK
    clean = []
    for line in allow:
        line = _s(line, 120)
        if not line:
            continue
        adapter, _, addr = line.partition("=")
        r = rx.get(adapter)
        if r is None or not r.fullmatch(addr):
            c.bad(f"allow-list entry '{line}' is not valid (use usb_serial=/dev/ttyACM0, ble=AA:BB:CC:DD:EE:FF or wifi=192.168.1.5:80)")
        else:
            clean.append(line)
    if len(clean) > 8:
        c.bad("too many allow-list entries (max 8)")
    if not clean:
        c.warn("no allow-list entry yet: add one (for example usb_serial=/dev/ttyACM0) before submitting")
    else:
        c.ok(f"{len(clean)} allow-list entr{'y' if len(clean) == 1 else 'ies'}")
    return clean


# ----------------------------------------------------------------------------- input -> parts

def extract(text: object) -> tuple[str | None, object, str | None]:
    """('spec', dict) | ('csv', str) | (None, None, problem)."""
    if not isinstance(text, str) or not text.strip():
        return None, None, "paste the AI's answer first"
    text = text[:MAX_TEXT]
    for m in BLOCK_RE.finditer(text):
        label, body = m.group(1).lower(), m.group(2)
        if label == "csv" or (label != "rulebook" and body.lstrip().startswith("device_id,")):
            return "csv", body, None
        try:
            obj = json.loads(body)
        except json.JSONDecodeError as exc:
            if label == "rulebook":
                return None, None, f"the rulebook block is not valid JSON ({exc.msg} at line {exc.lineno})"
            continue
        if isinstance(obj, dict) and "device_id" in obj:
            return "spec", obj, None
    stripped = text.strip()
    if stripped.startswith("device_id,"):
        return "csv", stripped, None
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict) and "device_id" in obj:
                return "spec", obj, None
        except json.JSONDecodeError as exc:
            return None, None, f"that looks like JSON but is not valid ({exc.msg} at line {exc.lineno})"
    return None, None, "no ```rulebook block or rulebook CSV found in the pasted text"


def to_csv(meta: dict, caps, pols, cons) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, doublequote=True, lineterminator="\n")
    dump = lambda v: json.dumps(v, separators=(", ", ": "), ensure_ascii=False)  # noqa: E731  (same spacing as the docs sample)
    w.writerow(HEADERS)
    w.writerow([meta["device_id"], meta["device_name"], meta["model"], meta["manufacturer"], meta["version"],
                dump(caps), dump(pols), dump(cons), "", "", ""])
    return buf.getvalue()


def parse_csv(csv_text: str) -> tuple[dict | None, list, list, list, str | None]:
    try:
        rows = list(csv.reader(io.StringIO(csv_text)))
    except csv.Error as exc:
        return None, [], [], [], f"the CSV cannot be read: {exc}"
    rows = [r for r in rows if r]
    if len(rows) != 2:
        return None, [], [], [], "expected the header row plus exactly one device row"
    if rows[0] != HEADERS:
        return None, [], [], [], "the header row must be exactly: " + ",".join(HEADERS)
    if len(rows[1]) != 11:
        return None, [], [], [], f"the device row has {len(rows[1])} columns, expected 11"
    rec = dict(zip(HEADERS, rows[1]))
    out = []
    for col in ("capabilities", "policies", "constraints"):
        try:
            out.append(json.loads(rec[col] or "[]"))
        except json.JSONDecodeError as exc:
            return None, [], [], [], f"{col} is not valid JSON ({exc.msg})"
    return rec, out[0], out[1], out[2], None


# ----------------------------------------------------------------------------- the whole job

def make(text: object, allow_override: list[str] | None = None, baseline_dir: str | Path | None = None) -> dict:
    """Pasted AI output -> {ok, csv, allow, device_id, name, checks, guard, problem}."""
    gen, guard_mod = _tools()
    c = Checks()
    base = {"ok": False, "csv": "", "allow": [], "device_id": "", "name": "", "checks": c.items, "guard": None, "problem": None}
    kind, obj, problem = extract(text)
    if kind is None:
        base["problem"] = problem
        return base
    allow_in: list[str] = []
    if kind == "spec":
        spec = obj
        meta = {"device_id": spec.get("device_id"), "device_name": _s(spec.get("device_name"), 120) or _s(spec.get("device_id"), 40),
                "model": _s(spec.get("model"), 120) or "custom", "manufacturer": _s(spec.get("manufacturer"), 120) or "Team",
                "version": _s(spec.get("version"), 40) or "0.1"}
        caps, pols, cons = spec.get("capabilities"), spec.get("policies", []), spec.get("constraints", [])
        a = spec.get("allow", [])
        allow_in = [x for x in a if isinstance(x, str)] if isinstance(a, list) else []
        extra = sorted(set(spec) - {"device_id", "device_name", "model", "manufacturer", "version", "capabilities", "policies", "constraints", "allow"})
        if extra:
            c.warn("ignored unknown field(s): " + ", ".join(_s(str(e), 30) for e in extra[:5]))
        if any(spec.get(k) for k in ("sequence", "issuer", "signature")):
            c.warn("sequence, issuer and signature were dropped: the desk fills those in")
    else:
        if len(obj) > MAX_CSV:
            base["problem"] = "the CSV is larger than 64 KB"
            return base
        rec, caps, pols, cons, err = parse_csv(obj)
        if err:
            base["problem"] = err
            return base
        meta = {k: rec[k] for k in ("device_id", "device_name", "model", "manufacturer", "version")}
        if any(rec[k].strip() for k in ("sequence", "issuer", "signature")):
            c.warn("sequence, issuer and signature were cleared: the desk fills those in when signing")
    if not isinstance(meta["device_id"], str):
        c.bad("device_id is missing")
        base["problem"] = "the rulebook has no device_id"
        return base
    check_parts(meta, caps, pols, cons, c)
    allow = check_allow(allow_override if allow_override is not None else allow_in, c, guard_mod)
    base.update(device_id=meta["device_id"][:40], name=_s(meta["device_name"], 80), allow=allow)
    if c.failed:
        # still hand back the row so the person can see what was built, but it is not ready
        try:
            base["csv"] = to_csv(meta, caps, pols if isinstance(pols, list) else [], cons if isinstance(cons, list) else [])
        except (TypeError, ValueError):
            base["csv"] = ""
        return base
    csv_text = to_csv(meta, caps, pols if isinstance(pols, list) else [], cons)
    if len(csv_text) > MAX_CSV:
        c.bad("the rulebook is larger than 64 KB")
        return base
    base["csv"] = csv_text
    if gen is not None:                                           # the team's own validator, as a second opinion
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "candidate.csv"
            p.write_text(csv_text, encoding="utf-8")
            errs = gen.validate_csv(p)
        for e in errs:
            c.bad("team validator: " + re.sub(r"^.*?candidate\.csv(:\d+)?:\s*", "", e))
        if not errs:
            c.ok("passes the team's rulebook validator")
    if guard_mod is not None:
        try:
            d = Path(baseline_dir or os.getenv("RULEBOOK_BASELINE_DIR") or REPO / "contracts")
            ev = guard_mod.evaluate(csv_text, allow, guard_mod.load_baseline(d))
            base["guard"] = {"verdict": ev["verdict"], "reasons": ev["reasons"][:8]}
        except Exception as exc:                                  # a comparison problem must never hide the rulebook
            base["guard"] = {"verdict": "unavailable", "reasons": [f"{type(exc).__name__}: {exc}"[:120]]}
    base["ok"] = not c.failed
    return base


# ----------------------------------------------------------------------------- storage

class RulebookStore:
    """The last few builds, kept so they can be downloaded again with the AI offline."""

    def __init__(self, path: str | Path | None = None, clock=time.time, keep: int = 10):
        self.path, self.clock, self.keep = (Path(path) if path else None), clock, keep
        self.lock = threading.Lock()
        self.items: list[dict] = []
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.items = [i for i in data if isinstance(i, dict) and isinstance(i.get("csv"), str)][-keep:]
            except (OSError, json.JSONDecodeError):
                self.items = []

    def add(self, result: dict, source: str) -> str:
        rid = hashlib.sha256((result.get("csv", "") + "\n".join(result.get("allow", []))).encode()).hexdigest()[:12]
        item = {"id": rid, "device_id": result["device_id"], "name": result["name"], "at": int(self.clock()), "source": _s(source, 30),
                "ok": result["ok"], "csv": result["csv"], "allow": result["allow"], "checks": result["checks"], "guard": result["guard"]}
        with self.lock:
            self.items = [i for i in self.items if i["id"] != rid] + [item]
            self.items = self.items[-self.keep:]
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.items), encoding="utf-8")
                os.replace(tmp, self.path)
        return rid

    def recent(self) -> list[dict]:
        with self.lock:
            return [{k: i[k] for k in ("id", "device_id", "name", "at", "source", "ok")} for i in reversed(self.items)]

    def get(self, rid: str) -> dict | None:
        with self.lock:
            return next((json.loads(json.dumps(i)) for i in self.items if i["id"] == rid), None)
