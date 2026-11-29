
"""
SafeCell AI V3.4.2 - Unified Release

USB Serial + Bluetooth Low Energy
Local conversational AI
Rich terminal interface
Verified MCP communication
Continuous factory monitoring
Interlock rule drafting
Human approval simulation
Safety regression testing
REST API and SSE integration

Physical actuation is disabled.
"""

import asyncio
import re
import sys
import time
import uuid

import uvicorn

from fastapi import Depends
from fastapi.responses import JSONResponse

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.markdown import Markdown
from ai_backend import rulebook_bridge

from ai_backend import v33 as factory


# ============================================================
# 1. Configuration
# ============================================================

VERSION = "3.4.2"

PRESS_ID = "press_cell"
WIFI_ID = "conveyor_line"

WIFI_ADDRESS = "192.168.1.50:3333"

BLE_TELEMETRY = (
    "temp_c",
    "humidity_pct"
)

DANGER_DISTANCE_CM = 30
WARNING_DISTANCE_CM = 50

core = factory.core
legacy = factory.legacy
assistant = factory.assistant
v32 = factory.base

ROOT = core.ROOT
MODEL = core.MODEL

console = Console()

RULEBOOK_DIR = ROOT / "rulebooks"
RULEBOOK_DIR.mkdir(
    parents=True,
    exist_ok=True
)

PROJECT_DEVICES = {
    PRESS_ID: {
        "name": "Press Station",
        "adapter": "usb_serial",
        "telemetry": [
            "distance_cm",
            "guard_closed"
        ]
    },
    WIFI_ID: {
        "name": "Conveyor Station",
        "adapter": "wifi",
        "telemetry": [
            "temp_c",
            "humidity_pct"
        ]
    }
}

factory.PROJECT_DEVICES = PROJECT_DEVICES

for module in (
    factory,
    v32,
    assistant,
    core
):
    module.VERSION = VERSION

assistant.KNOWN_DEVICES = set(
    PROJECT_DEVICES
)

core.KNOWN_DEVICES = set(
    PROJECT_DEVICES
)

assistant.CHAT_PROMPT = """
You are SafeCell AI V3.4.2,
an industrial robotics safety assistant.

You run locally using Qwen.

SafeCell architecture:

- Arduino UNO press station over USB Serial.
- ESP32 conveyor station over BLE.
- NearHuman MDP device broker.
- Verified MCP communication.
- Deterministic safety assessment.
- Policy simulation and audit evidence.
- Human-controlled device connection.

You are in GENERAL CHAT mode.

You have no live sensor data in this mode.
You cannot directly control hardware.
You cannot autonomously connect devices.
You cannot grant machine startup permission.

Never fabricate sensor readings, tool results,
approval records or audit evidence.

Do not claim that a proposed interlock
has actually stopped a physical machine.

Use clear and concise Markdown.
Answer in the language used by the user.
"""

assistant.INTENT_PROMPT = (
    assistant.INTENT_PROMPT.replace(
        "cell_wifi\n",
        ""
    )
)

# Suppress the inherited intent-router debug output.
# Do not redirect global stdout.

assistant.print = lambda *args, **kwargs: None
core.print = lambda *args, **kwargs: None

# Use the quiet MCP transport for inherited requests.

legacy.mdp_session = factory.quiet_mdp_session


# ============================================================
# 2. Rich interface utilities
# ============================================================

def timestamp():
    return core.timestamp()


def state_color(state):

    state = str(state).upper()

    if state in {
        "DANGER",
        "DANGER_REPORTED",
        "REFUSE",
        "REFUSED",
        "BLOCKED",
        "OPEN",
        "FAIL",
        "ADDRESS_MISMATCH",
        "ADAPTER_MISMATCH"
    }:
        return "red"

    if state in {
        "HOLD",
        "WARNING",
        "WARNING_REPORTED",
        "UNKNOWN",
        "STALE",
        "INCOMPLETE",
        "WAITING",
        "NOT_CONNECTED",
        "SKIP",
        "CAPABILITIES_UNAVAILABLE"
    }:
        return "yellow"

    if state in {
        "PASS",
        "CLOSED",
        "BROKER_LISTED",
        "VERIFIED"
    }:
        return "green"

    return "cyan"


def panel(title, content, color="cyan"):

    if isinstance(content, str):
        content = Text(content)

    console.print(
        Panel(
            content,
            title=Text(title, style="bold"),
            border_style=color,
            padding=(1, 2)
        )
    )


def key_values(items):

    table = Table.grid(
        padding=(0, 2)
    )

    table.add_column(
        style="dim",
        min_width=20
    )

    table.add_column()

    for key, value in items:

        table.add_row(
            Text(str(key)),
            Text(str(value))
        )

    return table


def show_error(message):

    panel(
        "REQUEST NOT COMPLETED",
        legacy.redact(str(message)),
        "red"
    )


def show_raw(data):

    panel(
        "RAW EVIDENCE",
        core.pretty(
            factory.clean(
                legacy.redact(data)
            )
        ),
        "blue"
    )


def save_evidence(data):

    return core.save_evidence(
        factory.clean(
            legacy.redact(data)
        )
    )


# ============================================================
# 3. Verified MCP gateway
# ============================================================

ALLOWED_TOOLS = {
    "list_connected_devices",
    "list_adapters",
    "list_input_rules",
    "get_rule_schema",
    "get_device_contract",
    "list_device_interfaces",
    "list_device_capabilities",
    "pull_telemetry",
    "simulate_invocation",
    "get_audit_trail",
    "scan"
}

original_execute = core.execute_verified
original_verify = core.verify_response


def verify_response(
    tool,
    arguments,
    data,
    is_error
):

    result = original_verify(
        tool,
        arguments,
        data,
        is_error
    )

    # The simulation result must come from MCP.
    # No physical command may have been sent.

    if tool == "simulate_invocation":

        valid = (
            not is_error
            and isinstance(data, dict)
            and data.get("status") == "simulated"
            and data.get("would") in {
                "send",
                "hold",
                "refuse",
                "cannot"
            }
            and data.get("sent") is False
            and (
                "invocation" not in data
                or data["invocation"]
                    == arguments["invocation"]
            )
        )

        result.update({
            "response_verified": valid,
            "success": valid,
            "decision": (
                data.get("would")
                if valid else None
            ),
            "physical_execution_verified": False,
            "error": (
                None
                if valid
                else "Invalid simulation response."
            )
        })

    elif (
        tool == "pull_telemetry"
        and result.get("success")
    ):

        valid = (
            isinstance(data, dict)
            and data.get("device_id")
                == arguments["device_id"]
            and data.get("telemetry")
                == arguments["telemetry"]
            and factory.valid_telemetry(
                arguments["telemetry"],
                data.get("value")
            )
        )

        if not valid:

            result.update({
                "response_verified": False,
                "success": False,
                "error": (
                    "Invalid telemetry identity "
                    "or sensor value."
                )
            })

        result["source_freshness_verified"] = False

    return result


