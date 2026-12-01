"""Scenario safety profiles for the dashboard.

A profile says how the dashboard should HIGHLIGHT the four sensors for a given scenario (a worker loading the
conveyor, a visitor tour, a hot afternoon...). It can come from a preset, from the user, or from Claude's chat reply.

SAFETY RULE: a profile may TIGHTEN but never LOOSEN. Every value is clamped here, in code, whatever its source,
so that nothing is ever less strict than the DEFAULT settings:
  * distance_cm  danger distance >= 50 cm (the MDP's own interlock); warning distance >= 75 cm
  * guard_closed the guard door must stay closed; this cannot be relaxed
  * temp_c       warning <= 35 C, danger <= 45 C (the conveyor board itself shuts off at 50 C)
  * humidity_pct the warning range may be narrowed but never widened beyond 30 to 70 %
A profile only changes what the dashboard shows. It does not touch the MDP's signed limits or rules.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from pathlib import Path

DISTANCE_FLOOR_CM = 50.0       # the MDP interlock: distance_cm <= 50 stops the machines
WARN_FLOOR_CM = 75.0           # the default warning distance: never warn LATER than this
TEMP_WARN_CEILING_C = 35.0     # the default warning temperature: never warn LATER than this
TEMP_DANGER_CEILING_C = 45.0   # the default danger temperature
DISTANCE_MAX_DANGER = 300.0
DISTANCE_MAX_WARN = 400.0
HUM_LOW, HUM_HIGH = 30.0, 70.0  # the default humidity range: it can be narrowed, never widened
SENSORS = ("distance_cm", "guard_closed", "temp_c", "humidity_pct")
LEVEL_RANK = {"ok": 0, "warn": 1, "unknown": 2, "danger": 3}      # unknown outranks warn: a missing reading may hide danger
BLOCK_RE = re.compile(r"```\s*safety[-_ ]profile\s*\n(.*?)\n\s*```", re.DOTALL | re.IGNORECASE)
MAX_BLOCK = 6000
LIBRARY_MAX = 20
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _default() -> dict:
    return {
        "name": "Default",
        "summary": "Standard settings for the press and conveyor cell.",
        "sensors": {
            "distance_cm": {"danger_below": 50.0, "warn_below": 75.0,
                            "why": "Within 50 cm of the light curtain the MDP stops the press and the conveyor."},
            "guard_closed": {"required": 1, "why": "The guard door must be closed while the machines can move."},
            "temp_c": {"warn_above": 35.0, "danger_above": 45.0,
                       "why": "Hot air tires people and heats the drive. The conveyor board shuts itself off at 50 C."},
            "humidity_pct": {"warn_below": 30.0, "warn_above": 70.0,
                             "why": "Very dry or very damp air can disturb the sensors."},
        },
    }


DEFAULT = _default()


def _preset(name, summary, warn_cm, warn_t, danger_t, hum, why_distance, why_temp):
    p = _default()
    p["name"], p["summary"] = name, summary
    s = p["sensors"]
    s["distance_cm"].update(warn_below=float(warn_cm), why=why_distance)
    s["temp_c"].update(warn_above=float(warn_t), danger_above=float(danger_t), why=why_temp)
    s["humidity_pct"].update(warn_below=float(hum[0]), warn_above=float(hum[1]))
    return p


PRESETS = {
    "day_shift": _preset("Day shift: operator loads the conveyor",
                         "A trained operator works within arm's reach of the press all shift.",
                         80, 32, 40, (30, 70),
                         "Warn early at 80 cm so the operator is reminded before reaching the 50 cm stop.",
                         "A person standing at a machine for hours should not be asked to work above about 32 C."),
    "maintenance": _preset("Maintenance walk-by",
                           "A technician moves around the cell; keep a wide early-warning band.",
                           120, 30, 38, (30, 65),
                           "People move unpredictably during maintenance, so warn from 120 cm.",
                           "Maintenance often means awkward positions: warn from 30 C."),
    "visitors": _preset("Visitor tour near the cell",
                        "Untrained visitors stand near the cell. Be as cautious as the rules allow.",
                        150, 30, 38, (30, 70),
                        "Visitors do not know where the danger zone starts: warn from 150 cm.",
                        "Visitors tire and overheat faster: warn from 30 C."),
    "hot_day": _preset("Hot summer afternoon",
                       "High temperature in the hall: watch heat and the drive closely.",
                       90, 30, 42, (35, 70),
                       "Heat slows reactions, so warn a little earlier at 90 cm.",
                       "Warn from 30 C and treat 42 C as the danger line (the board itself stops at 50 C)."),
}


# ----------------------------------------------------------------------------- validation

def _num(v, lo=-1e9, hi=1e9):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _text(v, cap: int) -> str:
    if not isinstance(v, str):
        return ""
    return re.sub(r"\s+", " ", CONTROL.sub(" ", v)).strip()[:cap]


def sanitize(raw: object) -> tuple[dict, list[str]]:
    """Any input -> (a SAFE profile, notes about what was changed or ignored). Never raises, never loosens."""
    notes: list[str] = []
    out = json.loads(json.dumps(DEFAULT))                      # start from the default, overlay what is valid
    if not isinstance(raw, dict):
        return out, ["not a profile object: the default settings were kept"]
    name = _text(raw.get("name"), 60)
    out["name"] = name or "Custom scenario"
    out["summary"] = _text(raw.get("summary"), 300)
    unknown = sorted(set(raw) - {"name", "summary", "sensors"})
    if unknown:
        notes.append("ignored unknown field(s): " + ", ".join(_text(str(u), 30) for u in unknown[:5]))
    sens = raw.get("sensors") if isinstance(raw.get("sensors"), dict) else {}
    for extra in sorted(set(sens) - set(SENSORS)):
        notes.append(f"ignored '{_text(str(extra), 30)}': only these sensors exist: " + ", ".join(SENSORS))
    for s in SENSORS:
        if s not in sens or not isinstance(sens[s], dict):
            notes.append(f"{s}: not provided, default kept")

    d = sens.get("distance_cm") if isinstance(sens.get("distance_cm"), dict) else {}
    danger = _num(d.get("danger_below"))
    warn = _num(d.get("warn_below"))
    cur = out["sensors"]["distance_cm"]
    if danger is not None:
        if danger < DISTANCE_FLOOR_CM:
            notes.append(f"distance_cm: danger distance {danger:g} cm is below the {DISTANCE_FLOOR_CM:g} cm the MDP enforces; kept at {DISTANCE_FLOOR_CM:g} cm")
            danger = DISTANCE_FLOOR_CM
        cur["danger_below"] = round(min(danger, DISTANCE_MAX_DANGER), 1)
    elif "danger_below" in d:
        notes.append("distance_cm: danger distance was not a number, default kept")
    floor = max(WARN_FLOOR_CM, cur["danger_below"])
    if warn is not None:
        if warn < floor:
            notes.append(f"distance_cm: warning distance {warn:g} cm is closer than the {floor:g} cm the default warns at; kept at {floor:g} cm")
        cur["warn_below"] = round(min(max(warn, floor), DISTANCE_MAX_WARN), 1)
    elif "warn_below" in d:
        notes.append("distance_cm: warning distance was not a number, default kept")
    cur["warn_below"] = max(cur["warn_below"], floor)
    cur["why"] = _text(d.get("why"), 300) or cur["why"]

    g = sens.get("guard_closed") if isinstance(sens.get("guard_closed"), dict) else {}
    if "required" in g and g.get("required") not in (1, True):
        notes.append("guard_closed: the guard door must stay closed; this cannot be relaxed")
    out["sensors"]["guard_closed"]["why"] = _text(g.get("why"), 300) or out["sensors"]["guard_closed"]["why"]

    t = sens.get("temp_c") if isinstance(sens.get("temp_c"), dict) else {}
    cur = out["sensors"]["temp_c"]
    td, tw = _num(t.get("danger_above")), _num(t.get("warn_above"))
    if td is not None:
        if td > TEMP_DANGER_CEILING_C:
            notes.append(f"temp_c: danger temperature {td:g} C is hotter than the {TEMP_DANGER_CEILING_C:g} C the default allows (the board itself stops at 50 C); kept at {TEMP_DANGER_CEILING_C:g} C")
        cur["danger_above"] = round(min(max(td, 10.0), TEMP_DANGER_CEILING_C), 1)
    elif "danger_above" in t:
        notes.append("temp_c: danger temperature was not a number, default kept")
    if tw is not None:
        if tw > TEMP_WARN_CEILING_C:
            notes.append(f"temp_c: warning temperature {tw:g} C is hotter than the {TEMP_WARN_CEILING_C:g} C the default warns at; kept at {TEMP_WARN_CEILING_C:g} C")
        cur["warn_above"] = round(min(max(tw, 0.0), TEMP_WARN_CEILING_C, cur["danger_above"]), 1)
    elif "warn_above" in t:
        notes.append("temp_c: warning temperature was not a number, default kept")
    cur["warn_above"] = min(cur["warn_above"], TEMP_WARN_CEILING_C, cur["danger_above"])
    cur["why"] = _text(t.get("why"), 300) or cur["why"]

    h = sens.get("humidity_pct") if isinstance(sens.get("humidity_pct"), dict) else {}
    cur = out["sensors"]["humidity_pct"]
    hl, hh = _num(h.get("warn_below")), _num(h.get("warn_above"))
    if hl is not None and hh is not None and hl < hh:
        lo, hi = max(hl, HUM_LOW), min(hh, HUM_HIGH)
        if lo < hi:
            if (lo, hi) != (hl, hh):
                notes.append(f"humidity_pct: the range can only be narrowed, never widened beyond {HUM_LOW:g} to {HUM_HIGH:g}%; used {lo:g} to {hi:g}%")
            cur["warn_below"], cur["warn_above"] = round(lo, 1), round(hi, 1)
        else:
            notes.append("humidity_pct: the range does not overlap 30 to 70%, default kept")
    elif "warn_below" in h or "warn_above" in h:
        notes.append("humidity_pct: the range was not valid (need low < high), default kept")
    cur["why"] = _text(h.get("why"), 300) or cur["why"]
    return out, notes


def extract_from_text(text: object) -> tuple[object | None, str | None]:
    """Find the ```safety-profile block in a reply. Returns (raw object or None, problem or None)."""
    if not isinstance(text, str):
        return None, None
    m = BLOCK_RE.search(text)
    if not m:
        return None, None
    body = m.group(1)
    if len(body) > MAX_BLOCK:
        return None, "the profile block is too long to accept"
    try:
        return json.loads(body), None
    except json.JSONDecodeError:
        return None, "the profile block is not valid JSON"


ASK_PROMPT = """I run a factory cell with exactly four sensors: distance_cm (distance to the press), guard_closed (guard door, 1 = closed), temp_c and humidity_pct. Below I describe a work scenario. Reply with a short explanation of your reasoning, then ONE block in exactly this form (valid JSON, only these keys):

```safety-profile
{"name":"short title","summary":"one sentence",
 "sensors":{
  "distance_cm":{"danger_below":50,"warn_below":80,"why":"..."},
  "guard_closed":{"required":1,"why":"..."},
  "temp_c":{"warn_above":32,"danger_above":40,"why":"..."},
  "humidity_pct":{"warn_below":30,"warn_above":70,"why":"..."}}}
