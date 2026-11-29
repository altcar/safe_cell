"""Chat helpers for the console: turn a model reply into SAFE, checkable proposals.

The model can only SUGGEST a command, as a line `PROPOSE: <device>.<adapter>.<interface>[:arg]`.
Each suggestion is checked here against the guard's own allowed list (the same list the
Send button uses). Anything not on the list is dropped, so the page never shows a button
for it. Nothing here sends anything: a human still has to dry-run and confirm.
"""

from __future__ import annotations

import re

LINE_RE = re.compile(r"^\s*PROPOSE:\s*(\S+)\s*$", re.IGNORECASE)
INVOCATION_RE = re.compile(r"[A-Za-z0-9_]{1,40}\.[a-z_]{1,16}\.[A-Za-z0-9_]{1,40}(:[0-9]{1,4})?")
MAX_PROPOSALS = 5
MAX_REPLY = 6000


def _allowed(inv: str, catalog: list[dict]) -> dict | None:
    head, sep, arg = inv.partition(":")
    for item in catalog:
        if item.get("invocation") != head:
            continue
        rule = item.get("arg")
        if rule is None:
            return item if not sep else None
        if not sep or not re.fullmatch(r"[0-9]{1,4}", arg):
            return None
        return item if rule["min"] <= int(arg) <= rule["max"] else None
    return None


def proposals_from_text(text: object, catalog: list[dict]) -> list[dict]:
    """[{"invocation", "label"}] for each PROPOSE line that is on the allowed list (max 5, no duplicates)."""
    if not isinstance(text, str):
        return []
    out, seen = [], set()
    for line in text.splitlines():
        m = LINE_RE.match(line)
        if not m:
            continue
        inv = m.group(1)
        if not INVOCATION_RE.fullmatch(inv) or inv in seen:
            continue
        item = _allowed(inv, catalog)
        if item is None:
            continue
        seen.add(inv)
        out.append({"invocation": inv, "label": item.get("label", inv)})
        if len(out) >= MAX_PROPOSALS:
            break
    return out


def clean_reply(text: object) -> str:
    return text[:MAX_REPLY] if isinstance(text, str) else ""