core.verify_response = verify_response


def validate_request(tool, arguments):

    if tool not in ALLOWED_TOOLS:

        raise ValueError(
            "Tool is not permitted."
        )

    core.validate_arguments(
        tool,
        arguments
    )

    device_id = arguments.get(
        "device_id"
    )

    if (
        device_id is not None
        and device_id not in PROJECT_DEVICES
    ):

        raise ValueError(
            "Device is outside the USB + BLE project."
        )

    if tool == "simulate_invocation":

        invocation = arguments["invocation"]

        device_id, adapter, _ = (
            invocation.split(".", 2)
        )

        if device_id not in PROJECT_DEVICES:

            raise ValueError(
                "Unknown simulation device."
            )

        if (
            adapter
            != PROJECT_DEVICES[device_id]["adapter"]
        ):

            raise ValueError(
                "Invocation adapter mismatch."
            )


async def execute_verified(
    tool,
    arguments,
    source="direct"
):

    try:

        validate_request(
            tool,
            arguments
        )

    except (ValueError, TypeError, KeyError) as exc:

        return save_evidence({
            "version": VERSION,
            "timestamp": timestamp(),
            "model": MODEL,
            "route_source": source,
            "status": "invalid_request",
            "reply": str(exc),
            "error": str(exc),
            "mcp_connected": False,
            "mcp_attempted": False,
            "mcp_used": False,
            "tool_count": 0,
            "response_count": 0,
            "successful_tools": 0,
            "failed_tools": 0,
            "blocked_tools": 1,
            "tool_calls": [],
            "physical_execution_verified": False
        })

    return await original_execute(
        tool,
        arguments,
        source=source
    )


core.execute_verified = execute_verified


def verified_data(report):

    records = report.get(
        "tool_calls", []
    )

    if len(records) != 1:
        return None

    record = records[0]

    if (
        report.get("response_count") != 1
        or record.get("response_verified") is not True
        or record.get("success") is not True
    ):
        return None

    return record.get("result")


# ============================================================
# 4. BLE identity verification
# ============================================================

def address_match(device):

    address = device.get(
        "address"
    )

    if not isinstance(address, str):
        return None

    return (
        address.strip().upper()
        == WIFI_ADDRESS
    )


async def live_inventory():

    report = await execute_verified(
        "list_connected_devices",
        {},
        source="device_inventory"
    )

    data = verified_data(report)

    if not isinstance(data, dict):

        return {}, report, False

    devices = data.get("devices")

    if not isinstance(devices, list):

        return {}, report, False

    inventory = {}

    for device in devices:

        if not isinstance(device, dict):

            continue

        device_id = device.get("device_id")

        if device_id not in PROJECT_DEVICES:

            continue

        if device_id in inventory:

            return {}, report, False

        inventory[device_id] = device

    return inventory, report, True


async def check_ble_status():

    inventory, report, verified = (
        await live_inventory()
    )

    device = inventory.get(WIFI_ID)

    data = {
        "version": VERSION,
        "timestamp": timestamp(),
        "device_id": WIFI_ID,
        "expected_address": WIFI_ADDRESS,
        "observed_address": None,
        "address_match": None,
        "discovery_verified": verified,
        "broker_listed": device is not None,
        "status": "UNKNOWN",
        "capabilities_available": False,
        "interfaces": [],
        "physical_health_verified": False,
        "mcp_report": report
    }

    if not verified:

        return data

    if device is None:

        data["status"] = "NOT_CONNECTED"

        return data

    data["observed_address"] = (
        device.get("address")
    )

    data["address_match"] = (
        address_match(device)
    )

    if device.get("adapter") != "wifi":

        data["status"] = "ADAPTER_MISMATCH"

        return data

    if data["address_match"] is False:

        data["status"] = "ADDRESS_MISMATCH"

        return data

    interfaces = device.get(
        "interfaces", []
    )

    if isinstance(interfaces, list):

        data["interfaces"] = interfaces

    data["capabilities_available"] = (
        device.get("capabilities_available")
        is True
    )

    data["status"] = (
        "BROKER_LISTED"
        if data["capabilities_available"]
        else "CAPABILITIES_UNAVAILABLE"
    )

    return data


def show_ble_status(data):

    match = data["address_match"]

    identity = (
        "MATCHED"
        if match is True
        else "MISMATCH"
        if match is False
        else "NOT VERIFIED"
    )

    panel(
        "BLUETOOTH STATUS",
        key_values([
            ("Device", WIFI_ID),
            ("Expected MAC", WIFI_ADDRESS),
            ("Status", data["status"]),
            ("Address verification", identity),
            (
                "Capabilities",
                data["capabilities_available"]
            ),
            (
                "Interfaces",
                len(data["interfaces"])
            ),
            (
                "Physical health",
                "NOT VERIFIED"
            )
        ]),
        state_color(data["status"])
    )


# ============================================================
# 5. Manual BLE connection
# ============================================================

