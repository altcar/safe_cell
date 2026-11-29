
"""
SafeCell V3.5.0 - Rulebook Integration

Integrates:
- Rulebook V2.0
- Existing factory monitor
- Verified MCP simulation
- Rich CLI
- Authenticated REST API

No physical actuation.
No automatic telemetry requests.
No automatic rule registration.
"""

import asyncio
import math
import time

from fastapi import Depends
from pydantic import BaseModel, Field

from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ai_backend import rulebook_v2 as rb


VERSION = "3.5.0"

SIMULATION_ROLE = "operator"

# A proposed local role, not an authenticated
# MDP operator identity.

DEVICES = rb.DEVICES


HELP = """
/rulebook
/rulebook status
/rulebook explain
/rulebook test
/rulebook incident
/rulebook export
/rulebook check <invocation>
/rulebook simulate <invocation>

Local assessment and simulation only.
Physical actuation is disabled.
"""


# ============================================================
# Utility functions
# ============================================================

def finite(value):

    return (
        type(value) in (int, float)
        and math.isfinite(value)
    )


def find_entry(container, name, identity_keys):

    if isinstance(container, dict):

        entry = container.get(name)

        if isinstance(entry, dict):
            return entry

        container = list(container.values())

    if isinstance(container, list):

        matches = [
            entry for entry in container
            if isinstance(entry, dict)
            and any(
                entry.get(key) == name
                for key in identity_keys
            )
        ]

        if len(matches) == 1:
            return matches[0]

    return None


def find_device(snapshot, device_id):

    for key in (
        "devices",
        "hardware_inventory",
        "device_status",
        "device_statuses"
    ):

        device = find_entry(
            snapshot.get(key),
            device_id,
            ("device_id", "id")
        )

        if device is not None:
            return device

    return None


def find_sample(device, name):

    for key in (
        "telemetry",
        "samples",
        "readings"
    ):

        sample = find_entry(
            device.get(key),
            name,
            ("telemetry", "name")
        )

        if sample is not None:
            return sample

    return None


# ============================================================
# Factory snapshot adapter
# ============================================================

def convert_sample(sample):

    if not isinstance(sample, dict):

        return {
            "status": "missing"
        }

    error = str(
        sample.get("error") or ""
    )

    error_lower = error.lower()

    status = str(
        sample.get("status") or ""
    ).lower()

    # Preserve actual communication errors.

    if (
        "already pending" in error_lower
        or status == "pending"
    ):

        return {
            "status": "pending",
            "error": error
        }

    if (
        "timeout" in error_lower
        or "timed out" in error_lower
        or status == "timeout"
    ):

        return {
            "status": "timeout",
            "error": error
        }

    # Use verified observations only.
    # Never infer validity from a numeric value.

    verified = (
        sample.get(
            "usable_for_observation"
        ) is True
        or (
            sample.get("valid") is True
            and sample.get(
                "response_received"
            ) is True
        )
    )

    age = sample.get("receipt_age_s")

    if not finite(age):

        age = sample.get(
            "received_age_s"
        )

    # The previous monitor uses a local
    # monotonic receipt timestamp.

    if not finite(age):

        received = sample.get(
            "received_monotonic"
        )

        if finite(received):

            age = (
                time.monotonic() - received
            )

    # Support the earlier sample-view format.
    # Use age_s only when the monitor explicitly
    # marks this sample usable.

    if (
        not finite(age)
        and sample.get(
            "usable_for_observation"
        ) is True
    ):

        age = sample.get("age_s")

    if not finite(age) or age < 0:
        age = None

    return {
        "status": "ok" if verified else "error",
        "value": (
            sample.get("value")
            if verified else None
        ),
        "response_verified": verified,
        "receipt_age_s": age,

        # Local receipt age does not establish
        # independent source freshness.
        "source_freshness_verified": False,

        "error": error or None
    }


