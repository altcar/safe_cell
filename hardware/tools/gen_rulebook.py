#!/usr/bin/env python3
"""Generate and validate 11-column MDP rulebook CSV files for Safe Cell devices."""

import argparse
import csv
import json
import re
import sys
from pathlib import Path

CSV_HEADERS = [
    "device_id",
    "device_name",
    "model",
    "manufacturer",
    "version",
    "capabilities",
    "policies",
    "constraints",
    "sequence",
    "issuer",
    "signature",
]


def build_rulebooks(prefix: str) -> list[dict]:
    """Return rulebook definitions for UNO (USB), BLE ESP32, and Wi-Fi ESP32."""
    return [
        {
            "device_id": f"{prefix}_uno",
            "device_name": "Safe Cell Zone Monitor (UNO USB)",
            "model": f"{prefix}_uno",
            "manufacturer": "Safe Cell Hardware",
            "version": "0.1",
            "capabilities": [
                {
                    "name": "led_on",
                    "kind": "action",
                    "description": "Zone indicator LED on",
                    "usage": "invoke led_on",
                    "risk": "low",
                    "params": [],
                    "safe_state_command": "led_off",
                },
                {
                    "name": "led_off",
                    "kind": "action",
                    "description": "Zone indicator LED off",
                    "usage": "invoke led_off",
                    "risk": "low",
                    "params": [],
                    "safe_state": True,
                },
                {
                    "name": "buzzer_beep",
                    "kind": "action",
                    "description": "Sound warning buzzer for ms milliseconds",
                    "usage": "invoke buzzer_beep:{ms}",
                    "risk": "low",
                    "params": [{"name": "ms", "type": "int"}],
                },
                {
                    "name": "servo_set",
                    "kind": "action",
                    "description": "Set safety gate/guard servo angle (0-180)",
                    "usage": "invoke servo_set:{angle}",
                    "risk": "medium",
                    "params": [{"name": "angle", "type": "int"}],
                    "safe_state_command": "led_off",
                },
                {
                    "name": "distance_cm",
                    "kind": "telemetry",
                    "description": "HC-SR04 zone distance in cm (0 = no echo)",
                    "usage": "read distance_cm",
                    "risk": "low",
                    "params": [],
                },
            ],
            "policies": [
                {"key": "servo", "value": "Safety guard servo capped between 0 and 120 degrees"},
                {"key": "buzzer", "value": "Alarm beep max 1000 ms, at most once every 2 s"},
            ],
            "constraints": [
                {"capability": "servo_set", "param": "angle", "type": "range", "min": 0, "max": 120},
                {"capability": "buzzer_beep", "param": "ms", "type": "range", "min": 0, "max": 1000},
                {"capability": "buzzer_beep", "type": "rate", "min_interval_ms": 2000},
            ],
        },
        {
            "device_id": f"{prefix}_ble",
            "device_name": "Safe Cell Beacon & Press (ESP32 BLE)",
            "model": f"{prefix}_ble",
            "manufacturer": "Safe Cell Hardware",
            "version": "0.1",
            "capabilities": [
                {
                    "name": "set_indicator_color",
                    "kind": "action",
                    "description": "Beacon RGB LED colour, r,g,b 0-255",
                    "usage": "invoke set_indicator_color:{r},{g},{b}",
                    "risk": "medium",
                    "params": [
                        {"name": "r", "type": "int"},
                        {"name": "g", "type": "int"},
                        {"name": "b", "type": "int"},
                    ],
                    "safe_state_command": "set_indicator_off",
                },
                {
                    "name": "set_indicator_off",
                    "kind": "action",
                    "description": "Beacon LED off",
                    "usage": "invoke set_indicator_off",
                    "risk": "low",
                    "params": [],
                    "safe_state": True,
                },
                {
                    "name": "actuator_set_position",
                    "kind": "action",
                    "description": "Press actuator position (0-180), requires supervisor passkey",
                    "usage": "invoke actuator_set_position:{angle}",
                    "risk": "medium",
                    "outcome": "human_confirmation",
                    "params": [{"name": "angle", "type": "int"}],
                    "safe_state_command": "actuator_retract",
                },
                {
                    "name": "actuator_retract",
                    "kind": "action",
                    "description": "Retract press actuator to 0 degrees",
                    "usage": "invoke actuator_retract",
                    "risk": "low",
                    "params": [],
                    "safe_state": True,
                },
            ],
            "policies": [
                {"key": "brightness_cap", "value": "Beacon LED never brighter than 50%"},
                {"key": "press_approval", "value": "Press actuation requires human confirmation"},
            ],
            "constraints": [
                {
                    "capability": "set_indicator_color",
                    "param": "*",
                    "type": "magnitude",
                    "scale_max": 255,
                    "max_pct": 50,
                },
                {
                    "capability": "actuator_set_position",
                    "param": "angle",
                    "type": "range",
                    "min": 0,
                    "max": 120,
                },
            ],
        },
        {
            "device_id": f"{prefix}_wifi",
            "device_name": "Safe Cell Conveyor (ESP32 Wi-Fi + Lease)",
            "model": f"{prefix}_wifi",
            "manufacturer": "Safe Cell Hardware",
            "version": "0.1",
            "capabilities": [
                {
                    "name": "set_indicator_color",
                    "kind": "action",
                    "description": "Conveyor status RGB LED, r,g,b 0-255",
                    "usage": "invoke set_indicator_color:{r},{g},{b}",
                    "risk": "medium",
                    "lease_ms": 5000,
                    "max_run_s": 30,
                    "params": [
                        {"name": "r", "type": "int"},
                        {"name": "g", "type": "int"},
                        {"name": "b", "type": "int"},
                    ],
                    "safe_state_command": "set_indicator_off",
                },
                {
                    "name": "set_indicator_off",
                    "kind": "action",
                    "description": "Conveyor status LED off",
                    "usage": "invoke set_indicator_off",
                    "risk": "low",
                    "params": [],
                    "safe_state": True,
                },
                {
                    "name": "actuator_set_position",
                    "kind": "action",
                    "description": "Conveyor servo actuator position (0-180) with lease protection",
                    "usage": "invoke actuator_set_position:{angle}",
                    "risk": "medium",
                    "lease_ms": 5000,
                    "max_run_s": 30,
                    "params": [{"name": "angle", "type": "int"}],
                    "safe_state_command": "actuator_retract",
                },
                {
                    "name": "actuator_retract",
                    "kind": "action",
                    "description": "Retract conveyor actuator to safe stop",
                    "usage": "invoke actuator_retract",
                    "risk": "low",
                    "params": [],
                    "safe_state": True,
                },
            ],
            "policies": [
                {"key": "brightness_cap", "value": "Conveyor indicator never brighter than 80%"},
                {"key": "lease_guard", "value": "Conveyor stops automatically if lease renewal lapses"},
            ],
            "constraints": [
                {
                    "capability": "set_indicator_color",
                    "param": "*",
                    "type": "magnitude",
                    "scale_max": 255,
                    "max_pct": 80,
                },
                {"capability": "set_indicator_color", "type": "rate", "min_interval_ms": 2000},
                {
                    "capability": "actuator_set_position",
                    "param": "angle",
                    "type": "range",
                    "min": 0,
                    "max": 120,
                },
            ],
        },
    ]


