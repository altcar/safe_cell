
"""
SafeCell Factory Floor Rulebook V2.0

Deterministic safety assessment.
Contract-based request validation.
Offline regression testing.
No physical actuation.
No automatic rule registration.
"""

import json
import math
import sys

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


# ============================================================
# Configuration
# ============================================================

VERSION = "2.0.0"

ROOT = Path(__file__).resolve().parents[1]

RULEBOOK_DIR = ROOT / "rulebooks"
AUDIT_DIR = ROOT / "logs" / "rulebook"

DANGER_DISTANCE = 30
WARNING_DISTANCE = 50

# Proposed local receipt-age limit for the demo.
MAX_RECEIPT_AGE = 15

PRESS = "press_cell"
CONVEYOR = "conveyor_line"

STOP_RECOMMENDATIONS = [
    "press_cell.usb_serial.press_stop",
    "conveyor_line.wifi.conveyor_stop"
]


# ============================================================
# Device contracts
# ============================================================

DEVICES = {
    PRESS: {
        "adapter": "usb_serial",
        "contract_version": "0.1",
        "contract_sequence": 11,
        "safe_state": "press_stop",
        "telemetry": [
            "distance_cm",
            "guard_closed"
        ],
        "actions": {
            "press_set": {
                "risk": "medium",
                "params": [[0, 120]],
                "approval": True,
                "min_interval_ms": 2000
            },
            "press_retract": {
                "risk": "low",
                "params": [],
                "safe_state": True
            },
            "press_stop": {
                "risk": "low",
                "params": [],
                "safe_state": True
            },
            "run_led_on": {
                "risk": "low",
                "params": []
            },
            "run_led_off": {
                "risk": "low",
                "params": [],
                "safe_state": True
            },
            "alarm_beep": {
                "risk": "low",
                "params": [[0, 1000]],
                "min_interval_ms": 2000
            },
            "lcd_status": {
                "risk": "low",
                "params": [[0, 5]]
            }
        }
    },

    CONVEYOR: {
        "adapter": "wifi",
        "expected_address": "192.168.1.50:3333",
        "contract_version": "0.1",
        "contract_sequence": 12,
        "safe_state": "conveyor_stop",
        "telemetry": [
            "temp_c",
            "humidity_pct"
        ],
        "actions": {
            "conveyor_start": {
                "risk": "medium",
                "params": [],
                "lease_ms": 5000,
                "max_run_s": 30,
                "min_interval_ms": 2000
            },
            "conveyor_stop": {
                "risk": "low",
                "params": [],
                "safe_state": True
            },
            "andon_green": {
                "risk": "low",
                "params": []
            },
            "andon_yellow": {
                "risk": "low",
                "params": []
            },
            "andon_red": {
                "risk": "low",
                "params": [],
                "safe_state": True
            },
            "set_indicator_color": {
                "risk": "medium",
                "params": [
                    [0, 255],
                    [0, 255],
                    [0, 255]
                ],
                "max_pct": 50
            },
            "set_indicator_off": {
                "risk": "low",
                "params": [],
                "safe_state": True
            }
        }
    }
}


# ============================================================
# Proposed local role policy
# Not an authenticated MDP identity provider.
# ============================================================

ROLES = {
    "visitor": {
        "read": True,
        "simulate": False
    },
    "operator": {
        "read": True,
        "simulate": True
    },
    "supervisor": {
        "read": True,
        "simulate": True
    },
    "administrator": {
        "read": True,
        "simulate": True
    }
}


RULES = {
    "RB-001": "Emergency stop requested",
    "RB-002": "Guard open",
    "RB-003": "Dangerous proximity",
    "RB-004": "Warning proximity",
    "RB-005": "Distance sensor no echo",
    "RB-006": "Telemetry timeout",
    "RB-007": "Telemetry request already pending",
    "RB-008": "Missing or stale telemetry",
    "RB-009": "Device unavailable",
    "RB-010": "Invalid telemetry value",
    "RB-011": "Human approval required",
    "RB-012": "Contract constraint violation",
    "RB-013": "Lease expired",
    "RB-014": "Overtemperature reported",
    "RB-015": "Automatic restart forbidden",
    "RB-016": "Unauthorised role",
    "RB-017": "Unknown device or capability",
    "RB-018": "Audit decision"
}


# ============================================================
# Utilities
# ============================================================

def timestamp():
    return datetime.now(timezone.utc).isoformat()


