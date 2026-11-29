"""Status light, buzzer and press request, driven by the scenario level (ok / warn / danger / unknown).

What it does
  * shows the level on the andon tower (green / yellow / red) and the UNO's run lamp
  * beeps once when the level CHANGES, and repeatedly while a level asks for it (danger: every 2 s by default)
  * offers "press to 90 degrees" to a PERSON only while the level is ok (the MDP still needs a station passkey)

What it never does
  * stop, start or move anything. The MDP rules are the protection; these are indicators.
  * go beyond the guard: it holds its own key, and the guard lets that key drive only lights, buzzer and run lamp.

Everything is settings: software/config/signals.json (hot reloaded, validated here, bad edits keep the last good settings).
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RANK = {"ok": 0, "warn": 1, "unknown": 2, "danger": 3}
LIGHT_CMD = {"green": "conveyor_line.ble.andon_green", "yellow": "conveyor_line.ble.andon_yellow", "red": "conveyor_line.ble.andon_red"}
LED_CMD = {"on": "press_cell.usb_serial.run_led_on", "off": "press_cell.usb_serial.run_led_off"}
BEEP_CMD = "press_cell.usb_serial.alarm_beep"
PRESS_CMD = "press_cell.usb_serial.press_set"
# A level may never be shown MORE calmly than this, whatever the file says (same idea as the scenario rules).
LIGHTS_ALLOWED = {"ok": ("green", "yellow", "red", "none"), "warn": ("yellow", "red"), "unknown": ("yellow", "red"), "danger": ("red",)}
MODES = ("live", "dry_run", "off")

DEFAULT = {
    "mode": "live",
    "levels": {
        "ok":      {"light": "green",  "press_led": "on",  "beep_every_s": 0, "beep_ms": 150, "change_beep_ms": 100},
        "warn":    {"light": "yellow", "press_led": "off", "beep_every_s": 0, "beep_ms": 150, "change_beep_ms": 250},
        "danger":  {"light": "red",    "press_led": "off", "beep_every_s": 2, "beep_ms": 300, "change_beep_ms": 500},
        "unknown": {"light": "red",    "press_led": "off", "beep_every_s": 0, "beep_ms": 150, "change_beep_ms": 0},
    },
    "calm_s": 5,
    "refresh_s": 60,
    "retry_s": 10,
    "press": {"enabled": True, "angle": 90},
}


# ----------------------------------------------------------------------------- config

def _int(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return int(min(max(v, lo), hi))


def validate_config(raw: object) -> tuple[dict, list[str]]:
    """Any input -> (usable settings, notes about what was fixed or ignored). Never raises."""
    cfg, notes = copy.deepcopy(DEFAULT), []
    if not isinstance(raw, dict):
        return cfg, ["settings file is not a JSON object: built-in defaults used"]
    for k in sorted(k for k in raw if not str(k).startswith("_") and k not in ("mode", "levels", "calm_s", "refresh_s", "retry_s", "press")):
        notes.append(f"ignored unknown setting '{str(k)[:30]}'")
    if "mode" in raw:
        if raw["mode"] in MODES:
            cfg["mode"] = raw["mode"]
        else:
            notes.append(f"mode must be one of {', '.join(MODES)}; kept '{cfg['mode']}'")
    for key, lo, hi in (("calm_s", 0, 120), ("refresh_s", 15, 600), ("retry_s", 5, 120)):
        if key in raw:
            v = _int(raw[key], lo, hi)
            if v is None or v != raw[key]:
                notes.append(f"{key}: use a whole number from {lo} to {hi}" + ("" if v is None else f"; used {v}"))
            if v is not None:
                cfg[key] = v
    levels = raw.get("levels") if isinstance(raw.get("levels"), dict) else {}
    for name in cfg["levels"]:
        src = levels.get(name)
        if not isinstance(src, dict):
            continue
        dst = cfg["levels"][name]
        if "light" in src:
            if src["light"] in LIGHTS_ALLOWED[name]:
                dst["light"] = src["light"]
            else:
                notes.append(f"levels.{name}.light must be one of {', '.join(LIGHTS_ALLOWED[name])}; kept '{dst['light']}'")
        if "press_led" in src:
            if src["press_led"] in ("on", "off", "none"):
                dst["press_led"] = src["press_led"]
            else:
                notes.append(f"levels.{name}.press_led must be on, off or none; kept '{dst['press_led']}'")
        if "beep_every_s" in src:
            raw_v = src["beep_every_s"]
            v = 2 if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool) and 0 < raw_v < 2 else _int(raw_v, 0, 3600)
            if v is None:
                notes.append(f"levels.{name}.beep_every_s must be a number; kept {dst['beep_every_s']}")
            elif v == 0:
                dst["beep_every_s"] = 0
            else:
                if v < 2:
                    notes.append(f"levels.{name}.beep_every_s: not faster than every 2 s; used 2")
                dst["beep_every_s"] = max(v, 2)
        for key, lo in (("beep_ms", 1), ("change_beep_ms", 0)):
            if key in src:
                v = _int(src[key], lo, 500)
                if v is None or v != src[key]:
                    notes.append(f"levels.{name}.{key}: whole number from {lo} to 500" + ("" if v is None else f"; used {v}"))
                if v is not None:
                    dst[key] = v
    p = raw.get("press")
    if isinstance(p, dict):
        if "enabled" in p:
            if isinstance(p["enabled"], bool):
                cfg["press"]["enabled"] = p["enabled"]
            else:
                notes.append("press.enabled must be true or false")
        if "angle" in p:
            v = _int(p["angle"], 0, 120)
            if v is None or v != p["angle"]:
                notes.append("press.angle: whole number from 0 to 120 (the contract's own range)" + ("" if v is None else f"; used {v}"))
            if v is not None:
                cfg["press"]["angle"] = v
    return cfg, notes


# ----------------------------------------------------------------------------- decisions

class Signaler:
    """Pure decision logic (no I/O): feed it the level every second, it returns the commands to send."""

    def __init__(self, cfg: dict | None = None, clock=time.time):
        self.cfg = cfg or copy.deepcopy(DEFAULT)
        self.clock = clock
        self.lock = threading.Lock()
        self.shown: str | None = None      # what the lights currently say
        self.raw: str | None = None        # what the sensors say right now
        self.changed_at: float | None = None
        self._cand: str | None = None
        self._cand_since = 0.0
        self._next_beep: float | None = None
        self._slots = {"light": self._slot(), "press_led": self._slot()}
        self.log: deque = deque(maxlen=12)
        self.beeps = 0
        self.notes: list[str] = []
        self.config_error: str | None = None
        self._changes: list[tuple] = []

    @staticmethod
    def _slot():
        return {"confirmed": None, "want": None, "last_try": 0.0, "last_ok": 0.0, "failed": False, "inflight": False}

    def set_config(self, cfg: dict, notes: list[str], error: str | None = None) -> None:
        with self.lock:
            self.cfg, self.notes, self.config_error = cfg, notes, error
            for s in self._slots.values():      # new settings: make sure the hardware matches them
                s["confirmed"] = None

    def tick(self, level: str, now: float | None = None) -> list[dict]:
        now = self.clock() if now is None else now
        level = level if level in RANK else "unknown"
        cmds: list[dict] = []
        with self.lock:
            cfg = self.cfg
            self.raw = level
            if cfg["mode"] == "off":
                return []
            changed = None
            if self.shown is None:
                self.shown, changed = level, (None, level)
                self._next_beep = now if cfg["levels"][level]["beep_every_s"] else None
            elif level == self.shown:
                self._cand = None
            elif RANK[level] > RANK[self.shown]:                  # worse: show it at once
                changed, self.shown, self._cand = (self.shown, level), level, None
            else:                                                 # better: only after it has stayed better for calm_s
                if self._cand != level:
                    self._cand, self._cand_since = level, now
                if now - self._cand_since >= cfg["calm_s"]:
                    changed, self.shown, self._cand = (self.shown, level), level, None
            lv = cfg["levels"][self.shown]
            if changed:
                self.changed_at = now
                self._changes.append((*changed, now))
                if changed[0] is not None:
                    if lv["change_beep_ms"] > 0:
                        cmds.append({"kind": "beep", "invocation": f"{BEEP_CMD}:{lv['change_beep_ms']}", "why": f"status changed to {self.shown}"})
                        self._next_beep = now + lv["beep_every_s"] if lv["beep_every_s"] else None
                    else:
                        self._next_beep = now if lv["beep_every_s"] else None
                    if lv["beep_every_s"] == 0:
                        self._next_beep = None
            if lv["beep_every_s"] and self._next_beep is not None and now >= self._next_beep:
                cmds.append({"kind": "beep", "invocation": f"{BEEP_CMD}:{lv['beep_ms']}", "why": f"{self.shown}: every {lv['beep_every_s']} s"})
                self._next_beep = now + lv["beep_every_s"]
            for kind, want_inv in (("light", LIGHT_CMD.get(lv["light"])), ("press_led", LED_CMD.get(lv["press_led"]))):
                if want_inv is None:
                    continue
                s = self._slots[kind]
                s["want"] = want_inv
                due = s["confirmed"] != want_inv or now - s["last_ok"] >= cfg["refresh_s"]
                waited = now - s["last_try"] >= (cfg["retry_s"] if s["failed"] else 0)
                if due and waited and not s["inflight"]:
                    s["inflight"], s["last_try"] = True, now
                    cmds.append({"kind": kind, "invocation": want_inv, "why": f"{self.shown}"})
        return cmds

    def record(self, cmd: dict, ok: bool, detail: str, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        with self.lock:
            if cmd["kind"] in self._slots:
                s = self._slots[cmd["kind"]]
                s["inflight"], s["failed"] = False, not ok
                if ok:
                    s["confirmed"], s["last_ok"] = cmd["invocation"], now
            elif cmd["kind"] == "beep" and ok:
                self.beeps += 1
            self.log.append({"at": int(now), "kind": cmd["kind"], "command": cmd["invocation"].split(".")[-1], "ok": ok, "detail": str(detail)[:120]})

    def pop_changes(self) -> list[tuple]:
        with self.lock:
            out, self._changes = self._changes, []
        return out

    # -- the press request (a person's click, never automatic)
    def press_gate(self, invocation: str) -> tuple[bool, str]:
        with self.lock:
            p = self.cfg["press"]
            if not p["enabled"]:
                return False, "the press request is switched off in the settings"
            if self.cfg["mode"] == "off":
                return False, "the status signals are switched off, so safety cannot be confirmed"
            if invocation != f"{PRESS_CMD}:{p['angle']}":
                return False, f"only press_set:{p['angle']} is allowed (see press.angle in the settings)"
            if self.shown != "ok" or self.raw != "ok":
                return False, f"the cell is not in the safe state (shows {self.shown or 'nothing yet'})"
            return True, ""

    def status(self) -> dict:
        with self.lock:
            cfg, lv = self.cfg, self.cfg["levels"].get(self.shown or "", None)
            ok_now = self.cfg["press"]["enabled"] and cfg["mode"] != "off" and self.shown == "ok" and self.raw == "ok"
            return {
                "mode": cfg["mode"], "level": self.shown, "sensors_say": self.raw, "since": None if self.changed_at is None else int(self.changed_at),
                "light": None if lv is None else lv["light"], "light_confirmed": self._slots["light"]["confirmed"] is not None
                and self._slots["light"]["confirmed"] == LIGHT_CMD.get(lv["light"] if lv else ""),
                "lamp": None if lv is None else lv["press_led"],
                "beeping": bool(lv and lv["beep_every_s"]), "beep_every_s": 0 if lv is None else lv["beep_every_s"], "beeps_sent": self.beeps,
                "press": {"enabled": cfg["press"]["enabled"], "angle": cfg["press"]["angle"], "available": bool(ok_now),
                          "invocation": f"{PRESS_CMD}:{cfg['press']['angle']}"},
                "calm_s": cfg["calm_s"], "improving_to": self._cand, "log": list(self.log)[-6:],
                "settings_notes": self.notes[:6], "settings_error": self.config_error,
            }


# ----------------------------------------------------------------------------- the loop

class SignalRunner:
    """Once a second: read the level, ask the Signaler, send what it says (lights and buzzer on separate workers
    so a slow Bluetooth command can never delay a beep)."""

    def __init__(self, signaler: Signaler, get_level, send, note=lambda *a, **k: None, config_path: str | Path | None = None,
                 clock=time.time, interval: float = 1.0):
        self.s, self.get_level, self.send, self.note = signaler, get_level, send, note
        self.path = Path(config_path) if config_path else None
        self.clock, self.interval = clock, interval
        self._mtime: float | None = None
        self._ble = ThreadPoolExecutor(max_workers=1, thread_name_prefix="signal-ble")
        self._serial = ThreadPoolExecutor(max_workers=1, thread_name_prefix="signal-serial")
        self._beep_busy = threading.Event()
        self._stop = threading.Event()
        self.reload_config(first=True)

    def reload_config(self, first: bool = False) -> None:
        if not self.path:
            return
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            if first:
                self.s.set_config(copy.deepcopy(DEFAULT), ["no settings file found: built-in defaults used"])
            return
        if mtime == self._mtime:
            return
        self._mtime = mtime
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            if first:
                self.s.set_config(copy.deepcopy(DEFAULT), [], f"settings file unreadable ({exc}): built-in defaults used")
            else:
                with self.s.lock:
                    self.s.config_error = f"settings file unreadable ({exc}): keeping the last good settings"
            self.note("signal", "config_error", str(exc)[:120], {})
            return
        cfg, notes = validate_config(raw)
        self.s.set_config(cfg, notes, None)
        self.note("signal", "config", f"settings loaded (mode {cfg['mode']})" + (f", {len(notes)} fixed" if notes else ""), {"fixed": len(notes)})

    def _execute(self, cmd: dict) -> None:
        try:
            ok, detail = self.send(cmd["invocation"])
        except Exception as exc:    # never let one failed command stop the loop
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        self.s.record(cmd, ok, detail)
        if cmd["kind"] == "beep":
            self._beep_busy.clear()

    def run_once(self) -> None:
        self.reload_config()
        try:
            level = self.get_level()
        except Exception:
            level = "unknown"
        cmds = self.s.tick(level)
        for old, new, _ in self.s.pop_changes():
            self.note("signal", "level", f"{old or 'start'} -> {new}", {"from": old, "to": new})
        for cmd in cmds:
            if self.s.cfg["mode"] == "dry_run":
                self.s.record(cmd, True, "dry run: not sent")
                continue
            if cmd["kind"] == "beep":
                if self._beep_busy.is_set():              # the previous beep is still going: never queue them up
                    continue
                self._beep_busy.set()
            pool = self._ble if cmd["kind"] == "light" else self._serial
            pool.submit(self._execute, cmd)

    def start(self) -> threading.Thread:
        def loop():
            while not self._stop.is_set():
                try:
                    self.run_once()
                except Exception:
                    pass
                self._stop.wait(self.interval)
        t = threading.Thread(target=loop, name="signal-loop", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()
        self._ble.shutdown(wait=False, cancel_futures=True)
        self._serial.shutdown(wait=False, cancel_futures=True)


def make_guard_sender(guard_http):
    """send(invocation) -> (ok, detail) through the guard's /actuate with the signaler's own key."""
    def send(invocation: str):
        code, data = guard_http("POST", "/actuate", {"invocation": invocation})
        data = data if isinstance(data, dict) else {}
        if code == 200 and data.get("outcome") == "acknowledged":
            return True, "acknowledged"
        return False, str(data.get("reason") or data.get("error") or data.get("outcome") or f"HTTP {code}")[:120]
    return send
