"""Adapter allow-list: adapter=address entries submitted with a rulebook."""
from __future__ import annotations

import re

VALID_ADAPTERS = {"usb_serial", "ble", "wifi", "mqtt"}
LINE_RE = re.compile(r"^(usb_serial|ble|wifi|mqtt)=(.+)$")

class AllowList:
    def __init__(self):
        self.entries: dict[str, set[str]] = {a: set() for a in VALID_ADAPTERS}

    def add(self, adapter: str, address: str) -> None:
        if adapter not in VALID_ADAPTERS:
            raise ValueError(f"unknown adapter {adapter!r}")
        if not address:
            raise ValueError("address required")
        self.entries.setdefault(adapter, set()).add(address)

    def parse_lines(self, lines: list[str] | str) -> None:
        if isinstance(lines, str):
            lines = lines.splitlines()
        for line in lines:
            line = line.strip()
            if not line:
                continue
            m = LINE_RE.match(line)
            if not m:
                raise ValueError(f"bad allow-list line: {line!r}")
            self.add(m.group(1), m.group(2))

    def is_allowed(self, adapter: str, address: str) -> bool:
        return address in self.entries.get(adapter, set())

    def to_dict(self) -> dict:
        return {k: sorted(v) for k, v in self.entries.items() if v}