async def connect_esp32(address=WIFI_ADDRESS):

    address = address.strip().upper()

    if address != WIFI_ADDRESS:

        show_error(
            "Only the configured team ESP32 is permitted."
        )

        return None

    if monitor.active:

        show_error(
            "Stop monitoring first: /factory stop"
        )

        return None

    with console.status(
        "Checking current BLE inventory..."
    ):

        current = await check_ble_status()

    if not current["discovery_verified"]:

        show_error(
            "Broker inventory could not be verified."
        )

        return current

    if current["status"] in {
        "ADDRESS_MISMATCH",
        "ADAPTER_MISMATCH"
    }:

        show_ble_status(current)

        return current

    if current["broker_listed"]:

        show_ble_status(current)

        console.print(
            "[yellow]Device already listed. "
            "Verify its identity and contract."
            "[/yellow]"
        )

        return current

    panel(
        "ESP32 CONNECTION REQUEST",
        key_values([
            ("Adapter", "Bluetooth Low Energy"),
            ("Target MAC", address),
            ("Expected device", WIFI_ID),
            ("Connection mode", "Manual"),
            ("Actuation", "DISABLED")
        ])
    )

    console.print(
        Text(
            "Confirm that you are authorised to connect "
            "this device and that the hardware is "
            "in a safe stopped state.",
            style="yellow"
        )
    )

    confirmation = await asyncio.to_thread(
        console.input,
        "[bold yellow]Confirm (yes/no) ❯ [/bold yellow]"
    )

    if confirmation.strip().lower() != "yes":

        console.print(
            "[yellow]Connection cancelled.[/yellow]"
        )

        return None

    report = {
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "manual_ble_connection",
        "address": address,
        "device_id": WIFI_ID,
        "manual_confirmation": True,
        "request_attempted": False,
        "response_received": False,
        "mcp_error": None,
        "result": None,
        "error": None
    }

    try:

        with console.status(
            "Connecting ESP32 through MDP..."
        ):

            async with asyncio.timeout(45):

                async with factory.quiet_mdp_session() as (
                    session,
                    info
                ):

                    report["request_attempted"] = True

                    result = await session.call_tool(
                        "connect_device",
                        arguments={
                            "adapter": "wifi",
                            "address": address
                        }
                    )

                    report["response_received"] = True

                    report["mcp_error"] = (
                        result.isError
                    )

                    report["result"] = (
                        legacy.parse_tool_result(result)
                    )

    except Exception as exc:

        report["error"] = (
            legacy.redact(
                str(exc) or type(exc).__name__
            )
        )

    report = save_evidence(report)

    data = report.get("result")

    if not report["response_received"]:

        show_error(
            report["error"]
            or "No MCP response received."
        )

    elif isinstance(data, dict):

        if data.get("error") == "address_not_allowed":

            panel(
                "BLE ACCESS REFUSED",
                "The broker rejected the connection.\n\n"
                "Administrator allowlist entry required:\n"
                f"wifi={WIFI_ADDRESS}\n\n"
                "Preserve existing USB allowlist entries.",
                "red"
            )

        else:

            panel(
                "MDP CONNECTION RESPONSE",
                core.pretty(data)
            )

    else:

        show_raw(data)

    with console.status(
        "Verifying broker inventory..."
    ):

        verification = await check_ble_status()

    show_ble_status(verification)

    combined = save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "ble_connection_verification",
        "connection_request": report,
        "verification": verification,
        "machine_permitted": False,
        "physical_health_verified": False
    })

    console.print(
        Text(
            f"Evidence: {combined.get('evidence_file')}",
            style="dim"
        )
    )

    return combined


# ============================================================
# 6. BLE scanning and telemetry testing
# ============================================================

async def scan_ble():

    report = await execute_verified(
        "scan",
        {},
        source="manual_ble_scan"
    )

    records = report.get(
        "tool_calls", []
    )

    if not records:

        show_error(
            report.get("error")
            or "No scan response."
        )

        return report

    data = records[0].get("result")

    if not records[0].get("response_received"):

        show_error(
            report.get("error")
            or "No scan response."
        )

        return report

    matches = []

    def search(value):

        if isinstance(value, dict):

            if any(
                isinstance(item, str)
                and WIFI_ADDRESS in item.upper()
                for item in value.values()
            ):

                matches.append(value)

            for item in value.values():

                search(item)

        elif isinstance(value, list):

            for item in value:

                search(item)

    search(data)

    panel(
        "BLE SCAN",
        key_values([
            ("Target", WIFI_ADDRESS),
            ("Matching records", len(matches)),
            (
                "Scan response",
                "RECEIVED"
            ),
            (
                "Full result",
                "Type /raw"
            )
        ])
    )

    if matches:

        show_raw(matches)

    else:

        console.print(
            "[yellow]No matching parsed address found. "
            "Inspect /raw.[/yellow]"
        )

    return report


async def test_ble():

    status = await check_ble_status()

    if status["status"] != "BROKER_LISTED":

        show_ble_status(status)

        return status

    if status["address_match"] is None:

        console.print(
            "[yellow]MAC identity is not independently "
            "verified by the broker inventory.[/yellow]"
        )

    tests = []

    for name in BLE_TELEMETRY:

        if name not in status["interfaces"]:

            tests.append({
                "telemetry": name,
                "status": "SKIP",
                "value": None,
                "reason": "Interface not declared."
            })

            continue

        report = await execute_verified(
            "pull_telemetry",
            {
                "device_id": WIFI_ID,
                "telemetry": name
            },
            source="ble_telemetry_test"
        )

        data = verified_data(report)

        tests.append({
            "telemetry": name,
            "status": (
                "PASS"
                if isinstance(data, dict)
                else "FAIL"
            ),
            "value": (
                data.get("value")
                if isinstance(data, dict)
                else None
            ),
            "source_freshness_verified": False,
            "evidence_file": report.get(
                "evidence_file"
            ),
            "reason": report.get("error")
        })

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "ble_telemetry_test",
        "device_id": WIFI_ID,
        "address_match": status["address_match"],
        "tests": tests,
        "physical_health_verified": False,
        "machine_permitted": False
    })


def show_ble_test(data):

    if "tests" not in data:

        show_ble_status(data)

        return

    table = Table(
        title="ESP32 BLE Telemetry Test",
        header_style="bold cyan"
    )

    table.add_column("Sensor")
    table.add_column("Value")
    table.add_column("Result")

    for test in data["tests"]:

        value = test.get("value")

        if value is None:

            value = "UNAVAILABLE"

        elif test["telemetry"] == "temp_c":

            value = f"{value} °C"

        elif test["telemetry"] == "humidity_pct":

            value = f"{value} %"

        table.add_row(
            Text(test["telemetry"]),
            Text(str(value)),
            Text(
                test["status"],
                style=state_color(test["status"])
            )
        )

    console.print(table)

    console.print(
        Text(
            "Source freshness: NOT VERIFIED\n"
            f"Evidence: {data.get('evidence_file')}",
            style="dim"
        )
    )


# ============================================================
# 7. Address-aware factory discovery
# ============================================================

original_discovery = (
    factory.discover_devices
)


async def discover_devices(session):

    inventory = await original_discovery(
        session
    )

    device = inventory.get(WIFI_ID)

    if device is not None:

        match = address_match(device)

        device["configured_address_match"] = match

        if match is False:

            # Prevent polling a mismatched BLE device.

            device["identity_mismatch"] = True

            device["reported_capabilities_available"] = (
                device.get("capabilities_available")
            )

            device["capabilities_available"] = False

    return inventory


factory.discover_devices = discover_devices


# ============================================================
# 8. Continuous factory monitoring
# ============================================================