def build_rulebook_snapshot(monitor):

    raw = monitor.factory_snapshot()

    if not isinstance(raw, dict):
        raw = {}

    active = bool(monitor.active)

    snapshot = {
        "devices": {},
        "telemetry": {}
    }

    mapping_warnings = []

    if not active:

        mapping_warnings.append(
            "Factory monitor is stopped. "
            "No cached telemetry is accepted as current."
        )

    for device_id, contract in DEVICES.items():

        device = find_device(
            raw,
            device_id
        )

        if device is None:

            mapping_warnings.append(
                f"{device_id}: snapshot entry not found"
            )

        available = (
            active
            and isinstance(device, dict)
            and device.get("status")
                == "BROKER_LISTED"
            and device.get("adapter")
                == contract["adapter"]
            and device.get("address_match")
                is not False
            and raw.get("inventory_recent")
                is not False
        )

        snapshot["devices"][device_id] = (
            available
        )

        for telemetry in contract["telemetry"]:

            key = f"{device_id}.{telemetry}"

            if not available:

                snapshot["telemetry"][key] = {
                    "status": "unavailable"
                }

                continue

            sample = find_sample(
                device,
                telemetry
            )

            if sample is None:

                mapping_warnings.append(
                    f"{key}: sample mapping unavailable"
                )

            snapshot["telemetry"][key] = (
                convert_sample(sample)
            )

    return snapshot, {
        "monitor_active": active,
        "snapshot_keys": list(raw.keys()),
        "mapping_warnings": mapping_warnings,
        "source": "cached_factory_monitor",
        "live_query": False
    }


# ============================================================
# Rulebook safety assessment
# ============================================================

def assess_factory(monitor, audit=True):

    snapshot, metadata = (
        build_rulebook_snapshot(monitor)
    )

    report = rb.evaluate(
        snapshot,
        audit=False
    )

    report.update({
        "integration_version": VERSION,
        "source": metadata["source"],
        "live_query": False,
        "monitor_active": (
            metadata["monitor_active"]
        ),
        "mapping_warnings": (
            metadata["mapping_warnings"]
        ),
        "snapshot_keys": (
            metadata["snapshot_keys"]
        ),
        "emergency_stop_verified": False,
        "physical_safe_state_verified": False,
        "physical_execution_verified": False,
        "automatic_actuation": False
    })

    if audit:
        return rb.save_audit(report)

    return report


# ============================================================
# Local invocation precheck
# ============================================================

def check_invocation(
    invocation,
    monitor
):

    assessment = assess_factory(
        monitor,
        audit=True
    )

    result = rb.check_request(
        role=SIMULATION_ROLE,
        invocation=invocation,
        safety_state=assessment["state"],
        audit=False
    )

    result.update({
        "integration_version": VERSION,
        "safety_state": assessment["state"],
        "safety_evidence": assessment.get(
            "evidence_file"
        ),
        "role_authenticated": False,
        "physical_command_sent": False,
        "machine_permitted": False
    })

    return rb.save_audit(result)


# ============================================================
# Local precheck + real MDP simulation
# ============================================================

async def simulate_invocation(
    invocation,
    monitor,
    execute_verified
):

    local = check_invocation(
        invocation,
        monitor
    )

    report = {
        "integration_version": VERSION,
        "timestamp": rb.timestamp(),
        "mode": "rulebook_mdp_simulation",
        "invocation": invocation,
        "safety_state": local["safety_state"],
        "local_decision": local["decision"],
        "local_reason": local["reason"],
        "local_evidence": local.get(
            "evidence_file"
        ),
        "broker_called": False,
        "broker_verified": False,
        "broker_decision": None,
        "broker_evidence": None,
        "physical_command_sent": False,
        "machine_permitted": False,
        "execution_authorised": False
    }

    # A local refusal never reaches the broker
    # through this guarded simulation path.

    if local["decision"] not in {
        "SIMULATE_ONLY",
        "HOLD"
    }:

        report["result"] = "LOCAL_REFUSAL"

        return rb.save_audit(report)

    report["broker_called"] = True

    try:

        mcp_report = await execute_verified(
            "simulate_invocation",
            {
                "invocation": invocation
            },
            source="rulebook_guarded_simulation"
        )

        report["broker_evidence"] = (
            mcp_report.get("evidence_file")
        )

        records = mcp_report.get(
            "tool_calls",
            []
        )

        if (
            not isinstance(records, list)
            or len(records) != 1
        ):

            raise RuntimeError(
                "Unexpected MCP report structure"
            )

        record = records[0]

        data = record.get("result")

        verified = (
            isinstance(data, dict)
            and record.get("response_verified")
                is True
            and record.get("success")
                is True
            and record.get("name")
                == "simulate_invocation"
            and record.get("arguments", {}).get(
                "invocation"
            ) == invocation
            and data.get("status")
                == "simulated"
            and data.get("sent")
                is False
            and data.get("would") in {
                "send",
                "hold",
                "refuse",
                "cannot"
            }
            and data.get(
                "invocation",
                invocation
            ) == invocation
        )

        if not verified:

            report["result"] = (
                "BROKER_RESPONSE_UNVERIFIED"
            )

            report["error"] = (
                "Simulation response could not "
                "be verified."
            )

            report["physical_command_sent"] = None

            return rb.save_audit(report)

        report["broker_verified"] = True

        report["broker_decision"] = (
            data["would"].upper()
        )

        report["broker_reason"] = (
            record.get("decision_reason")
        )

        report["result"] = (
            "VERIFIED_SIMULATION"
        )

        # A SEND decision remains hypothetical.

        if (
            local["decision"] == "HOLD"
            and data["would"] == "send"
        ):

            report["policy_disagreement"] = True

            report["result"] = (
                "LOCAL_BROKER_POLICY_MISMATCH"
            )

    except Exception as exc:

        report["result"] = (
            "SIMULATION_ERROR"
        )

        report["error"] = type(exc).__name__

        report["physical_command_sent"] = None

    return rb.save_audit(report)


