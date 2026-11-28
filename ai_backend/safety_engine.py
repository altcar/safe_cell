
import math
import json

from dataclasses import dataclass, asdict
from enum import Enum
from datetime import datetime, timezone


VERSION = "1.0.0"


# Demonstration thresholds only.
DANGER_DISTANCE_CM = 30.0
WARNING_DISTANCE_CM = 50.0
MAX_TELEMETRY_AGE_S = 3.0


class ZoneStatus(str, Enum):

    CLEAR = "CLEAR"
    WARNING = "WARNING"
    DANGER = "DANGER"
    UNKNOWN = "UNKNOWN"
    OFFLINE = "OFFLINE"
    STALE = "STALE"


@dataclass
class SafetyDecision:

    zone_status: str
    distance_cm: float | None
    telemetry_age_s: float | None
    device_online: bool
    warning_required: bool
    eligible_for_approval: bool
    machine_permitted: bool
    reason: str
    timestamp: str


def valid_number(value):

    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def evaluate_zone(
    distance_cm=None,
    telemetry_age_s=None,
    device_online=False
):

    distance = (
        float(distance_cm)
        if valid_number(distance_cm)
        else None
    )

    age = (
        float(telemetry_age_s)
        if valid_number(telemetry_age_s)
        else None
    )

    if device_online is not True:

        status = ZoneStatus.OFFLINE

        reason = (
            "The monitoring device is offline "
            "or its availability is unverified."
        )

    elif age is None or age < 0:

        status = ZoneStatus.UNKNOWN

        reason = (
            "Telemetry freshness cannot be verified."
        )

    elif age > MAX_TELEMETRY_AGE_S:

        status = ZoneStatus.STALE

        reason = (
            "Telemetry exceeded the freshness limit."
        )

    elif distance is None or distance <= 0:

        status = ZoneStatus.UNKNOWN

        reason = (
            "Invalid distance or no ultrasonic echo."
        )

    elif distance < DANGER_DISTANCE_CM:

        status = ZoneStatus.DANGER

        reason = (
            "An object is within the demonstration "
            "danger distance."
        )

    elif distance < WARNING_DISTANCE_CM:

        status = ZoneStatus.WARNING

        reason = (
            "An object is approaching the monitored zone."
        )

    else:

        status = ZoneStatus.CLEAR

        reason = (
            "The distance reading is outside the "
            "demonstration warning threshold. "
            "This does not prove the zone is safe."
        )

    return SafetyDecision(

        zone_status=status.value,

        distance_cm=distance,

        telemetry_age_s=age,

        device_online=device_online is True,

        warning_required=(
            status != ZoneStatus.CLEAR
        ),

        eligible_for_approval=(
            status == ZoneStatus.CLEAR
        ),

        # This module never authorises machinery.
        # Real permission must come from verified
        # MDP policies and independent safeguards.
        machine_permitted=False,

        reason=reason,

        timestamp=datetime.now(
            timezone.utc
        ).isoformat()
    )


def decision_to_dict(decision):

    return asdict(decision)


def run_tests():

    test_cases = [

        ("Clear reading", 100, 0.5, True, "CLEAR"),

        ("Warning zone", 40, 0.5, True, "WARNING"),

        ("Danger zone", 15, 0.5, True, "DANGER"),

        ("No ultrasonic echo", 0, 0.5, True, "UNKNOWN"),

        ("Missing distance", None, 0.5, True, "UNKNOWN"),

        ("Invalid distance", -10, 0.5, True, "UNKNOWN"),

        ("Stale telemetry", 100, 10, True, "STALE"),

        ("Unknown age", 100, None, True, "UNKNOWN"),

        ("Invalid age", 100, -1, True, "UNKNOWN"),

        ("Device offline", 100, 0.5, False, "OFFLINE"),

        ("Invalid NaN", float("nan"), 0.5, True, "UNKNOWN"),

        ("Boolean reading", True, 0.5, True, "UNKNOWN"),

        ("Danger boundary", 30, 0.5, True, "WARNING"),

        ("Clear boundary", 50, 0.5, True, "CLEAR")
    ]

    passed = 0

    print("=" * 60)
    print(f"SAFECELL SAFETY ENGINE V{VERSION}")
    print("=" * 60)

    for name, distance, age, online, expected in test_cases:

        decision = evaluate_zone(
            distance_cm=distance,
            telemetry_age_s=age,
            device_online=online
        )

        success = (
            decision.zone_status == expected
            and decision.machine_permitted is False
        )

        if success:
            passed += 1

        print(
            f"[{'PASS' if success else 'FAIL'}] "
            f"{name:<24} "
            f"Expected: {expected:<10} "
            f"Actual: {decision.zone_status}"
        )

    print("-" * 60)
    print(f"Tests passed: {passed}/{len(test_cases)}")

    if passed != len(test_cases):
        raise SystemExit(1)

    print("\nExample safety decision:")

    decision = evaluate_zone(
        distance_cm=15,
        telemetry_age_s=0.5,
        device_online=True
    )

    print(json.dumps(
        decision_to_dict(decision),
        indent=2
    ))


if __name__ == "__main__":

    run_tests()