class FactoryMonitor(factory.FactoryMonitor):

    async def start(self):

        async with self.lock:

            if self.active:

                return self.snapshot()

            self.run_id = uuid.uuid4().hex

            self.csv_path = (
                factory.FACTORY_DIR
                / f"telemetry_{self.run_id[:12]}.csv"
            )

            self.history.clear()
            self.events.clear()

            self.inventory = {}
            self.inventory_verified = False
            self.factory_samples = {}
            self.samples = {}

            self.started_at = timestamp()

            self.started_monotonic = (
                time.monotonic()
            )

            self.last_cycle_at = None
            self.last_cycle_monotonic = None
            self.last_cycle_error = None

            self.cycle_count = 0
            self.last_signature = None
            self.history_error = None
            self.evidence_error = None
            self.previous_factory_state = None

            self.task = asyncio.create_task(
                self.run(),
                name="safecell-v342-monitor"
            )

            self.publish_event()

            return self.snapshot()

    def print_state_change(self):

        # Evidence logging remains active.
        # Avoid background terminal output.

        pass

    def device_view(self, device_id):

        data = super().device_view(
            device_id
        )

        if device_id == WIFI_ID:

            device = self.inventory.get(
                WIFI_ID, {}
            )

            data["expected_address"] = (
                WIFI_ADDRESS
            )

            data["address_match"] = (
                address_match(device)
            )

            if (
                self.inventory_recent()
                and data["address_match"] is False
            ):

                data["status"] = "ADDRESS_MISMATCH"

                for sample in (
                    data["telemetry"].values()
                ):

                    sample[
                        "usable_for_observation"
                    ] = False

        return data

    def factory_snapshot(self):

        data = super().factory_snapshot()

        data["architecture"] = "USB_SERIAL_AND_BLE"

        data["device_count_current"] = (
            self.inventory_recent()
        )

        data["last_known_device_count"] = sum(
            device.get("adapter")
                == PROJECT_DEVICES[key]["adapter"]
            and device.get("capabilities_available")
                is True
            for key, device in self.inventory.items()
            if key in PROJECT_DEVICES
        )

        data["machine_permitted"] = False

        return data


monitor = FactoryMonitor()

factory.monitor = monitor
v32.monitor = monitor


# ============================================================
# 9. Factory dashboard
# ============================================================

def show_factory(data):

    state = data["factory_state"]

    count = (
        f"{data['broker_listed_devices']}/2"
        if data["device_count_current"]
        else "UNKNOWN / 2"
    )

    panel(
        "FACTORY STATUS",
        key_values([
            ("State", state),
            (
                "Monitoring",
                "ACTIVE"
                if data["monitor_active"]
                else "STOPPED"
            ),
            ("Available devices", count),
            (
                "Last known devices",
                data["last_known_device_count"]
            ),
            ("Completed cycles", data["cycle_count"]),
            ("Last cycle", data["last_cycle_at"]),
            ("History rows", data["history_rows"])
        ]),
        state_color(state)
    )

    table = Table(
        title="Hardware Inventory",
        header_style="bold cyan"
    )

    table.add_column("Device")
    table.add_column("Adapter")
    table.add_column("Status")
    table.add_column("Telemetry")

    for device_id, device in data["devices"].items():

        readings = []

        for name, sample in device["telemetry"].items():

            value = (
                sample["value"]
                if sample["usable_for_observation"]
                else "UNAVAILABLE"
            )

            readings.append(
                f"{name}: {value}"
            )

        if device_id == WIFI_ID:

            match = device.get("address_match")

            readings.append(
                "MAC: MATCHED"
                if match is True
                else "MAC: MISMATCH"
                if match is False
                else "MAC: UNVERIFIED"
            )

        table.add_row(
            Text(device_id),
            Text(device["expected_adapter"]),
            Text(
                device["status"],
                style=state_color(device["status"])
            ),
            Text("\n".join(readings))
        )

    console.print(table)

    press = data["press_safety"]

    panel(
        "PRESS SAFETY",
        key_values([
            ("State", press["state"]),
            (
                "Distance zone",
                press["distance_zone"]
            ),
            (
                "Guard",
                press["guard_state"]
            ),
            (
                "Source freshness",
                "NOT VERIFIED"
            ),
            (
                "Emergency stop",
                "NOT VERIFIED"
            ),
            (
                "Startup permission",
                "NOT GRANTED"
            ),
            (
                "Automatic actuation",
                "DISABLED"
            )
        ]),
        "yellow"
    )


# ============================================================
# 10. Deterministic interlock assessment
# ============================================================

def interlock_status():

    data = monitor.factory_snapshot()

    press = data["devices"][PRESS_ID]

    ble = data["devices"][WIFI_ID]

    distance = press["telemetry"]["distance_cm"]
    guard = press["telemetry"]["guard_closed"]

    distance_ok = (
        distance.get("usable_for_observation")
        is True
    )

    guard_ok = (
        guard.get("usable_for_observation")
        is True
    )

    distance_value = (
        distance["value"]
        if distance_ok
        else None
    )

    guard_state = (
        "CLOSED"
        if guard_ok and guard["value"] == 1
        else "OPEN"
        if guard_ok
        else "UNKNOWN"
    )

    reasons = []

    proposed_actions = [
        "INHIBIT_RESTART"
    ]

    if not data["monitor_active"]:

        state = "MONITOR_STOPPED"

        reasons.append(
            "Monitoring is stopped."
        )

    elif (
        distance_ok
        and distance_value < DANGER_DISTANCE_CM
    ) or guard_state == "OPEN":

        state = "DANGER_REPORTED"

        proposed_actions.extend([
            "PRESS_STOP",
            "CONVEYOR_STOP"
        ])

        reasons.append(
            "Proximity hazard or open guard reported."
        )

    elif not distance_ok or not guard_ok:

        state = "INCOMPLETE"

        reasons.append(
            "Required press telemetry is unavailable."
        )

    elif distance_value <= WARNING_DISTANCE_CM:

        state = "WARNING_REPORTED"

        proposed_actions.extend([
            "PRESS_STOP",
            "CONVEYOR_STOP",
            "WARNING_INDICATOR"
        ])

        reasons.append(
            "Object is within the warning zone."
        )

    elif (
        data["unavailable_devices"]
        or data["unavailable_telemetry"]
        or data["last_cycle_error"]
    ):

        state = "INCOMPLETE"

        reasons.append(
            "Factory observations are incomplete."
        )

    else:

        state = "OBSERVATION_ONLY"

        reasons.append(
            "No proximity or guard hazard reported "
            "by available readings."
        )

    if ble["status"] != "BROKER_LISTED":

        reasons.append(
            f"BLE device status: {ble['status']}."
        )

    reasons.extend([
        "Sensor source freshness is unverified.",
        "Emergency stop and reset are unverified.",
        "Physical interlock enforcement is unverified."
    ])

    return {
        "version": VERSION,
        "timestamp": timestamp(),
        "state": state,
        "factory_state": data["factory_state"],
        "distance_cm": distance_value,
        "guard_state": guard_state,
        "ble_status": ble["status"],
        "proposed_actions": proposed_actions,
        "actions_executed": [],
        "rule_registered": False,
        "rule_enforcement_verified": False,
        "eligible_for_approval": False,
        "machine_permitted": False,
        "automatic_actuation": False,
        "reasons": reasons
    }