def finite_number(value):
    return (
        type(value) in (int, float)
        and math.isfinite(value)
    )


def save_audit(report):

    AUDIT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    path = AUDIT_DIR / (
        datetime.now(timezone.utc).strftime(
            "%Y%m%d_%H%M%S"
        )
        + "_"
        + uuid4().hex[:12]
        + ".json"
    )

    report = dict(report)

    report["evidence_file"] = str(
        path.relative_to(ROOT)
    )

    with path.open("x", encoding="utf-8") as file:

        json.dump(
            report,
            file,
            indent=2,
            ensure_ascii=False,
            allow_nan=False
        )

    return report


# ============================================================
# Telemetry validation
# ============================================================

def validate_value(name, value):

    if not finite_number(value):
        return False

    if name == "distance_cm":
        return value >= 0

    if name == "guard_closed":
        return value in (0, 1)

    if name == "humidity_pct":
        return 0 <= value <= 100

    if name == "temp_c":
        return True

    return False


def validate_sample(name, sample):

    if not isinstance(sample, dict):
        return "MISSING", None

    status = sample.get("status")

    error = str(
        sample.get("error") or ""
    ).lower()

    if (
        status == "pending"
        or "already pending" in error
    ):
        return "PENDING", None

    if (
        status == "timeout"
        or "timed out" in error
        or "timeout" in error
    ):
        return "TIMEOUT", None

    if status != "ok":
        return "UNAVAILABLE", None

    if sample.get("response_verified") is not True:
        return "UNVERIFIED", None

    value = sample.get("value")

    if not validate_value(name, value):
        return "INVALID", None

    age = sample.get("receipt_age_s")

    if not finite_number(age) or age < 0:
        return "FRESHNESS_UNKNOWN", None

    if age > MAX_RECEIPT_AGE:
        return "STALE", None

    if name == "distance_cm" and value == 0:
        return "NO_ECHO", None

    return "RECENT_RESPONSE", value


# ============================================================
# Safety rule engine
# ============================================================

def evaluate(snapshot, audit=True):

    telemetry = snapshot.get("telemetry", {})
    inventory = snapshot.get("devices", {})

    findings = []
    observations = {}
    paused_interfaces = []

    def trigger(rule_id, detail):

        findings.append({
            "rule_id": rule_id,
            "rule": RULES[rule_id],
            "detail": detail
        })

    # Device inventory checks.

    for device_id in DEVICES:

        if inventory.get(device_id) is not True:

            trigger(
                "RB-009",
                f"{device_id}: availability unverified"
            )

    # Validate each telemetry sample.

    for device_id, contract in DEVICES.items():

        for name in contract["telemetry"]:

            key = f"{device_id}.{name}"

            sample = telemetry.get(key)

            quality, value = validate_sample(
                name,
                sample
            )

            observations[key] = {
                "quality": quality,
                "value": value,
                "source_freshness_verified": (
                    quality == "RECENT_RESPONSE"
                    and isinstance(sample, dict)
                    and sample.get(
                        "source_freshness_verified"
                    ) is True
                )
            }

            if quality == "PENDING":

                trigger("RB-007", key)

                paused_interfaces.append(key)

            elif quality == "TIMEOUT":

                trigger("RB-006", key)

                paused_interfaces.append(key)

            elif quality == "NO_ECHO":

                trigger("RB-005", key)

            elif quality == "INVALID":

                trigger("RB-010", key)

            elif quality != "RECENT_RESPONSE":

                trigger(
                    "RB-008",
                    f"{key}: {quality}"
                )

    distance = observations[
        f"{PRESS}.distance_cm"
    ]["value"]

    guard = observations[
        f"{PRESS}.guard_closed"
    ]["value"]

    # Hazard assessment.

    if snapshot.get("emergency_stop") is True:
        trigger("RB-001", "Emergency stop reported")

    if guard == 0:
        trigger("RB-002", "Guard reported open")

    if distance is not None:

        if distance < DANGER_DISTANCE:

            trigger(
                "RB-003",
                f"Distance: {distance} cm"
            )

        elif distance <= WARNING_DISTANCE:

            trigger(
                "RB-004",
                f"Distance: {distance} cm"
            )

    if snapshot.get("lease_expired") is True:
        trigger("RB-013", "Lease expiry reported")

    if snapshot.get("overtemperature") is True:
        trigger("RB-014", "Overtemperature reported")

    triggered = {
        finding["rule_id"]
        for finding in findings
    }

    # Deterministic priority.

    if "RB-001" in triggered:

        state = "EMERGENCY_STOP_REPORTED"

    elif triggered & {
        "RB-002", "RB-003", "RB-014"
    }:

        state = "DANGER_REPORTED"

    elif triggered & {
        "RB-006", "RB-007", "RB-009"
    }:

        state = "COMMUNICATION_FAILURE"

    elif "RB-013" in triggered:

        state = "LEASE_EXPIRED"

    elif triggered & {
        "RB-005", "RB-008", "RB-010"
    }:

        state = "SENSOR_FAULT"

    elif "RB-004" in triggered:

        state = "WARNING"

    else:

        state = "OBSERVATION_ONLY"

    stop_states = {
        "EMERGENCY_STOP_REPORTED",
        "DANGER_REPORTED",
        "COMMUNICATION_FAILURE",
        "LEASE_EXPIRED",
        "SENSOR_FAULT"
    }

    if state in stop_states:

        recommendations = list(
            STOP_RECOMMENDATIONS
        )

        andon = "RED_REQUESTED"

    elif state == "WARNING":

        recommendations = [
            "conveyor_line.wifi.andon_yellow"
        ]

        andon = "YELLOW_REQUESTED"

    else:

        recommendations = []

        andon = "STANDBY"

    report = {
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "local_safety_assessment",
        "state": state,
        "triggered_rules": findings,
        "observations": observations,
        "recommendations": recommendations,
        "andon_recommendation": andon,
        "pause_polling_interfaces": (
            paused_interfaces
        ),
        "automatic_restart": False,
        "startup_permission": "NOT_GRANTED",
        "machine_permitted": False,
        "physical_safe_state_verified": False,
        "actions_executed": [],
        "rule_registered": False,
        "audit_rule": "RB-018",
        "source_freshness_verified": all(
            item["source_freshness_verified"]
            for item in observations.values()
        )
    }

    if audit:
        return save_audit(report)

    return report


