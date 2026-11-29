"""Fixed list of commands the console may send for real (Phase 2).

Deliberately narrow: safe-state and low-risk commands only. Nothing here moves the
press forward (press_set), starts the conveyor (conveyor_start) or sets colours
(set_indicator_color). Widening this list is a code change and a review, not a prompt.
The MDP still checks every command against the signed contract on top of this.
"""

from __future__ import annotations

import asyncio
import re
import time

INVOCATION_RE = re.compile(r"^[A-Za-z0-9_]{1,40}\.[a-z_]{1,16}\.[A-Za-z0-9_]{1,40}(:[0-9]{1,4})?$")
INT_RE = re.compile(r"^[0-9]{1,4}$")

# "device.adapter.interface": None for no argument, or (min, max) for one integer argument
ALLOWED: dict[str, tuple[int, int] | None] = {
    "press_cell.usb_serial.press_stop": None,
    "press_cell.usb_serial.press_retract": None,
    "press_cell.usb_serial.run_led_on": None,
    "press_cell.usb_serial.run_led_off": None,
    "press_cell.usb_serial.alarm_beep": (1, 500),
    "press_cell.usb_serial.lcd_status": (0, 5),
    "conveyor_line.ble.conveyor_stop": None,
    "conveyor_line.ble.andon_green": None,
    "conveyor_line.ble.andon_yellow": None,
    "conveyor_line.ble.andon_red": None,
    "conveyor_line.ble.set_indicator_off": None,
}

LABELS = {
    "press_cell.usb_serial.press_stop": "Press stop (safe state)",
    "press_cell.usb_serial.press_retract": "Press retract (home)",
    "press_cell.usb_serial.run_led_on": "Run lamp on",
    "press_cell.usb_serial.run_led_off": "Run lamp off",
    "press_cell.usb_serial.alarm_beep": "Alarm beep (ms)",
    "press_cell.usb_serial.lcd_status": "LCD status code",
    "conveyor_line.ble.conveyor_stop": "Conveyor stop (safe state)",
    "conveyor_line.ble.andon_green": "Andon green",
    "conveyor_line.ble.andon_yellow": "Andon yellow",
    "conveyor_line.ble.andon_red": "Andon red",
    "conveyor_line.ble.set_indicator_off": "Indicator off",
}


def validate(invocation: object) -> tuple[bool, str]:
    """(True, "") if the exact command is on the list, else (False, reason)."""
    if not isinstance(invocation, str) or not INVOCATION_RE.fullmatch(invocation):
        return False, "malformed command"
    head, sep, arg = invocation.partition(":")
    if head not in ALLOWED:
        return False, "command is not on the allowed list"
    rule = ALLOWED[head]
    if rule is None:
        return (False, "this command takes no argument") if sep else (True, "")
    if not sep or not INT_RE.fullmatch(arg):
        return False, "this command needs one whole-number argument"
    lo, hi = rule
    if not lo <= int(arg) <= hi:
        return False, f"argument must be between {lo} and {hi}"
    return True, ""


def catalog() -> list[dict]:
    out = []
    for head, rule in ALLOWED.items():
        out.append({"invocation": head, "label": LABELS[head],
                    "arg": None if rule is None else {"min": rule[0], "max": rule[1]}})
    return out


# ---------------------------------------------------------------------------
# Real outcome and the single safe retry
#
# invoke_direct answers "sent" as soon as the command is QUEUED. Whether the board
# really got it is only known from the MDP's audit trail a moment later. Measured on the
# real station: 19 of 36 Bluetooth commands failed within 1 ms with
# "BleakError: Service Discovery has not been performed yet" (the link was not ready, so
# nothing reached the board) while the rest were acknowledged in about 73 ms.
# ---------------------------------------------------------------------------

# The only failure we retry: it happens BEFORE the board hears anything, and every command on
# the allowed list is a safe-state or low-risk command that is harmless to repeat.
RETRYABLE_ERRORS = ("service discovery has not been performed yet",)


def outcome_from_trail(trail: object) -> tuple[str, str]:
    """('acknowledged' | 'failed' | 'unacknowledged' | 'pending', reason) from a get_audit_trail result."""
    records = trail.get("records") if isinstance(trail, dict) else None
    events: dict[str, dict] = {}
    for r in records or []:
        if isinstance(r, dict) and isinstance(r.get("event"), str):
            events[r["event"]] = r
    if "action.failed" in events:                      # a failure wins over anything else
        return "failed", str(events["action.failed"].get("error") or "")[:200]
    if "action.acknowledged" in events:
        return "acknowledged", ""
    if "action.unacknowledged" in events:
        return "unacknowledged", ""
    return "pending", ""


def should_retry(outcome: str, reason: str, attempt: int) -> bool:
    """One retry, first attempt only, only for the 'link not ready' error."""
    return attempt == 0 and outcome == "failed" and any(e in reason.lower() for e in RETRYABLE_ERRORS)


async def wait_outcome(cid, trail, sleep=asyncio.sleep, clock=time.monotonic, timeout=6.5, poll=0.25):
    deadline = clock() + timeout
    while True:
        outcome, reason = outcome_from_trail(await trail(cid))
        if outcome != "pending":
            return outcome, reason
        if clock() >= deadline:
            return "pending", ""
        await sleep(poll)


async def execute(inv, invoke, trail, rate_ok, sleep=asyncio.sleep, clock=time.monotonic,
                  timeout=6.5, poll=0.25, retry_delay=1.2):
    """Send once, learn the real outcome, retry once on the 'link not ready' error.

    invoke(inv) and trail(cid) are async callables; rate_ok() says whether a second command is
    allowed under the rate limit. Returns ((last_invoke_result, outcome, reason), attempts).
    """
    attempts, last = [], None
    for n in range(2):
        if n == 1 and not rate_ok():
            break
        res = await invoke(inv)
        status = str(res.get("status", "unknown")) if isinstance(res, dict) else "unknown"
        cid = res.get("correlation_id") if isinstance(res, dict) else None
        outcome, reason = status, ""
        if status == "sent" and cid:
            outcome, reason = await wait_outcome(cid, trail, sleep, clock, timeout, poll)
        attempts.append({"correlation_id": cid, "outcome": outcome, "reason": reason})
        last = (res, outcome, reason)
        if not should_retry(outcome, reason, n):
            break
        await sleep(retry_delay)
    return last, attempts