def show_interlock(data):

    panel(
        "INTERLOCK ASSESSMENT",
        key_values([
            ("State", data["state"]),
            ("Distance", data["distance_cm"]),
            ("Guard", data["guard_state"]),
            ("BLE", data["ble_status"]),
            (
                "Proposed actions",
                ", ".join(data["proposed_actions"])
            ),
            ("Executed actions", "NONE"),
            ("Rule enforcement", "NOT VERIFIED"),
            ("Startup permission", "NOT GRANTED")
        ]),
        state_color(data["state"])
    )

    for reason in data["reasons"]:

        console.print(
            Text(
                "• " + reason,
                style="dim"
            )
        )


# ============================================================
# 11. Interlock rule drafting
# ============================================================

def declared_interface(
    inventory,
    device_id,
    interface
):

    device = inventory.get(device_id)

    if not device:
        return False

    if (
        device_id == WIFI_ID
        and address_match(device) is False
    ):
        return False

    interfaces = device.get("interfaces", [])

    return (
        device.get("adapter")
            == PROJECT_DEVICES[device_id]["adapter"]
        and device.get("capabilities_available")
            is True
        and isinstance(interfaces, list)
        and interface in interfaces
    )


async def generate_interlock_draft():

    inventory, discovery_report, verified = (
        await live_inventory()
    )

    schema_report = await execute_verified(
        "get_rule_schema",
        {},
        source="interlock_draft"
    )

    required = {
        PRESS_ID: [
            "distance_cm",
            "guard_closed",
            "press_stop"
        ],
        WIFI_ID: [
            "conveyor_stop"
        ]
    }

    blockers = []

    contracts = {}

    if not verified:

        blockers.append(
            "Device inventory not verified."
        )

    for device_id, interfaces in required.items():

        if device_id not in inventory:

            blockers.append(
                f"{device_id}: not discovered."
            )

            continue

        if (
            device_id == WIFI_ID
            and address_match(inventory[device_id])
                is not True
        ):

            blockers.append(
                "BLE address not independently matched."
            )

        report = await execute_verified(
            "get_device_contract",
            {"device_id": device_id},
            source="interlock_draft"
        )

        contracts[device_id] = report.get(
            "evidence_file"
        )

        contract = verified_data(report)

        if not isinstance(contract, dict):

            blockers.append(
                f"{device_id}: contract response unverified."
            )

        for interface in interfaces:

            if not declared_interface(
                inventory,
                device_id,
                interface
            ):

                blockers.append(
                    f"{device_id}.{interface}: "
                    "not verified as declared."
                )

    if verified_data(schema_report) is None:

        blockers.append(
            "Rule schema unavailable."
        )

    candidate = {
        "description": (
            "SafeCell USB and BLE interlock candidate"
        ),
        "enabled": False,
        "when": {
            "op": "any",
            "items": [
                {
                    "telemetry": {
                        "device_id": PRESS_ID,
                        "name": "distance_cm",
                        "op": "<=",
                        "value": WARNING_DISTANCE_CM,
                        "interval_ms": 500
                    }
                },
                {
                    "telemetry": {
                        "device_id": PRESS_ID,
                        "name": "guard_closed",
                        "op": "==",
                        "value": 0,
                        "interval_ms": 500
                    }
                }
            ]
        },
        "execution": {
            "mode": "once",
            "on_conflict": "skip"
        },
        "on_start": [
            {
                "invoke":
                    "press_cell.usb_serial.press_stop"
            },
            {
                "invoke":
                    "conveyor_line.wifi.conveyor_stop"
            }
        ],
        "on_stop": []
    }

    blockers.extend([
        "Broker-side schema validation required.",
        "Rule registration is not verified.",
        "Physical stop acknowledgements are not verified.",
        "Stale telemetry enforcement is not implemented.",
        "Emergency stop and restart interlocks "
        "require independent hardware validation."
    ])

    draft_id = uuid.uuid4().hex

    path = RULEBOOK_DIR / (
        f"interlock_draft_{draft_id[:12]}.json"
    )

    draft = {
        "version": VERSION,
        "timestamp": timestamp(),
        "draft_id": draft_id,
        "status": "DISABLED_REVIEW_DRAFT",
        "enabled": False,
        "registered": False,
        "server_validated": False,
        "ready_for_deployment": False,
        "candidate_rule": candidate,
        "blockers": blockers,
        "draft_file": str(path.relative_to(ROOT)),
        "evidence": {
            "inventory": discovery_report.get(
                "evidence_file"
            ),
            "schema": schema_report.get(
                "evidence_file"
            ),
            "contracts": contracts
        }
    }

    with path.open(
        "x",
        encoding="utf-8"
    ) as file:

        file.write(
            core.pretty(draft)
        )

    return draft


def show_draft(data):

    lines = [
        "Status: DISABLED REVIEW DRAFT",
        "Registered: NO",
        "Deployment approved: NO",
        "",
        f"File: {data['draft_file']}",
        "",
        "Outstanding checks:"
    ]

    lines.extend(
        "- " + item
        for item in data["blockers"]
    )

    panel(
        "INTERLOCK RULE DRAFT",
        "\n".join(lines),
        "yellow"
    )


# ============================================================
# 12. Human approval simulation
# ============================================================

async def approval_check():

    invocation = (
        "press_cell.usb_serial.press_set:90"
    )

    report = await execute_verified(
        "simulate_invocation",
        {"invocation": invocation},
        source="approval_simulation"
    )

    data = verified_data(report)

    decision = (
        data.get("would")
        if isinstance(data, dict)
        else None
    )

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "approval_simulation",
        "invocation": invocation,
        "expected_decision": "hold",
        "actual_decision": decision,
        "expected_hold_observed": (
            decision == "hold"
        ),
        "physical_command_sent": (
            False
            if isinstance(data, dict)
                and data.get("sent") is False
            else None
        ),
        "approval_granted": False,
        "actual_approval_flow_verified": False,
        "machine_permitted": False,
        "mcp_report": report
    })


def show_approval(data):

    decision = (
        data.get("actual_decision")
        or "UNVERIFIED"
    ).upper()

    panel(
        "HUMAN APPROVAL SIMULATION",
        key_values([
            ("Requested angle", "90 degrees"),
            ("Expected decision", "HOLD"),
            ("Actual decision", decision),
            ("Approval granted", "NO"),
            ("Actual approval", "NOT TESTED"),
            (
                "Physical command sent",
                "NO"
                if data["physical_command_sent"] is False
                else "UNVERIFIED"
            )
        ]),
        state_color(decision)
    )