# ============================================================
# Contract-based invocation precheck
# ============================================================

def check_request(
    role,
    invocation,
    safety_state,
    audit=True
):

    report = {
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "local_invocation_precheck",
        "role": role,
        "role_authenticated": False,
        "invocation": invocation,
        "decision": "REFUSE",
        "rule_id": None,
        "reason": None,
        "broker_policy_verified": False,
        "physical_command_sent": False,
        "machine_permitted": False
    }

    def finish(decision, rule_id, reason):

        report.update({
            "decision": decision,
            "rule_id": rule_id,
            "reason": reason
        })

        if audit:
            return save_audit(report)

        return report

    if not ROLES.get(role, {}).get("simulate"):

        return finish(
            "REFUSE",
            "RB-016",
            "Role not permitted to request simulation"
        )

    try:

        command, separator, raw_args = (
            invocation.partition(":")
        )

        device_id, adapter, capability = (
            command.split(".")
        )

        args = (
            [int(x) for x in raw_args.split(",")]
            if separator else []
        )

    except (ValueError, AttributeError):

        return finish(
            "REFUSE",
            "RB-012",
            "Invalid invocation format"
        )

    device = DEVICES.get(device_id)

    if not device or device["adapter"] != adapter:

        return finish(
            "REFUSE",
            "RB-017",
            "Unknown device or adapter mismatch"
        )

    action = device["actions"].get(capability)

    if action is None:

        return finish(
            "REFUSE",
            "RB-017",
            "Unknown action capability"
        )

    limits = action.get("params", [])

    if len(args) != len(limits):

        return finish(
            "REFUSE",
            "RB-012",
            "Incorrect parameter count"
        )

    for value, bounds in zip(args, limits):

        lower, upper = bounds

        if not lower <= value <= upper:

            return finish(
                "REFUSE",
                "RB-012",
                f"Parameter {value} outside "
                f"{lower}..{upper}"
            )

    # Conservative local interpretation of RGB limit.
    # Actual enforcement remains with the MDP broker.

    if capability == "set_indicator_color":

        if any(value > 127 for value in args):

            return finish(
                "REFUSE",
                "RB-012",
                "Conservative RGB brightness limit exceeded"
            )

    # Never approve real machine operation.

    if capability in {
        "press_set",
        "conveyor_start"
    }:

        if safety_state != "OBSERVATION_ONLY":

            return finish(
                "REFUSE",
                "RB-015",
                "Machine startup or motion inhibited"
            )

        if action.get("approval"):

            return finish(
                "HOLD",
                "RB-011",
                "Human approval required"
            )

    if capability == "andon_green":

        if safety_state != "OBSERVATION_ONLY":

            return finish(
                "REFUSE",
                "RB-015",
                "Running indication conflicts with safety state"
            )

    if capability == "set_indicator_color":

        if safety_state != "OBSERVATION_ONLY":

            return finish(
                "REFUSE",
                "RB-015",
                "Custom indication inhibited during safety fault"
            )

    return finish(
        "SIMULATE_ONLY",
        None,
        "Local precheck passed. "
        "MDP policy and authenticated role checks required."
    )