```

Rules: a profile may only be STRICTER than the defaults. distance danger_below at least 50 and warn_below at least 75; guard_closed required must stay 1; temp warn_above at most 35 and danger_above at most 45; humidity range only narrowed inside 30 to 70. Anything looser is corrected automatically. The profile only changes what a dashboard highlights, and a person decides whether to apply it.

My scenario: """


def profile_hash(p: dict) -> str:
    return hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()[:12]


# ----------------------------------------------------------------------------- evaluation against live readings

def pick(readings: dict, sensor: str) -> dict | None:
    for key, r in readings.items():
        if key.endswith("." + sensor):
            return r
    return None


def evaluate(profile: dict, readings: dict) -> dict:
    """Per-sensor level (ok | warn | danger | unknown) for the live readings. Missing or stale is never 'ok'."""
    sens = profile["sensors"]
    out: dict[str, dict] = {}

    def put(name, level, value, reason):
        out[name] = {"level": level, "value": value, "reason": reason}

    def usable(name):
        r = pick(readings, name)
        if not r:
            return None, "no such sensor connected"
        if r.get("status") != "ok" or r.get("value") is None:
            return None, f"reading is {r.get('status', 'missing')}"
        return r["value"], ""

    v, why = usable("distance_cm")
    c = sens["distance_cm"]
    if v is None:
        put("distance_cm", "unknown", None, why)
    elif v == 0:
        put("distance_cm", "unknown", 0, "0 means the sensor got no echo")
    elif v <= c["danger_below"]:
        put("distance_cm", "danger", v, f"{v:g} cm is within the {c['danger_below']:g} cm danger distance")
    elif v <= c["warn_below"]:
        put("distance_cm", "warn", v, f"{v:g} cm is within the {c['warn_below']:g} cm warning distance")
    else:
        put("distance_cm", "ok", v, f"{v:g} cm is clear of the {c['warn_below']:g} cm warning distance")

    v, why = usable("guard_closed")
    if v is None:
        put("guard_closed", "unknown", None, why)
    elif v == sens["guard_closed"]["required"]:
        put("guard_closed", "ok", v, "guard door is closed")
    else:
        put("guard_closed", "danger", v, "guard door is open")

    v, why = usable("temp_c")
    c = sens["temp_c"]
    if v is None:
        put("temp_c", "unknown", None, why)
    elif v >= c["danger_above"]:
        put("temp_c", "danger", v, f"{v:g} C is at or above the {c['danger_above']:g} C danger temperature")
    elif v >= c["warn_above"]:
        put("temp_c", "warn", v, f"{v:g} C is at or above the {c['warn_above']:g} C warning temperature")
    else:
        put("temp_c", "ok", v, f"{v:g} C is below the {c['warn_above']:g} C warning temperature")

    v, why = usable("humidity_pct")
    c = sens["humidity_pct"]
    if v is None:
        put("humidity_pct", "unknown", None, why)
    elif v < c["warn_below"] or v > c["warn_above"]:
        put("humidity_pct", "warn", v, f"{v:g}% is outside {c['warn_below']:g} to {c['warn_above']:g}%")
    else:
        put("humidity_pct", "ok", v, f"{v:g}% is within {c['warn_below']:g} to {c['warn_above']:g}%")

    overall = max((x["level"] for x in out.values()), key=lambda l: LEVEL_RANK[l])
    return {"overall": overall, "sensors": out}


# ----------------------------------------------------------------------------- storage

class ProfileStore:
    """The active profile plus a short history. Saved to a JSON file so it survives restarts (path=None: memory only)."""

    def __init__(self, path: str | Path | None = None, clock=time.time):
        self.path = Path(path) if path else None
        self.clock = clock
        self.lock = threading.Lock()
        self._active: dict | None = None
        self._history: list[dict] = []
        self._library: list[dict] = []        # profiles the AI produced, kept so they can be reused with the AI offline
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            clean, _ = sanitize(data.get("active"))               # never trust the file either
            self._active = clean if isinstance(data.get("active"), dict) else None
            self._history = [h for h in data.get("history", []) if isinstance(h, dict)][-20:]
            for item in data.get("library", [])[:LIBRARY_MAX]:
                if isinstance(item, dict) and isinstance(item.get("profile"), dict):
                    clean, _ = sanitize(item["profile"])
                    self._library.append({"id": profile_hash(clean), "name": clean["name"], "source": _text(item.get("source"), 40),
                                          "at": int(item.get("at", 0)) if isinstance(item.get("at"), (int, float)) else 0, "profile": clean})
        except (OSError, json.JSONDecodeError, AttributeError):
            self._active, self._history = None, []

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"active": self._active, "history": self._history, "library": self._library}, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def active(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self._active or DEFAULT))

    def is_default(self) -> bool:
        with self.lock:
            return self._active is None

    def history(self) -> list[dict]:
        with self.lock:
            return list(self._history)

    def apply(self, raw: object, source: str) -> tuple[dict, list[str]]:
        clean, notes = sanitize(raw)                             # clamped again at the last moment, whatever the caller did
        with self.lock:
            self._active = clean
            self._history.append({"at": int(self.clock()), "name": clean["name"], "source": _text(source, 40),
                                  "hash": profile_hash(clean), "clamped": len(notes)})
            self._history = self._history[-20:]
            self._save()
        return clean, notes

    def remember(self, clean: dict, source: str) -> str:
        """Keep an AI-made profile (already sanitised) so it can be applied later without the AI."""
        pid = profile_hash(clean)
        with self.lock:
            self._library = [i for i in self._library if i["id"] != pid]
            self._library.append({"id": pid, "name": clean["name"], "source": _text(source, 40), "at": int(self.clock()), "profile": clean})
            self._library = self._library[-LIBRARY_MAX:]
            self._save()
        return pid

    def library(self) -> list[dict]:
        with self.lock:
            return [{k: i[k] for k in ("id", "name", "source", "at")} for i in reversed(self._library)]

    def from_library(self, pid: str) -> dict | None:
        with self.lock:
            for i in self._library:
                if i["id"] == pid:
                    return json.loads(json.dumps(i["profile"]))
        return None

    def reset(self) -> None:
        with self.lock:
            self._active = None
            self._history.append({"at": int(self.clock()), "name": "Default", "source": "reset", "hash": profile_hash(DEFAULT), "clamped": 0})
            self._history = self._history[-20:]
            self._save()


def scenario_view(store: ProfileStore, readings: dict) -> dict:
    prof = store.active()
    return {"profile": prof, "is_default": store.is_default(), "evaluation": evaluate(prof, readings),
            "presets": [{"id": k, "name": v["name"]} for k, v in PRESETS.items()], "history": store.history()[-5:],
            "library": store.library()}
