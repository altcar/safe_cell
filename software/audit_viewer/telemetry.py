"""Single-owner telemetry poller and cache for the console.

Only this component asks the MDP for readings. Everything else (the page, the
tool runner) reads the cache, so two callers never collide on "pull already
pending". A failing reading backs off instead of being hammered.

DISPLAY ONLY: nothing here decides safety. The MDP enforces; this shows.
"""

from __future__ import annotations

import time
from collections import deque

INTERLOCK_CM = 50
HISTORY = 90


def zone_state(distance: dict | None, guard: dict | None) -> dict:
    """Conservative, display-only reading of the zone. Missing or stale data is never 'clear'."""
    reasons = []
    d = distance or {}
    g = guard or {}
    if d.get("status") != "ok":
        reasons.append("distance reading unavailable or stale")
    elif d["value"] == 0:
        reasons.append("distance 0 = no echo (treated as unsafe)")
    elif d["value"] <= INTERLOCK_CM:
        return {"state": "OCCUPIED", "reasons": [f"distance {d['value']} cm <= {INTERLOCK_CM} cm"]}
    if g.get("status") == "ok" and g["value"] == 0:
        return {"state": "OCCUPIED", "reasons": ["guard door open"]}
    if g and g.get("status") != "ok":
        reasons.append("guard reading unavailable or stale")
    if reasons:
        return {"state": "UNKNOWN", "reasons": reasons}
    return {"state": "CLEAR", "reasons": [f"distance {d['value']} cm > {INTERLOCK_CM} cm, guard closed"]}


class Telemetry:
    def __init__(self, call, interval: float = 8.0, clock=time.time, device_refresh: float = 30.0):
        self.call, self.interval, self.clock, self.device_refresh = call, interval, clock, device_refresh
        self.devices: list[dict] = []
        self.readings: dict[str, dict] = {}     # "device.name" -> state
        self.history: dict[str, deque] = {}
        self._contracts: dict[str, list[str]] = {}
        self._devices_at = 0.0
        self.last_error: str | None = None

    # ---- device list and which readings each device has -------------------
    def refresh_devices(self) -> None:
        data = self.call("list_connected_devices", {})
        devices = data.get("devices", []) if isinstance(data, dict) else []
        out = []
        for d in devices:
            dev = d["device_id"]
            if dev not in self._contracts and d.get("capabilities_available"):
                c = self.call("get_device_contract", {"device_id": dev})
                caps = (c.get("contract") or {}).get("capabilities", []) if isinstance(c, dict) else []
                self._contracts[dev] = [x["name"] for x in caps if x.get("kind") == "telemetry"]
            out.append({"device_id": dev, "adapter": d.get("adapter"),
                        "contracted": bool(d.get("capabilities_available")),
                        "readings": self._contracts.get(dev, [])})
        self.devices = out
        self._devices_at = self.clock()
        for dev in list(self._contracts):          # forget devices that went away
            if dev not in {x["device_id"] for x in out}:
                del self._contracts[dev]

    # ---- one pass over everything that is due -------------------------------
    def poll_once(self) -> int:
        now = self.clock()
        try:
            if now - self._devices_at >= self.device_refresh or not self.devices:
                self.refresh_devices()
            self.last_error = None
        except Exception as exc:  # guard or station unreachable
            self.last_error = str(exc)[:160]
            return 0
        n = 0
        for d in self.devices:
            for name in d["readings"]:
                key = f"{d['device_id']}.{name}"
                st = self.readings.setdefault(key, {"device_id": d["device_id"], "name": name, "value": None,
                                                    "at": None, "fails": 0, "next_try": 0.0, "error": None})
                if now < st["next_try"]:
                    continue
                n += 1
                try:
                    r = self.call("pull_telemetry", {"device_id": d["device_id"], "telemetry": name})
                    ok = isinstance(r, dict) and r.get("status") == "ok" and isinstance(r.get("value"), (int, float))
                    err = None if ok else (r.get("error") if isinstance(r, dict) else str(r))
                except Exception as exc:
                    ok, err, r = False, str(exc)[:160], None
                if ok:
                    st.update(value=r["value"], at=now, fails=0, error=None, next_try=now + self.interval)
                    self.history.setdefault(key, deque(maxlen=HISTORY)).append((round(now, 1), r["value"]))
                else:
                    st["fails"] += 1
                    st["error"] = err
                    st["next_try"] = now + min(60.0, self.interval * (2 ** min(st["fails"], 3)))
        return n

    # ---- what the page gets -------------------------------------------------
    def snapshot(self) -> dict:
        now = self.clock()
        stale_after = self.interval * 3 + 5
        readings = {}
        for key, st in self.readings.items():
            age = None if st["at"] is None else round(now - st["at"], 1)
            if st["at"] is None:
                status = "error" if st["error"] else "waiting"
            elif age > stale_after:
                status = "stale"
            else:
                status = "ok"
            readings[key] = {"device_id": st["device_id"], "name": st["name"],
                             "value": st["value"], "age_s": age, "status": status,
                             "error": st["error"], "fails": st["fails"],
                             "history": list(self.history.get(key, []))}
        press = [v for k, v in readings.items() if k.endswith(".distance_cm")]
        guard = [v for k, v in readings.items() if k.endswith(".guard_closed")]
        # a reading that is stale or errored carries no value for the zone view
        zone = zone_state(self._usable(press[0]) if press else None, self._usable(guard[0]) if guard else None)
        return {"interval_s": self.interval, "interlock_cm": INTERLOCK_CM, "devices": self.devices,
                "readings": readings, "zone": zone, "error": self.last_error, "now": round(now, 1)}

    @staticmethod
    def _usable(r: dict) -> dict:
        if r["status"] == "ok" and r["value"] is not None:
            return {"status": "ok", "value": r["value"]}
        return {"status": r["status"]}