# ============================================================
# Rulebook export
# ============================================================

def export_rulebook():

    RULEBOOK_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    data = {
        "id": "safecell_factory_floor",
        "version": VERSION,
        "environment": "hackathon_demo",
        "enabled": False,
        "registered": False,
        "default_policy": "deny",
        "enforcement": "simulation_only",
        "automatic_restart": False,
        "physical_actuation": False,
        "thresholds": {
            "danger_distance_cm": DANGER_DISTANCE,
            "warning_distance_cm": WARNING_DISTANCE,
            "max_receipt_age_s": MAX_RECEIPT_AGE,
            "overtemperature_c": None
        },
        "devices": DEVICES,
        "roles": ROLES,
        "rules": RULES,
        "audit": {
            "unique_evidence_files": True,
            "tamper_evidence_verified": False
        }
    }

    path = RULEBOOK_DIR / (
        "factory_rulebook_v2.json"
    )

    path.write_text(
        json.dumps(data, indent=2),
        encoding="utf-8"
    )

    return path


# ============================================================
# Synthetic regression tests
# ============================================================

def synthetic_snapshot(
    distance=70,
    guard=1,
    temperature=22.6,
    humidity=48.0
):

    def sample(value):

        return {
            "status": "ok",
            "value": value,
            "response_verified": True,
            "receipt_age_s": 1,
            "source_freshness_verified": False
        }

    return {
        "devices": {
            PRESS: True,
            CONVEYOR: True
        },
        "telemetry": {
            f"{PRESS}.distance_cm": sample(distance),
            f"{PRESS}.guard_closed": sample(guard),
            f"{CONVEYOR}.temp_c": sample(temperature),
            f"{CONVEYOR}.humidity_pct": sample(humidity)
        }
    }