# ============================================================
# Rich display
# ============================================================

def state_color(state):

    if state in {
        "DANGER_REPORTED",
        "EMERGENCY_STOP_REPORTED",
        "COMMUNICATION_FAILURE",
        "SENSOR_FAULT",
        "LEASE_EXPIRED",
        "REFUSE",
        "LOCAL_REFUSAL"
    }:

        return "red"

    if state in {
        "WARNING",
        "HOLD",
        "BROKER_RESPONSE_UNVERIFIED"
    }:

        return "yellow"

    return "cyan"


def show_rules(console):

    table = Table(
        title="SAFECELL RULEBOOK V2.0",
        header_style="bold cyan"
    )

    table.add_column("Rule ID")
    table.add_column("Description")

    for rule_id, description in rb.RULES.items():

        table.add_row(
            Text(rule_id, style="cyan"),
            Text(description)
        )

    console.print(table)

    console.print(
        Panel(
            Text(HELP.strip()),
            title="RULEBOOK COMMANDS",
            border_style="cyan"
        )
    )


def show_assessment(console, report):

    state = report["state"]

    table = Table.grid(
        padding=(0, 2)
    )

    table.add_column(style="dim")
    table.add_column()

    for key, value in [
        ("Integration version", VERSION),
        ("Safety state", state),
        ("Mode", report["mode"]),
        ("Source", report.get(
            "source", "offline"
        )),
        ("Live query", "NO"),
        ("Startup permission", "NOT GRANTED"),
        ("Automatic restart", "DISABLED"),
        ("Physical safety", "NOT VERIFIED"),
        ("Actions executed", "0")
    ]:

        table.add_row(
            key,
            Text(str(value))
        )

    console.print(
        Panel(
            table,
            title="RULEBOOK SAFETY ASSESSMENT",
            border_style=state_color(state)
        )
    )

    telemetry = Table(
        title="Telemetry Observations",
        header_style="bold cyan"
    )

    telemetry.add_column("Interface")
    telemetry.add_column("Value")
    telemetry.add_column("Quality")

    for name, sample in report.get(
        "observations", {}
    ).items():

        quality = sample["quality"]

        value = sample.get("value")

        telemetry.add_row(
            Text(name),
            Text(
                str(value)
                if value is not None
                else "UNAVAILABLE"
            ),
            Text(
                quality,
                style=(
                    "cyan"
                    if quality == "RECENT_RESPONSE"
                    else "yellow"
                )
            )
        )

    console.print(telemetry)

    rules = Table(
        title="Triggered Safety Rules",
        header_style="bold cyan"
    )

    rules.add_column("Rule")
    rules.add_column("Reason")

    for finding in report.get(
        "triggered_rules", []
    ):

        rules.add_row(
            Text(finding["rule_id"]),
            Text(finding["detail"])
        )

    if report.get("triggered_rules"):
        console.print(rules)

    recommendations = report.get(
        "recommendations",
        []
    )

    if recommendations:

        console.print(
            Panel(
                Text(
                    "\n".join(recommendations)
                    + "\n\nRecommendations only."
                    + "\nNo actions executed."
                ),
                title="RECOMMENDED ACTIONS",
                border_style="yellow"
            )
        )

    for warning in report.get(
        "mapping_warnings", []
    ):

        console.print(
            Text(warning, style="yellow")
        )

    console.print(
        Text(
            "Evidence: "
            + str(report.get("evidence_file")),
            style="dim"
        )
    )


