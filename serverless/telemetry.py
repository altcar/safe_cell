"""Telemetry store with freshness tracking (MDP checks age, not truth)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

STALE_AFTER_S = 3.0

@dataclass
class Reading:
    device_id: str
    name: str
    value: Any
    ts: float = field(default_factory=time.time)

    @property
    def age(self) -> float:
        return time.time() - self.ts

    @property
    def stale(self) -> bool:
        return self.age > STALE_AFTER_S

class TelemetryStore:
    def __init__(self):
        self._readings: dict[tuple[str, str], Reading] = {}

    def push(self, device_id: str, name: str, value: Any) -> Reading:
        r = Reading(device_id=device_id, name=name, value=value)
        self._readings[(device_id, name)] = r
        return r

    def get(self, device_id: str, name: str) -> Reading | None:
        return self._readings.get((device_id, name))

    def status(self, device_id: str, name: str) -> str:
        r = self.get(device_id, name)
        if r is None:
            return "MISSING"
        if r.stale:
            return "STALE"
        return "OK"

    def all_for(self, device_id: str) -> dict[str, Reading]:
        return {k[1]: v for k, v in self._readings.items() if k[0] == device_id}
