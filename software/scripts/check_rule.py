#!/usr/bin/env python3
"""Check an MDP rule file against the station's rule schema and OUR signed contracts, before registering it.

    python3 scripts/check_rule.py rules/zone_interlock.json
    python3 scripts/check_rule.py ../rulebooks/interlock_draft_*.json     # also understands the AI backend's draft files

It catches the mistakes that cost time on the day: keys in the wrong place (on_start must be inside execution),
a device or interface that is not in a contract, an adapter that does not match the device, a reading the device
does not have, and (our own policy for an interlock) a stop step that is not a declared safe-state action.
Standard library only. Exit code 0 = no errors.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT.parent / "contracts"
SCHEMA = ROOT / "rules" / "rule_schema.json"
INVOKE_RE = re.compile(r"^([A-Za-z0-9_]{1,40})\.([a-z_]{1,16})\.([A-Za-z0-9_]{1,40})(:[A-Za-z0-9_,.\-]{0,40})?$")
OPS = {">", ">=", "<", "<=", "==", "!="}
STEP_KEYS = {"invoke", "wait", "wait_until", "if", "if_time", "watch"}
ADAPTER_OF_DEVICE: dict[str, str] = {"press_cell": "usb_serial", "conveyor_line": "ble", "cell_wifi": "wifi"}


def load_contracts(directory: Path = CONTRACTS) -> dict[str, dict]:
    out = {}
    for p in sorted(directory.glob("*-rulebook.csv")):
        for row in csv.DictReader(p.open(encoding="utf-8")):
            caps = json.loads(row["capabilities"])
            out[row["device_id"]] = {
                "actions": {c["name"]: c for c in caps if c.get("kind") == "action"},
                "telemetry": {c["name"] for c in caps if c.get("kind") == "telemetry"},
            }
    return out


def unwrap(doc: object) -> dict:
    """Accept a bare rule, or an AI-backend draft file that wraps it as candidate_rule."""
    if isinstance(doc, dict) and isinstance(doc.get("candidate_rule"), dict):
        return doc["candidate_rule"]
    return doc if isinstance(doc, dict) else {}


def check_trigger(t: object, path: str, contracts: dict, errors: list[str]) -> None:
    if not isinstance(t, dict) or not t:
        errors.append(f"{path}: a trigger must be an object")
        return
    if "op" in t:
        if t["op"] not in ("any", "all", "seq", "not"):
            errors.append(f"{path}: op must be any, all, seq or not (got {t['op']!r})")
        items = t.get("items")
        if not isinstance(items, list) or not items:
            errors.append(f"{path}: '{t.get('op')}' needs a non-empty 'items' list")
        else:
            for i, sub in enumerate(items):
                check_trigger(sub, f"{path}.items[{i}]", contracts, errors)
        return
    kinds = [k for k in ("telemetry", "event", "input", "time") if k in t]
    if len(kinds) != 1 or set(t) - {kinds[0]}:
        errors.append(f"{path}: expected exactly one of telemetry, event, input, time (got {sorted(t)})")
        return
    if kinds[0] != "telemetry":
        return
    x = t["telemetry"]
    if not isinstance(x, dict):
        errors.append(f"{path}.telemetry: must be an object")
        return
    dev, name = x.get("device_id"), x.get("name")
    if dev not in contracts:
        errors.append(f"{path}: device '{dev}' is not in any contract (known: {', '.join(sorted(contracts))})")
    elif name not in contracts[dev]["telemetry"]:
        errors.append(f"{path}: '{dev}' has no telemetry '{name}' (it has: {', '.join(sorted(contracts[dev]['telemetry'])) or 'none'})")
    if x.get("op") not in OPS:
        errors.append(f"{path}: op must be one of {' '.join(sorted(OPS))} (got {x.get('op')!r})")
    if "value" not in x or isinstance(x["value"], (dict, list)):
        errors.append(f"{path}: needs a plain 'value'")
    if "interval_ms" in x and (not isinstance(x["interval_ms"], int) or x["interval_ms"] < 0):
        errors.append(f"{path}: interval_ms must be a whole number >= 0")


def check_steps(steps: object, path: str, contracts: dict, errors: list[str], warnings: list[str], safe_only: bool) -> int:
    """Returns how many invoke steps were found."""
    if not isinstance(steps, list):
        errors.append(f"{path}: must be a list of steps")
        return 0
    n = 0
    for i, s in enumerate(steps):
        where = f"{path}[{i}]"
        if not isinstance(s, dict) or len(set(s) & STEP_KEYS) != 1 or set(s) - STEP_KEYS - {"then", "else"}:
            errors.append(f"{where}: every step is an object with exactly one of {sorted(STEP_KEYS)} (bare numbers are invalid)")
            continue
        if "invoke" in s:
            n += 1
            m = INVOKE_RE.match(str(s["invoke"]))
            if not m:
                errors.append(f"{where}: invoke must look like <device>.<adapter>.<interface>[:args] (got {s['invoke']!r})")
                continue
            dev, adapter, iface = m.group(1), m.group(2), m.group(3)
            if dev not in contracts:
                errors.append(f"{where}: device '{dev}' is not in any contract")
                continue
            want = ADAPTER_OF_DEVICE.get(dev)
            if want and adapter != want:
                errors.append(f"{where}: '{dev}' is on '{want}', not '{adapter}'")
            cap = contracts[dev]["actions"].get(iface)
            if cap is None:
                errors.append(f"{where}: '{dev}' has no action '{iface}' (it has: {', '.join(sorted(contracts[dev]['actions']))})")
            elif safe_only and not (cap.get("safe_state") or cap.get("risk") == "low"):
                errors.append(f"{where}: '{iface}' is not a safe-state or low-risk action; an interlock must only stop things")
            elif safe_only and not cap.get("safe_state"):
                warnings.append(f"{where}: '{iface}' is low risk but not declared safe_state")
        for branch in ("then", "else"):
            if branch in s:
                n += check_steps(s[branch], f"{where}.{branch}", contracts, errors, warnings, safe_only)
    return n


def check_rule(doc: object, contracts: dict | None = None, schema: dict | None = None) -> tuple[list[str], list[str]]:
    contracts = contracts if contracts is not None else load_contracts()
    schema = schema if schema is not None else json.loads(SCHEMA.read_text())
    errors: list[str] = []
    warnings: list[str] = []
    rule = unwrap(doc)
    if not rule:
        return ["the file does not contain a rule object"], warnings

    allowed = set(schema.get("rule", {})) or {"description", "enabled", "when", "stop_when", "execution"}
    for key in rule:
        if key in ("on_start", "on_stop"):
            errors.append(f"'{key}' is at the top level, but the station expects it inside 'execution' (execution.{key}); "
                          "as written the stop steps would not run")
        elif key not in allowed:
            errors.append(f"unknown top-level key '{key}' (the schema allows: {', '.join(sorted(allowed))})")
    if "when" not in rule:
        errors.append("missing 'when' (the trigger)")
    else:
        check_trigger(rule["when"], "when", contracts, errors)
    if "stop_when" in rule:
        check_trigger(rule["stop_when"], "stop_when", contracts, errors)
    if "enabled" in rule and not isinstance(rule["enabled"], bool):
        errors.append("'enabled' must be true or false")
    elif rule.get("enabled") is False:
        warnings.append("enabled is false: the station would register it switched off")

    ex = rule.get("execution")
    if not isinstance(ex, dict):
        errors.append("missing 'execution' object (mode, on_start, on_stop)")
        return errors, warnings
    if ex.get("mode") not in ("once", "loop"):
        errors.append(f"execution.mode must be 'once' or 'loop' (got {ex.get('mode')!r})")
    oc = ex.get("on_conflict", "skip")
    if not (oc in ("skip", "retry", "queue") or (isinstance(oc, dict) and oc.get("policy") in ("retry", "queue"))):
        errors.append(f"execution.on_conflict is not valid (got {oc!r})")
    for key in set(ex) - {"mode", "on_conflict", "on_start", "on_stop"}:
        errors.append(f"unknown key 'execution.{key}'")
    invokes = check_steps(ex.get("on_start", []), "execution.on_start", contracts, errors, warnings, safe_only=True)
    check_steps(ex.get("on_stop", []), "execution.on_stop", contracts, errors, warnings, safe_only=False)
    if invokes == 0 and not errors:
        warnings.append("on_start has no invoke step: the rule would fire and do nothing")
    if ex.get("mode") == "loop" and not any(isinstance(s, dict) and (set(s) & {"wait", "wait_until", "watch"}) for s in ex.get("on_start", [])):
        errors.append("loop mode needs at least one wait, wait_until or watch in on_start")
    return errors, warnings


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    bad = 0
    for arg in sys.argv[1:]:
        try:
            doc = json.loads(Path(arg).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[FAIL] {arg}: cannot read as JSON: {exc}")
            bad += 1
            continue
        errors, warnings = check_rule(doc)
        print(f"[{'ok' if not errors else 'FAIL'}] {arg}")
        for e in errors:
            print(f"   error  : {e}")
        for w in warnings:
            print(f"   warning: {w}")
        bad += bool(errors)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