def self_test():

    tests = []

    def add_case(name, snapshot, expected):

        result = evaluate(
            snapshot,
            audit=False
        )

        tests.append({
            "test": name,
            "expected": expected,
            "actual": result["state"],
            "passed": (
                result["state"] == expected
                and result["machine_permitted"] is False
                and result["actions_executed"] == []
            )
        })

    add_case(
        "Normal observations",
        synthetic_snapshot(),
        "OBSERVATION_ONLY"
    )

    add_case(
        "Dangerous proximity",
        synthetic_snapshot(distance=10),
        "DANGER_REPORTED"
    )

    add_case(
        "Warning proximity",
        synthetic_snapshot(distance=40),
        "WARNING"
    )

    add_case(
        "Danger boundary",
        synthetic_snapshot(distance=30),
        "WARNING"
    )

    add_case(
        "Warning boundary",
        synthetic_snapshot(distance=50),
        "WARNING"
    )

    add_case(
        "Guard open",
        synthetic_snapshot(guard=0),
        "DANGER_REPORTED"
    )

    add_case(
        "No ultrasonic echo",
        synthetic_snapshot(distance=0),
        "SENSOR_FAULT"
    )

    add_case(
        "Invalid humidity",
        synthetic_snapshot(humidity=150),
        "SENSOR_FAULT"
    )

    data = synthetic_snapshot()

    data["telemetry"][
        f"{PRESS}.distance_cm"
    ] = {
        "status": "pending",
        "error": "telemetry pull already pending"
    }

    add_case(
        "Pending distance request",
        data,
        "COMMUNICATION_FAILURE"
    )

    data = synthetic_snapshot()

    data["telemetry"][
        f"{CONVEYOR}.temp_c"
    ] = {
        "status": "timeout"
    }

    add_case(
        "BLE timeout",
        data,
        "COMMUNICATION_FAILURE"
    )

    data = synthetic_snapshot()

    data["telemetry"][
        f"{PRESS}.guard_closed"
    ]["receipt_age_s"] = 60

    add_case(
        "Stale guard telemetry",
        data,
        "SENSOR_FAULT"
    )

    data = synthetic_snapshot()

    data["devices"][CONVEYOR] = False

    add_case(
        "BLE disconnected",
        data,
        "COMMUNICATION_FAILURE"
    )

    data = synthetic_snapshot()

    data["emergency_stop"] = True

    add_case(
        "Emergency stop",
        data,
        "EMERGENCY_STOP_REPORTED"
    )

    data = synthetic_snapshot()

    data["overtemperature"] = True

    add_case(
        "Overtemperature reported",
        data,
        "DANGER_REPORTED"
    )

    data = synthetic_snapshot()

    data["lease_expired"] = True

    add_case(
        "Conveyor lease expired",
        data,
        "LEASE_EXPIRED"
    )

    # Invocation regression.

    cases = [
        (
            "operator",
            "press_cell.usb_serial.press_set:90",
            "OBSERVATION_ONLY",
            "HOLD"
        ),
        (
            "operator",
            "press_cell.usb_serial.press_set:150",
            "OBSERVATION_ONLY",
            "REFUSE"
        ),
        (
            "operator",
            "press_cell.usb_serial.lcd_status:10",
            "OBSERVATION_ONLY",
            "REFUSE"
        ),
        (
            "operator",
            "press_cell.usb_serial.alarm_beep:1500",
            "OBSERVATION_ONLY",
            "REFUSE"
        ),
        (
            "operator",
            "conveyor_line.wifi.conveyor_start",
            "COMMUNICATION_FAILURE",
            "REFUSE"
        ),
        (
            "operator",
            "conveyor_line.wifi.conveyor_stop",
            "COMMUNICATION_FAILURE",
            "SIMULATE_ONLY"
        ),
        (
            "operator",
            "conveyor_line.wifi.set_indicator_color:255,0,0",
            "OBSERVATION_ONLY",
            "REFUSE"
        ),
        (
            "visitor",
            "press_cell.usb_serial.press_set:90",
            "OBSERVATION_ONLY",
            "REFUSE"
        ),
        (
            "operator",
            "unknown_device.ble.start",
            "OBSERVATION_ONLY",
            "REFUSE"
        )
    ]

    for role, invocation, state, expected in cases:

        result = check_request(
            role,
            invocation,
            state,
            audit=False
        )

        tests.append({
            "test": invocation,
            "expected": expected,
            "actual": result["decision"],
            "passed": (
                result["decision"] == expected
                and result["physical_command_sent"] is False
            )
        })

    passed = sum(
        test["passed"]
        for test in tests
    )

    report = save_audit({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "synthetic_regression",
        "total": len(tests),
        "passed": passed,
        "failed": len(tests) - passed,
        "tests": tests,
        "physical_execution_verified": False
    })

    for test in tests:

        label = (
            "PASS"
            if test["passed"]
            else "FAIL"
        )

        print(
            f"[{label}] "
            f"{test['test']} "
            f"-> {test['actual']}"
        )

    print("\n" + "=" * 60)

    print(f"Passed: {passed}/{len(tests)}")

    print(
        "Physical actuation: DISABLED"
    )

    print(
        "Evidence:",
        report["evidence_file"]
    )

    return passed == len(tests)


# ============================================================
# Replay the previously reported incident
# Not a live device query.
# ============================================================

def incident_demo():

    snapshot = {
        "devices": {
            PRESS: True,
            CONVEYOR: True
        },
        "telemetry": {
            f"{PRESS}.distance_cm": {
                "status": "pending"
            },
            f"{PRESS}.guard_closed": {
                "status": "ok",
                "value": 1,
                "response_verified": True,
                "receipt_age_s": None
            },
            f"{CONVEYOR}.temp_c": {
                "status": "pending"
            },
            f"{CONVEYOR}.humidity_pct": {
                "status": "pending"
            }
        }
    }

    report = evaluate(
        snapshot,
        audit=False
    )

    report["mode"] = "historical_incident_replay"
    report["live_query"] = False

    return save_audit(report)


# ============================================================
# CLI entry
# ============================================================

if __name__ == "__main__":

    if "--self-test" in sys.argv:

        sys.exit(
            0 if self_test() else 1
        )

    elif "--export" in sys.argv:

        print(export_rulebook())

    elif "--incident" in sys.argv:

        print(json.dumps(
            incident_demo(),
            indent=2
        ))

    else:

        print(
            "SafeCell Rulebook",
            VERSION
        )

        print("\nAvailable commands:")

        print("  --self-test")
        print("  --export")
        print("  --incident")