def validate_csv(csv_path: Path) -> list[str]:
    """Validate an MDP rulebook CSV file; return a list of error strings."""
    errors: list[str] = []
    if not csv_path.is_file():
        return [f"File not found: {csv_path}"]

    with csv_path.open("r", newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))

    if len(rows) < 2:
        return [f"{csv_path}: expected header + at least one device row"]

    if rows[0] != CSV_HEADERS:
        errors.append(f"{csv_path}: header mismatch; got {rows[0]}, expected {CSV_HEADERS}")
        return errors

    for row_idx, row in enumerate(rows[1:], start=2):
        if len(row) != len(CSV_HEADERS):
            errors.append(f"{csv_path}:{row_idx}: expected 11 columns, got {len(row)}")
            continue
        record = dict(zip(CSV_HEADERS, row))
        device_id = record["device_id"]
        if not device_id or "." in device_id or not re.fullmatch(r"[A-Za-z0-9_]+", device_id):
            errors.append(
                f"{csv_path}:{row_idx}: invalid device_id '{device_id}' (letters/digits/_ only, no '.')"
            )

        parsed: dict[str, object] = {}
        for col in ("capabilities", "policies", "constraints"):
            try:
                parsed[col] = json.loads(record[col])
            except json.JSONDecodeError as exc:
                errors.append(f"{csv_path}:{row_idx}: invalid JSON in {col}: {exc}")

        caps = parsed.get("capabilities")
        if isinstance(caps, list):
            actions = [c for c in caps if isinstance(c, dict) and c.get("kind") == "action"]
            if not any(c.get("safe_state") is True for c in actions):
                errors.append(f"{csv_path}:{row_idx}: no action marked with safe_state=true")
            for cap in actions:
                risk = cap.get("risk")
                if risk in ("high", "critical"):
                    print(
                        f"WARNING {csv_path}:{row_idx}: action '{cap.get('name')}' has risk='{risk}', "
                        "which MDP refuses on Tier 3 custom boards.",
                        file=sys.stderr,
                    )
        elif "capabilities" in parsed:
            errors.append(f"{csv_path}:{row_idx}: capabilities must be a JSON array")

    return errors


def write_rulebooks(out_dir: Path, prefix: str) -> list[Path]:
    """Write individual rulebook CSVs into out_dir and validate every output file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for rb in build_rulebooks(prefix):
        target = out_dir / f"{rb['device_id']}-rulebook.csv"
        with target.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, quoting=csv.QUOTE_MINIMAL, doublequote=True)
            writer.writerow(CSV_HEADERS)
            writer.writerow(
                [
                    rb["device_id"],
                    rb["device_name"],
                    rb["model"],
                    rb["manufacturer"],
                    rb["version"],
                    json.dumps(rb["capabilities"], separators=(",", ":")),
                    json.dumps(rb["policies"], separators=(",", ":")),
                    json.dumps(rb["constraints"], separators=(",", ":")),
                    "",
                    "",
                    "",
                ]
            )
        written.append(target)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or validate MDP rulebook CSV files")
    parser.add_argument("--out-dir", type=Path, help="Directory to write generated rulebook CSVs")
    parser.add_argument(
        "--prefix",
        default="cell",
        help="Device ID prefix (letters, digits, _ only; default: cell)",
    )
    parser.add_argument(
        "--validate",
        type=Path,
        nargs="+",
        help="Validate one or more existing rulebook CSV files",
    )
    args = parser.parse_args()

    if not args.out_dir and not args.validate:
        parser.error("Provide --out-dir and/or --validate")

    if not re.fullmatch(r"[A-Za-z0-9_]+", args.prefix):
        parser.error("--prefix must contain only letters, digits, and underscores")

    paths_to_validate: list[Path] = []
    if args.out_dir:
        generated = write_rulebooks(args.out_dir, args.prefix)
        for path in generated:
            print(f"Generated: {path}")
        paths_to_validate.extend(generated)

    if args.validate:
        paths_to_validate.extend(args.validate)

    all_errors: list[str] = []
    for path in paths_to_validate:
        errs = validate_csv(path)
        if errs:
            all_errors.extend(errs)
        else:
            print(f"Valid: {path}")

    if all_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