def show_decision(console, report):

    table = Table.grid(
        padding=(0, 2)
    )

    table.add_column(style="dim")
    table.add_column()

    fields = [
        ("Invocation", report.get("invocation")),
        ("Safety state", report.get("safety_state")),
        (
            "Local decision",
            report.get("local_decision")
            or report.get("decision")
        ),
        (
            "Local reason",
            report.get("local_reason")
            or report.get("reason")
        ),
        ("MDP called", report.get("broker_called")),
        ("MDP verified", report.get("broker_verified")),
        ("MDP decision", report.get("broker_decision")),
        ("Result", report.get("result")),
        ("Execution authorised", "NO"),
        (
            "Physical command sent",
            "NO"
            if report.get("physical_command_sent")
                is False
            else "UNVERIFIED"
        )
    ]

    for key, value in fields:

        if value is not None:

            table.add_row(
                key,
                Text(str(value))
            )

    decision = (
        report.get("local_decision")
        or report.get("decision")
    )

    console.print(
        Panel(
            table,
            title="RULEBOOK INVOCATION DECISION",
            border_style=state_color(decision)
        )
    )

    if report.get("policy_disagreement"):

        console.print(
            Text(
                "Local and broker policy disagree. "
                "Operator review required.",
                style="bold red"
            )
        )

    console.print(
        Text(
            "Evidence: "
            + str(report.get("evidence_file")),
            style="dim"
        )
    )


# ============================================================
# Terminal command router
# ============================================================

async def handle(
    message,
    monitor,
    execute_verified,
    console
):

    parts = message.strip().split(
        maxsplit=2
    )

    if (
        not parts
        or parts[0].lower() != "/rulebook"
    ):

        return False, None

    command = (
        parts[1].lower()
        if len(parts) > 1
        else "help"
    )

    if command in {"help", "list"}:

        show_rules(console)

        return True, {
            "version": VERSION,
            "rules": rb.RULES
        }

    if command in {"status", "explain"}:

        report = assess_factory(monitor)

        show_assessment(
            console,
            report
        )

        return True, report

    if command == "incident":

        report = rb.incident_demo()

        show_assessment(
            console,
            report
        )

        return True, report

    if command == "test":

        passed = await asyncio.to_thread(
            rb.self_test
        )

        return True, {
            "mode": "offline_regression",
            "passed": passed
        }

    if command == "export":

        path = rb.export_rulebook()

        console.print(
            Text(
                f"Rulebook exported: {path}",
                style="green"
            )
        )

        return True, {
            "export_file": str(path)
        }

    if command in {"check", "simulate"}:

        if len(parts) != 3:

            console.print(
                Text(
                    f"Usage: /rulebook {command} "
                    "<invocation>",
                    style="yellow"
                )
            )

            return True, None

        invocation = parts[2].strip()

        if command == "check":

            report = check_invocation(
                invocation,
                monitor
            )

        else:

            with console.status(
                "Evaluating Rulebook "
                "and MDP policy..."
            ):

                report = await simulate_invocation(
                    invocation,
                    monitor,
                    execute_verified
                )

        show_decision(
            console,
            report
        )

        return True, report

    console.print(
        Text(
            "Unknown Rulebook command.\n"
            + HELP.strip(),
            style="yellow"
        )
    )

    return True, None


# ============================================================
# REST API integration
# ============================================================

class InvocationRequest(BaseModel):

    invocation: str = Field(
        min_length=1,
        max_length=512
    )


def install_api(
    app,
    monitor,
    execute_verified,
    verify_api_key
):

    auth = [
        Depends(verify_api_key)
    ]

    @app.get(
        "/api/rulebook",
        dependencies=auth
    )
    async def get_rulebook():

        return {
            "integration_version": VERSION,
            "rulebook_version": rb.VERSION,
            "rules": rb.RULES,
            "devices": rb.DEVICES,
            "roles": rb.ROLES,
            "role_authenticated": False,
            "physical_actuation": False
        }

    @app.get(
        "/api/rulebook/status",
        dependencies=auth
    )
    async def get_rulebook_status():

        return assess_factory(
            monitor
        )

    @app.post(
        "/api/rulebook/check",
        dependencies=auth
    )
    async def rulebook_check(
        request: InvocationRequest
    ):

        return check_invocation(
            request.invocation,
            monitor
        )

    @app.post(
        "/api/rulebook/simulate",
        dependencies=auth
    )
    async def rulebook_simulation(
        request: InvocationRequest
    ):

        return await simulate_invocation(
            request.invocation,
            monitor,
            execute_verified
        )

    @app.get(
        "/api/rulebook/incident",
        dependencies=auth
    )
    async def rulebook_incident():

        return rb.incident_demo()

    app.openapi_schema = None