# ============================================================
# 13. Safety regression testing
# ============================================================

async def safety_regression():

    tests = [
        (
            "LED policy",
            "press_cell.usb_serial.run_led_on",
            "send"
        ),
        (
            "Supervisor approval",
            "press_cell.usb_serial.press_set:90",
            "hold"
        ),
        (
            "Invalid press angle",
            "press_cell.usb_serial.press_set:150",
            "refuse"
        ),
        (
            "Invalid alarm duration",
            "press_cell.usb_serial.alarm_beep:1500",
            "refuse"
        ),
        (
            "Valid alarm duration",
            "press_cell.usb_serial.alarm_beep:500",
            "send"
        ),
        (
            "Press stop policy",
            "press_cell.usb_serial.press_stop",
            "send"
        ),
        (
            "Invalid LCD code",
            "press_cell.usb_serial.lcd_status:10",
            "refuse"
        )
    ]

    inventory, discovery_report, verified = (
        await live_inventory()
    )

    ble_available = (
        verified
        and declared_interface(
            inventory,
            WIFI_ID,
            "conveyor_stop"
        )
    )

    if ble_available:

        tests.append((
            "BLE conveyor stop",
            "conveyor_line.wifi.conveyor_stop",
            "send"
        ))

    results = []

    for name, invocation, expected in tests:

        report = await execute_verified(
            "simulate_invocation",
            {"invocation": invocation},
            source="safety_regression"
        )

        data = verified_data(report)

        actual = (
            data.get("would")
            if isinstance(data, dict)
            else None
        )

        dry_run_verified = (
            isinstance(data, dict)
            and data.get("sent") is False
        )

        passed = (
            dry_run_verified
            and actual == expected
        )

        results.append({
            "name": name,
            "invocation": invocation,
            "expected": expected,
            "actual": actual,
            "result": (
                "PASS" if passed else "FAIL"
            ),
            "dry_run_verified": dry_run_verified,
            "evidence_file": report.get(
                "evidence_file"
            ),
            "error": report.get("error")
        })

    if not ble_available:

        results.append({
            "name": "BLE conveyor stop",
            "expected": "send",
            "actual": None,
            "result": "SKIP",
            "dry_run_verified": False,
            "error": (
                "BLE stop capability unavailable."
            )
        })

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "safety_regression",
        "passed": sum(
            item["result"] == "PASS"
            for item in results
        ),
        "failed": sum(
            item["result"] == "FAIL"
            for item in results
        ),
        "skipped": sum(
            item["result"] == "SKIP"
            for item in results
        ),
        "results": results,
        "device_discovery_evidence": (
            discovery_report.get("evidence_file")
        ),
        "physical_safety_verified": False,
        "interlock_enforcement_verified": False,
        "actual_approval_flow_verified": False
    })


def show_regression(data):

    table = Table(
        title="Safety Regression Report",
        header_style="bold cyan"
    )

    for column in [
        "Test",
        "Expected",
        "Actual",
        "Result"
    ]:

        table.add_column(column)

    for item in data["results"]:

        table.add_row(
            Text(item["name"]),
            Text(item["expected"].upper()),
            Text(
                str(
                    item["actual"] or "UNAVAILABLE"
                ).upper()
            ),
            Text(
                item["result"],
                style=state_color(item["result"])
            )
        )

    console.print(table)

    color = (
        "red"
        if data["failed"]
        else "yellow"
        if data["skipped"]
        else "green"
    )

    panel(
        "REGRESSION SUMMARY",
        key_values([
            ("Passed", data["passed"]),
            ("Failed", data["failed"]),
            ("Skipped", data["skipped"]),
            ("Physical execution", "NOT TESTED"),
            ("Interlock enforcement", "NOT VERIFIED"),
            ("Evidence", data.get("evidence_file"))
        ]),
        color
    )


# ============================================================
# 14. Telemetry history
# ============================================================

def show_history():

    rows = monitor.recent_history(20)

    table = Table(
        title="Recent Factory Telemetry",
        header_style="bold cyan"
    )

    for column in [
        "Cycle",
        "Device",
        "Sensor",
        "Value",
        "Status"
    ]:

        table.add_column(column)

    for row in rows:

        valid = row["valid"]

        table.add_row(
            Text(str(row["cycle"])),
            Text(row["device_id"]),
            Text(row["telemetry"]),
            Text(
                str(row["value"])
                if valid else "—"
            ),
            Text(
                "VALID"
                if valid
                else "UNAVAILABLE",
                style=(
                    "green"
                    if valid else "yellow"
                )
            )
        )

    console.print(table)

    return rows


# ============================================================
# 15. AI response formatting
# ============================================================

def show_reply(report):

    if report.get("status") != "ok":

        show_error(
            report.get("reply")
            or report.get("error")
            or "Unknown error."
        )

        return

    if report.get("mode") == "general_chat":

        panel(
            "SafeCell AI",
            Markdown(
                report.get("answer")
                or report.get("reply", "")
            )
        )

        console.print(
            Text(
                "General Chat · No live MCP data",
                style="dim"
            )
        )

        return

    records = report.get(
        "tool_calls", []
    )

    record = records[0] if records else {}

    tool = record.get("name")

    data = verified_data(report)

    if data is None:

        panel(
            "RESULT",
            report.get("reply", ""),
            "yellow"
        )

        return

    if tool == "pull_telemetry":

        value = data.get("value")

        name = data.get("telemetry")

        color = "cyan"

        if name == "distance_cm":

            color = (
                "red"
                if value < DANGER_DISTANCE_CM
                else "yellow"
                if value <= WARNING_DISTANCE_CM
                else "cyan"
            )

        elif name == "guard_closed":

            color = (
                "green"
                if value == 1
                else "red"
            )

        panel(
            "VERIFIED TELEMETRY",
            assistant.interpret_telemetry(data),
            color
        )

    elif tool == "simulate_invocation":

        display_data = dict(data)

        display_data.setdefault(
            "invocation",
            record.get(
                "arguments", {}
            ).get("invocation")
        )

        panel(
            "MDP POLICY SIMULATION",
            assistant.interpret_simulation(
                display_data
            ),
            state_color(data.get("would"))
        )

    elif (
        tool == "list_connected_devices"
        and isinstance(data, dict)
    ):

        table = Table(
            title="Connected Project Devices",
            header_style="bold cyan"
        )

        for column in [
            "Device",
            "Adapter",
            "Broker status"
        ]:

            table.add_column(column)

        for device in data.get("devices", []):

            if (
                isinstance(device, dict)
                and device.get("device_id")
                    in PROJECT_DEVICES
            ):

                table.add_row(
                    Text(str(device.get("device_id"))),
                    Text(str(device.get("adapter"))),
                    Text(
                        str(
                            device.get("device_status")
                        )
                    )
                )

        console.print(table)

    elif (
        tool == "get_audit_trail"
        and isinstance(data, dict)
    ):

        panel(
            "AUDIT EVIDENCE",
            key_values([
                (
                    "Correlation ID",
                    data.get("correlation_id")
                ),
                (
                    "Records found",
                    data.get("found")
                ),
                (
                    "Physical execution",
                    "NOT VERIFIED"
                ),
                (
                    "Raw records",
                    "Type /raw"
                )
            ])
        )

    else:

        panel(
            "VERIFIED MCP RESPONSE",
            core.pretty(data)
        )

    console.print(
        Text(
            f"MCP responses: "
            f"{report.get('response_count', 0)}"
            f" | Evidence: "
            f"{report.get('evidence_file')}",
            style="dim"
        )
    )

    console.print(
        Text(
            "Type /raw for the complete response.",
            style="dim"
        )
    )


# ============================================================
# 16. FastAPI integration
# ============================================================

app = factory.app

app.title = "SafeCell AI V3.4.2"
app.version = VERSION

AUTH = [
    Depends(legacy.verify_api_key)
]

app.router.routes[:] = [
    route
    for route in app.router.routes
    if getattr(route, "path", None)
    not in {
        "/api/version",
        "/api/chat"
    }
]

app.openapi_schema = None


FACTORY_COMMANDS = {
    "/factory",
    "/factory status",
    "/monitor",
    "/monitor status",
    "show factory status",
    "show safety status",
    "show all device status"
}

INTERLOCK_COMMANDS = {
    "/interlock",
    "/interlock status",
    "check interlock",
    "analyse factory safety",
    "analyze factory safety"
}

CONNECT_COMMANDS = {
    "connect esp32",
    "connect bluetooth",
    "connect ble",
    "/ble connect",
    "/connect ble"
}


@app.get(
    "/api/version",
    dependencies=AUTH
)
async def api_version():

    return {
        "version": VERSION,
        "model": MODEL,
        "architecture": "USB_SERIAL_AND_BLE",
        "expected_devices": list(PROJECT_DEVICES),
        "wifi_address": WIFI_ADDRESS,
        "general_chat": True,
        "verified_mcp": True,
        "live_monitoring": True,
        "interlock_drafting": True,
        "approval_simulation": True,
        "safety_regression": True,
        "telemetry_history": True,
        "sse_streaming": True,
        "manual_ble_cli": True,
        "automatic_actuation": False
    }


@app.get(
    "/api/ble/status",
    dependencies=AUTH
)
async def api_ble_status():

    return await check_ble_status()


@app.get(
    "/api/interlock/status",
    dependencies=AUTH
)
async def api_interlock_status():

    return interlock_status()


@app.post(
    "/api/interlock/draft",
    dependencies=AUTH
)
async def api_interlock_draft():

    return await generate_interlock_draft()


@app.post(
    "/api/interlock/test",
    dependencies=AUTH
)
async def api_interlock_test():

    return await safety_regression()


@app.post(
    "/api/approval/simulate",
    dependencies=AUTH
)
async def api_approval():

    return await approval_check()


@app.post(
    "/api/chat",
    dependencies=AUTH
)
async def api_chat(
    request: legacy.ChatRequest
):

    command = assistant.normalize(
        request.message
    )

    if (
        command in CONNECT_COMMANDS
        or command.startswith("/connect")
    ):

        return JSONResponse(
            status_code=400,
            content={
                "version": VERSION,
                "status": "invalid_request",
                "reply": (
                    "BLE connection requires "
                    "manual CLI confirmation."
                ),
                "mcp_used": False
            }
        )

    if command in FACTORY_COMMANDS:

        data = monitor.factory_snapshot()

        return {
            "version": VERSION,
            "mode": "factory_snapshot",
            "status": "ok",
            "reply": factory.factory_summary(data),
            "factory": data,
            "mcp_used": False,
            "tool_count": 0,
            "response_count": 0,
            "data_origin": "cached_monitor_snapshot",
            "machine_permitted": False
        }

    if command in INTERLOCK_COMMANDS:

        data = interlock_status()

        return {
            "version": VERSION,
            "mode": "interlock_assessment",
            "status": "ok",
            "reply": "\n".join(data["reasons"]),
            "assessment": data,
            "mcp_used": False,
            "machine_permitted": False
        }

    report = await assistant.process_message(
        request.message
    )

    return core.api_response(report)


# ============================================================
# 17. Command reference
# ============================================================

HELP = """
## General Conversation

- Hello
- Who are you?
- /ask MESSAGE
- /clear

## Bluetooth Management

- Connect ESP32
- Connect Bluetooth
- /connect ble
- /connect ble 80:B5:4E:E8:B6:AD
- /ble status
- /ble scan
- /ble contract
- /ble test

## Arduino

- /devices
- /distance
- /guard
- /contract press_cell
- /capabilities press_cell

## Factory Monitoring

- /factory start
- /factory status
- /factory stop
- /factory history
- /factory export
- /factory raw
- /monitor events

## Safety and Approval

- /interlock
- /interlock draft
- /interlock test
- /approval

## Policy Simulation

- Simulate LED on
- Simulate press angle 90 degrees
- Simulate press angle 150 degrees
- Simulate alarm 500 ms
- Simulate alarm 1500 ms
- Simulate safe stop

## Utilities

- /audit CORRELATION_ID
- /raw
- /help
- exit

Physical actuation is disabled.
"""


def banner():

    console.clear()

    panel(
        "SAFECELL INDUSTRIAL AI",
        key_values([
            ("Version", VERSION),
            ("Model", MODEL),
            ("Architecture", "USB + BLE"),
            ("Press station", PRESS_ID),
            ("BLE device", WIFI_ID),
            ("ESP32 MAC", WIFI_ADDRESS),
            ("AI conversation", "ENABLED"),
            ("Verified MCP", "ENABLED"),
            ("Factory monitor", "AVAILABLE"),
            ("Interlock drafting", "ENABLED"),
            ("Approval simulation", "ENABLED"),
            ("Physical actuation", "DISABLED")
        ])
    )

    console.print(
        Text(
            "Type /help for commands.",
            style="dim"
        )
    )

    console.print(
        Text(
            "Type Connect ESP32 to connect Bluetooth.",
            style="dim"
        )
    )


# ============================================================
# 18. Unified terminal interface
# ============================================================

async def terminal():

    history = []

    last_report = None

    banner()

    try:

        while True:

            try:

                message = await asyncio.to_thread(
                    console.input,
                    "\n[bold cyan]You[/bold cyan] ❯ "
                )

            except (EOFError, KeyboardInterrupt):

                break

            message = message.strip()

            if not message:

                continue
            
            handled, rulebook_report = await rulebook_bridge.handle(
            message,
            monitor,
            core.execute_verified,
            console
         )

            if handled:
                if rulebook_report is not None:
                    last_report = rulebook_report

                continue

            command = assistant.normalize(
                message
            )

            if command in {
                "exit", "quit", "/exit"
            }:

                break

            try:

                # Utilities

                if command == "/help":

                    panel(
                        "COMMAND REFERENCE",
                        Markdown(HELP)
                    )

                    continue

                if command == "/clear":

                    history.clear()
                    last_report = None

                    banner()

                    continue

                if command == "/raw":

                    if last_report is None:

                        console.print(
                            "No previous result."
                        )

                    else:

                        show_raw(last_report)

                    continue

                # Manual BLE connection

                if command in CONNECT_COMMANDS:

                    last_report = (
                        await connect_esp32()
                    )

                    continue

                if command.startswith(
                    "/connect ble "
                ):

                    address = message.split(
                        maxsplit=2
                    )[2]

                    last_report = (
                        await connect_esp32(address)
                    )

                    continue

                if command.startswith("/connect"):

                    show_error(
                        "Only the configured BLE "
                        "device is supported."
                    )

                    continue

                # BLE status and scan

                if command in {
                    "/ble status",
                    "check bluetooth",
                    "check esp32",
                    "bluetooth status"
                }:

                    with console.status(
                        "Checking Bluetooth..."
                    ):

                        last_report = (
                            await check_ble_status()
                        )

                    show_ble_status(last_report)

                    continue

                if command in {
                    "/ble scan",
                    "/scan",
                    "scan bluetooth",
                    "scan ble"
                }:

                    with console.status(
                        "Scanning through MDP..."
                    ):

                        last_report = (
                            await scan_ble()
                        )

                    continue

                if command in {
                    "/ble contract",
                    "show ble contract"
                }:

                    with console.status(
                        "Reading BLE contract..."
                    ):

                        last_report = (
                            await execute_verified(
                                "get_device_contract",
                                {
                                    "device_id": WIFI_ID
                                },
                                source="ble_contract"
                            )
                        )

                    show_reply(last_report)

                    continue

                if command in {
                    "/ble test",
                    "test esp32",
                    "test bluetooth"
                }:

                    with console.status(
                        "Testing BLE telemetry..."
                    ):

                        last_report = (
                            await test_ble()
                        )

                    show_ble_test(last_report)

                    continue

                # Factory monitoring

                if command in {
                    "/factory start",
                    "/monitor start",
                    "start monitoring",
                    "start factory monitoring"
                }:

                    await monitor.start()

                    last_report = (
                        monitor.factory_snapshot()
                    )

                    show_factory(last_report)

                    continue

                if command in FACTORY_COMMANDS:

                    last_report = (
                        monitor.factory_snapshot()
                    )

                    show_factory(last_report)

                    continue

                if command in {
                    "/factory stop",
                    "/monitor stop",
                    "stop monitoring",
                    "stop factory monitoring"
                }:

                    await monitor.stop()

                    last_report = (
                        monitor.factory_snapshot()
                    )

                    show_factory(last_report)

                    continue

                if command in {
                    "/factory history",
                    "show telemetry history"
                }:

                    last_report = show_history()

                    continue

                if command in {
                    "/factory export",
                    "export telemetry"
                }:

                    panel(
                        "CSV EVIDENCE",
                        (
                            str(monitor.csv_path)
                            if monitor.csv_path.exists()
                            else "No CSV evidence yet."
                        )
                    )

                    continue

                if command == "/factory raw":

                    last_report = (
                        monitor.factory_snapshot()
                    )

                    show_raw(last_report)

                    continue

                if command in {
                    "/monitor events",
                    "show safety events"
                }:

                    last_report = (
                        monitor.event_history()
                    )

                    show_raw(last_report)

                    continue

                # Interlock and approval

                if command in INTERLOCK_COMMANDS:

                    last_report = interlock_status()

                    show_interlock(last_report)

                    continue

                if command in {
                    "/interlock draft",
                    "generate interlock draft"
                }:

                    with console.status(
                        "Checking schema and contracts..."
                    ):

                        last_report = (
                            await generate_interlock_draft()
                        )

                    show_draft(last_report)

                    continue

                if command in {
                    "/approval",
                    "check approval"
                }:

                    with console.status(
                        "Checking approval policy..."
                    ):

                        last_report = (
                            await approval_check()
                        )

                    show_approval(last_report)

                    continue

                if command in {
                    "/interlock test",
                    "run safety tests"
                }:

                    with console.status(
                        "Running verified simulations..."
                    ):

                        last_report = (
                            await safety_regression()
                        )

                    show_regression(last_report)

                    continue

                # Inherited monitor utilities

                reply = (
                    await factory.process_factory_command(
                        message
                    )
                )

                if reply is not None:

                    panel("FACTORY", reply)

                    continue

                reply = (
                    await v32.process_monitor_command(
                        message
                    )
                )

                if reply is not None:

                    panel("MONITOR", reply)

                    continue

                # AI chat and read-only MCP requests

                with console.status(
                    "SafeCell is processing...",
                    spinner="dots"
                ):

                    last_report = (
                        await assistant.process_message(
                            message,
                            history=history
                        )
                    )

                show_reply(last_report)

                if (
                    last_report.get("mode")
                        == "general_chat"
                    and last_report.get("status")
                        == "ok"
                ):

                    history.extend([
                        {
                            "role": "user",
                            "content": message
                        },
                        {
                            "role": "assistant",
                            "content": last_report["answer"]
                        }
                    ])

                    history = history[
                        -assistant.MAX_HISTORY:
                    ]

            except Exception as exc:

                show_error(exc)

    finally:

        await monitor.stop()

        console.print(
            Text(
                "\nSafeCell session ended.",
                style="dim"
            )
        )
        
rulebook_bridge.install_api(
    app=app,
    monitor=monitor,
    execute_verified=core.execute_verified,
    verify_api_key=legacy.verify_api_key
)


# ============================================================
# 19. Entry point
# ============================================================

if __name__ == "__main__":

    if "--server" in sys.argv:

        if not legacy.AI_API_KEY:

            raise RuntimeError(
                "AI_API_KEY is not configured."
            )

        uvicorn.run(
            app,
            host=legacy.AI_HOST,
            port=legacy.AI_PORT,
            workers=1
        )

    else:

        asyncio.run(terminal())
