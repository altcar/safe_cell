
"""
SafeCell Industrial AI V3.5.0
Unified Telemetry & Rulebook

Features:
    - Qwen 3.5 conversation
    - Verified MCP gateway
    - USB Serial and Wi-Fi integration
    - Hardware JSON recognition
    - Wi-Fi connect / disconnect / reconnect
    - Contract validation compatibility
    - Manual telemetry fault protection
    - Rulebook integration
    - Factory monitoring
    - Rich terminal
    - REST API

Physical actuation remains disabled.
"""

import asyncio
import json
import sys
import time

from datetime import datetime, timezone

import uvicorn

from fastapi import Depends
from pydantic import BaseModel, Field

from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ai_backend import v34 as previous
from ai_backend import rulebook_v2 as rb
from ai_backend import rulebook_bridge
from ai_backend import telemetry_parser


# ============================================================
# 01. Configuration
# ============================================================

VERSION = "3.5.0"

PRESS = "press_cell"
CONVEYOR = "conveyor_line"

WIFI_ADDRESS = "192.168.1.50:3333"

MODEL = "qwen3.5:35b"

WIFI_READ_INTERVAL = 2.5

# Manual observations expire after this period
# for the monitoring startup precheck.

STARTUP_TEST_MAX_AGE = 120

base = getattr(previous, "base", previous)

core = previous.core
legacy = previous.legacy
assistant = previous.assistant
factory = previous.factory
monitor = previous.monitor

console = previous.console

app = previous.app

MODEL = getattr(previous, "MODEL", MODEL)

DEVICES = {
    PRESS: {
        "adapter": "usb_serial",
        "telemetry": [
            "distance_cm",
            "guard_closed"
        ]
    },
    CONVEYOR: {
        "adapter": "wifi",
        "address": WIFI_ADDRESS,
        "telemetry": [
            "temp_c",
            "humidity_pct"
        ]
    }
}

# Shared manual telemetry state.
# This does not clear broker-side pending requests.

TELEMETRY_LOCK = asyncio.Lock()

TELEMETRY_FAULTS = {}

LAST_SUCCESS = {}

LAST_WIFI_READ = None

ORIGINAL_EXECUTE = core.execute_verified

ORIGINAL_VERIFY = core.verify_response

app.title = "SafeCell Industrial AI V3.5"
app.version = VERSION
app.openapi_schema = None

core.VERSION = VERSION
assistant.VERSION = VERSION

rulebook_bridge.VERSION = VERSION


# ============================================================
# 02. Common utilities
# ============================================================

def timestamp():

    return datetime.now(timezone.utc).isoformat()


def clean(data):

    return legacy.redact(
        factory.clean(data)
    )


def save_evidence(report):

    report = clean(report)

    result = core.save_evidence(report)

    # Compatible with helpers that either return
    # the report or mutate the original dictionary.

    if isinstance(result, dict):
        return result

    if isinstance(result, str):
        report.setdefault(
            "evidence_file",
            result
        )

    return report


def show_panel(title, content, color="cyan"):

    if isinstance(content, str):
        content = Text(content)

    console.print(
        Panel(
            content,
            title=title,
            border_style=color
        )
    )


def show_error(message):

    show_panel(
        "REQUEST NOT COMPLETED",
        str(legacy.redact(str(message))),
        "red"
    )


def show_raw(data):

    show_panel(
        "RAW RESPONSE",
        json.dumps(
            clean(data),
            indent=2,
            ensure_ascii=False,
            default=str
        )
    )


def key_value_table(fields):

    table = Table.grid(
        padding=(0, 2)
    )

    table.add_column(style="dim")
    table.add_column()

    for key, value in fields:

        table.add_row(
            Text(str(key)),
            Text(str(value))
        )

    return table


# ============================================================
# 03. Startup banner
# ============================================================

def show_banner():

    console.clear()

    table = key_value_table([
        ("Version", VERSION),
        ("Model", MODEL),
        ("Architecture", "USB + Wi-Fi"),
        ("Arduino", PRESS),
        ("ESP32", CONVEYOR),
        ("ESP32 address", WIFI_ADDRESS),
        ("AI conversation", "ENABLED"),
        ("Verified MCP", "ENABLED"),
        ("Hardware JSON", "SUPPORTED"),
        ("Rulebook", "V2.0 ENABLED"),
        ("Factory monitor", "AVAILABLE"),
        ("Wi-Fi management", "ENABLED"),
        ("Manual fault protection", "ENABLED"),
        ("Physical actuation", "DISABLED")
    ])

    show_panel(
        "SAFECELL INDUSTRIAL AI",
        table
    )

    console.print(
        "[dim]Type /help for commands.[/dim]"
    )

    console.print(
        "[dim]Type Connect ESP32 "
        "to connect Bluetooth.[/dim]"
    )


# ============================================================
# 04. Contract verification compatibility
# ============================================================

def verify_response_v35(
    tool,
    args,
    data,
    is_error
):

    original = ORIGINAL_VERIFY(
        tool,
        args,
        data,
        is_error
    )

    if tool != "get_device_contract":
        return original

    if is_error:
        return original

    if not isinstance(data, dict):
        return original

    if data.get("error"):
        return original

    if data.get("status") != "ok":
        return original

    expected_device = args.get(
        "device_id"
    )

    if data.get("device_id") != expected_device:
        return original

    contract = data.get("contract")

    if not isinstance(contract, dict):
        return original

    device = contract.get("device")

    capabilities = contract.get(
        "capabilities"
    )

    if not isinstance(device, dict):
        return original

    if device.get("device_id") != expected_device:
        return original

    if not isinstance(capabilities, list):
        return original

    if not capabilities:
        return original

    names = []

    for capability in capabilities:

        if not isinstance(capability, dict):
            return original

        name = capability.get("name")

        if not isinstance(name, str) or not name:
            return original

        if capability.get("kind") not in {
            "action",
            "telemetry"
        }:
            return original

        names.append(name)

    if len(set(names)) != len(names):
        return original

    result = dict(original)

    result.update({
        "response_verified": True,
        "success": True,
        "error": None,

        # Structural validation is not
        # cryptographic signature verification.

        "contract_structure_verified": True,
        "contract_signature_verified": False
    })

    return result


core.verify_response = verify_response_v35


# ============================================================
# 05. Telemetry fault protection
# ============================================================

def telemetry_key(device_id, name):

    return f"{device_id}.{name}"


def validate_interface(device_id, name):

    return (
        device_id in DEVICES
        and name in DEVICES[device_id]["telemetry"]
    )


def blocked_report(tool, args, reason):

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "local_request_block",
        "status": "blocked",
        "mcp_connected": False,
        "mcp_session_open": False,
        "mcp_attempted": False,
        "mcp_used": False,
        "tool_count": 0,
        "response_count": 0,
        "successful_tools": 0,
        "failed_tools": 0,
        "blocked_tools": 1,
        "tool_calls": [],
        "requested_tool": tool,
        "arguments": args,
        "error": reason,
        "reply": reason,
        "physical_execution_verified": False,
        "machine_permitted": False
    })


def extract_record(report):

    if not isinstance(report, dict):
        return {}

    records = report.get("tool_calls", [])

    if not isinstance(records, list):
        return {}

    if len(records) != 1:
        return {}

    if not isinstance(records[0], dict):
        return {}

    return records[0]


def extract_error(report):

    record = extract_record(report)

    data = record.get("result")

    errors = [
        report.get("error"),
        record.get("error")
    ]

    if isinstance(data, dict):
        errors.append(data.get("error"))

    return " | ".join(
        str(error)
        for error in errors
        if error
    )


def update_telemetry_state(key, report):

    record = extract_record(report)

    error = extract_error(report)

    error_lower = error.lower()

    if "already pending" in error_lower:

        TELEMETRY_FAULTS[key] = {
            "state": "PENDING",
            "error": error,
            "timestamp": timestamp()
        }

        LAST_SUCCESS.pop(key, None)

    elif (
        "timed out" in error_lower
        or "timeout" in error_lower
    ):

        TELEMETRY_FAULTS[key] = {
            "state": "TIMEOUT",
            "error": error,
            "timestamp": timestamp()
        }

        LAST_SUCCESS.pop(key, None)

    elif (
        record.get("response_verified") is True
        and record.get("success") is True
        and record.get("response_received") is True
    ):

        LAST_SUCCESS[key] = time.monotonic()

    else:

        LAST_SUCCESS.pop(key, None)


async def execute_verified_v35(
    tool,
    args,
    source="v35"
):

    global LAST_WIFI_READ

    if tool != "pull_telemetry":

        return await ORIGINAL_EXECUTE(
            tool,
            args,
            source=source
        )

    device_id = args.get("device_id")

    name = args.get("telemetry")

    if not validate_interface(device_id, name):

        return blocked_report(
            tool,
            args,
            "Unknown telemetry interface."
        )

    key = telemetry_key(
        device_id,
        name
    )

    async with TELEMETRY_LOCK:

        if monitor.active:

            return blocked_report(
                tool,
                args,
                "Factory monitor is active. "
                "Stop it before manual telemetry reads."
            )

        if key in TELEMETRY_FAULTS:

            fault = TELEMETRY_FAULTS[key]

            return blocked_report(
                tool,
                args,
                f"{key} is locally suspended: "
                f"{fault['state']}. "
                "Resolve the broker or hardware issue "
                "before using /telemetry reset."
            )

        if device_id == CONVEYOR:

            if LAST_WIFI_READ is not None:

                elapsed = (
                    time.monotonic()
                    - LAST_WIFI_READ
                )

                remaining = (
                    WIFI_READ_INTERVAL
                    - elapsed
                )

                if remaining > 0:
                    await asyncio.sleep(
                        remaining
                    )

        try:

            report = await ORIGINAL_EXECUTE(
                tool,
                args,
                source=source
            )

        finally:

            if device_id == CONVEYOR:

                LAST_WIFI_READ = (
                    time.monotonic()
                )

        if not isinstance(report, dict):

            LAST_SUCCESS.pop(key, None)

            raise RuntimeError(
                "Unexpected MCP evidence format."
            )

        update_telemetry_state(
            key,
            report
        )

        return report


# Used by deterministic request routing.
# Existing monitor polling remains inherited.

core.execute_verified = execute_verified_v35


# ============================================================
# 06. Hardware JSON recognition
# ============================================================

def show_parsed_telemetry(result):

    if result.get("status") != "ok":

        show_error(
            result.get("error")
            or "Invalid telemetry"
        )

        return

    table = key_value_table([
        ("Configured device", result.get("device_id")),
        ("Adapter", result.get("adapter")),
        ("Telemetry", result.get("telemetry")),
        (
            "Value",
            f"{result.get('value')} "
            f"{result.get('unit') or ''}"
        ),
        ("Interpretation", result.get("interpretation")),
        ("Source format", result.get("source_format")),
        ("Input source", result.get("input_source")),
        ("Device identity", "NOT VERIFIED"),
        ("Source freshness", "NOT VERIFIED"),
        ("Physical accuracy", "NOT VERIFIED"),
        ("Machine permission", "NOT GRANTED")
    ])

    show_panel(
        "PARSED TELEMETRY",
        table
    )


def parse_manual_json(raw):

    results = []

    parser = (
        telemetry_parser.TelemetryStreamParser()
    )

    results.extend(
        parser.feed(raw + "\n")
    )

    for result in results:

        result["input_source"] = (
            "manual_json_input"
        )

        result["live_query"] = False
        result["mcp_verified"] = False

        show_parsed_telemetry(result)

    if not results:

        show_error(
            "No complete telemetry message found."
        )

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "manual_json_recognition",
        "live_query": False,
        "mcp_verified": False,
        "results": results,
        "machine_permitted": False
    })


def hardware_candidates(raw):

    # Inspect only recognised payload formats.
    # Do not fabricate a successful MCP response.

    if isinstance(raw, dict):

        if (
            raw.get("status") == "error"
            or raw.get("error")
        ):

            return []

        if raw.get("type") == "telemetry":
            return [raw]

        if raw.get("type") == "text":

            content = raw.get("text")

            if isinstance(content, str):

                return hardware_candidates(
                    content
                )

        return []

    if isinstance(raw, str):

        candidates = []

        for line in raw.splitlines():

            try:
                data = json.loads(line)

            except json.JSONDecodeError:
                continue

            if isinstance(data, dict):

                if (
                    data.get("type") == "telemetry"
                    and data.get("status") != "error"
                    and not data.get("error")
                ):

                    candidates.append(data)

        return candidates

    if isinstance(raw, list):

        candidates = []

        for item in raw[:100]:

            if isinstance(item, dict):

                if item.get("type") == "telemetry":

                    if not item.get("error"):

                        if item.get("status") != "error":

                            candidates.append(item)

                elif item.get("type") == "text":

                    text = item.get("text")

                    if isinstance(text, str):

                        candidates.extend(
                            hardware_candidates(text)
                        )

        return candidates

    return []


def inspect_mcp_hardware_json(report):

    record = extract_record(report)

    if record.get("name") != "pull_telemetry":
        return []

    if record.get("response_received") is not True:
        return []

    raw = record.get("result")

    if isinstance(raw, dict):

        if (
            raw.get("status") == "error"
            or raw.get("error")
        ):

            return []

    args = record.get("arguments", {})

    expected_device = args.get("device_id")

    expected_name = args.get("telemetry")

    if not validate_interface(
        expected_device,
        expected_name
    ):

        return []

    results = []

    for candidate in hardware_candidates(raw):

        result = telemetry_parser.parse_telemetry(
            candidate,
            expected_device=expected_device,
            expected_name=expected_name
        )

        result["input_source"] = (
            "mcp_hardware_payload"
        )

        result["mcp_verified"] = False

        result["machine_permitted"] = False

        results.append(result)

    return results


def show_mcp_report(report):

    if report.get("status") == "blocked":

        show_error(report.get("error"))

        return

    base.show_reply(report)

    parsed = inspect_mcp_hardware_json(
        report
    )

    if parsed:

        for result in parsed:

            show_parsed_telemetry(result)

        console.print(
            "[yellow]Hardware JSON recognised. "
            "Original MCP verification is unchanged."
            "[/yellow]"
        )

        report["parsed_hardware_telemetry"] = (
            parsed
        )

        save_evidence({
            "version": VERSION,
            "timestamp": timestamp(),
            "mode": "hardware_json_diagnostic",
            "mcp_evidence_file": report.get(
                "evidence_file"
            ),
            "parsed_results": parsed,
            "machine_permitted": False
        })


# ============================================================
# 07. Single telemetry read
# ============================================================

async def read_telemetry(device_id, name):

    if not validate_interface(device_id, name):

        show_error(
            f"Unknown telemetry: {device_id}.{name}"
        )

        return None

    with console.status(
        f"Reading {device_id}.{name}..."
    ):

        report = await execute_verified_v35(
            "pull_telemetry",
            {
                "device_id": device_id,
                "telemetry": name
            },
            source="v35_manual_telemetry"
        )

    show_mcp_report(report)

    return report


def show_telemetry_faults():

    table = Table(
        title="MANUAL TELEMETRY FAULTS",
        header_style="bold cyan"
    )

    table.add_column("Interface")
    table.add_column("State")
    table.add_column("Reason")

    for key, fault in TELEMETRY_FAULTS.items():

        table.add_row(
            Text(key),
            Text(
                fault["state"],
                style="red"
            ),
            Text(fault["error"])
        )

    if TELEMETRY_FAULTS:

        console.print(table)

    else:

        console.print(
            "[cyan]No locally recorded telemetry faults."
            "[/cyan]"
        )

    console.print(
        "[dim]Local fault state does not establish "
        "broker or hardware health.[/dim]"
    )

    return {
        "mode": "manual_telemetry_faults",
        "faults": dict(TELEMETRY_FAULTS)
    }


async def reset_telemetry_fault(device_id, name):

    if not validate_interface(device_id, name):

        show_error(
            "Invalid telemetry interface."
        )

        return None

    if monitor.active:

        show_error(
            "Stop factory monitoring first."
        )

        return None

    key = telemetry_key(
        device_id,
        name
    )

    console.print(
        "[yellow]This clears only the local suspension. "
        "It does not clear MDP pending requests."
        "[/yellow]"
    )

    confirmation = await asyncio.to_thread(
        console.input,
        "Confirm broker/hardware recovery (yes/no): "
    )

    if confirmation.strip().lower() != "yes":

        console.print("Cancelled.")

        return None

    async with TELEMETRY_LOCK:

        TELEMETRY_FAULTS.pop(
            key,
            None
        )

        LAST_SUCCESS.pop(
            key,
            None
        )

    console.print(
        f"[cyan]Local suspension cleared: {key}[/cyan]"
    )

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "local_fault_reset",
        "interface": key,
        "broker_pending_cleared": False,
        "hardware_recovery_verified": False
    })


# ============================================================
# 08. MCP tool and inventory queries
# ============================================================

async def call_management_tool(
    session,
    tool,
    arguments
):

    result = await session.call_tool(
        tool,
        arguments=arguments
    )

    data = legacy.parse_tool_result(
        result
    )

    if result.isError:

        raise RuntimeError(
            str(clean(data))
        )

    if isinstance(data, dict):

        if (
            data.get("status") in {
                "error",
                "denied",
                "rejected"
            }
            or data.get("error")
        ):

            raise RuntimeError(
                str(clean(data))
            )

    return data


async def show_tools():

    async with asyncio.timeout(30):

        async with factory.quiet_mdp_session() as (
            session,
            info
        ):

            response = await session.list_tools()

    table = Table(
        title="AVAILABLE MCP TOOLS",
        header_style="bold cyan"
    )

    table.add_column("ID")
    table.add_column("Tool")
    table.add_column("Description")

    tools = []

    for i, tool in enumerate(
        response.tools,
        start=1
    ):

        description = tool.description or ""

        table.add_row(
            str(i),
            Text(tool.name),
            Text(description.split("\n")[0])
        )

        tools.append({
            "name": tool.name,
            "description": description,
            "schema": tool.inputSchema
        })

    console.print(table)

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "mcp_tool_discovery",
        "tools": tools
    })


async def get_inventory(session):

    data = await call_management_tool(
        session,
        "list_connected_devices",
        {}
    )

    if not isinstance(data, dict):

        raise RuntimeError(
            "Invalid inventory response."
        )

    if data.get("status") != "ok":

        raise RuntimeError(
            "Inventory unavailable."
        )

    devices = data.get("devices")

    if not isinstance(devices, list):

        raise RuntimeError(
            "Invalid device inventory."
        )

    return devices


def find_ble_device(devices):

    matches = [
        device
        for device in devices
        if isinstance(device, dict)
        and device.get("device_id") == CONVEYOR
    ]

    if len(matches) > 1:

        raise RuntimeError(
            "Duplicate ESP32 device identity."
        )

    if not matches:
        return None

    device = matches[0]

    if device.get("adapter") != "wifi":

        raise RuntimeError(
            "ESP32 adapter mismatch."
        )

    address = device.get("address")

    if isinstance(address, str):

        if address.upper() != WIFI_ADDRESS.upper():

            raise RuntimeError(
                "ESP32 address mismatch."
            )

    return device


async def ble_status():

    async with asyncio.timeout(30):

        async with factory.quiet_mdp_session() as (
            session,
            info
        ):

            devices = await get_inventory(
                session
            )

    device = find_ble_device(devices)

    address = (
        device.get("address")
        if device else None
    )

    address_verified = (
        isinstance(address, str)
        and address.upper()
            == WIFI_ADDRESS.upper()
    )

    report = {
        "version": VERSION,
        "timestamp": timestamp(),
        "device_id": CONVEYOR,
        "expected_address": WIFI_ADDRESS,
        "status": (
            "BROKER_LISTED"
            if device else "NOT_LISTED"
        ),
        "address_verified": address_verified,
        "physical_health_verified": False,
        "device": device
    }

    table = key_value_table([
        ("Device", CONVEYOR),
        ("Expected address", WIFI_ADDRESS),
        ("Status", report["status"]),
        (
            "MAC identity",
            "MATCHED"
            if address_verified
            else "NOT VERIFIED"
        ),
        ("Physical health", "NOT VERIFIED")
    ])

    show_panel(
        "BLUETOOTH STATUS",
        table
    )

    return save_evidence(report)


# ============================================================
# 09. Wi-Fi management
# ============================================================

async def ble_operation(operation):

    if operation not in {
        "connect",
        "disconnect"
    }:

        raise ValueError(
            "Invalid Wi-Fi operation."
        )

    if monitor.active:

        show_error(
            "Stop factory monitoring first."
        )

        return False

    console.print(
        Text(
            f"Wi-Fi operation: {operation}\n"
            f"Device: {CONVEYOR}\n"
            f"Address: {WIFI_ADDRESS}\n\n"
            "Confirm device ownership, authorisation "
            "and a safely stopped hardware state.",
            style="yellow"
        )
    )

    confirmation = await asyncio.to_thread(
        console.input,
        "Continue? (yes/no): "
    )

    if confirmation.strip().lower() != "yes":

        console.print("Cancelled.")

        return False

    async with TELEMETRY_LOCK:

        async with asyncio.timeout(45):

            async with factory.quiet_mdp_session() as (
                session,
                info
            ):

                devices = await get_inventory(
                    session
                )

                existing = find_ble_device(
                    devices
                )

                if operation == "connect":

                    if existing is not None:

                        console.print(
                            "[yellow]Device already listed. "
                            "Use /wifi reconnect if authorised."
                            "[/yellow]"
                        )

                        return True

                    tool = "connect_device"

                    arguments = {
                        "adapter": "wifi",
                        "address": WIFI_ADDRESS
                    }

                else:

                    if existing is None:

                        console.print(
                            "Device not listed."
                        )

                        return True

                    tool = "disconnect_device"

                    arguments = {
                        "device_id": CONVEYOR
                    }

                response = (
                    await call_management_tool(
                        session,
                        tool,
                        arguments
                    )
                )

                show_raw(response)

                updated = await get_inventory(
                    session
                )

                device = find_ble_device(
                    updated
                )

                verified = (
                    device is not None
                    if operation == "connect"
                    else device is None
                )

    for name in DEVICES[CONVEYOR]["telemetry"]:

        LAST_SUCCESS.pop(
            telemetry_key(CONVEYOR, name),
            None
        )

    save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "manual_ble_management",
        "operation": operation,
        "device_id": CONVEYOR,
        "address": WIFI_ADDRESS,
        "response": response,
        "broker_inventory_verified": verified,
        "physical_health_verified": False,
        "machine_permitted": False
    })

    if verified:

        console.print(
            f"[green]Wi-Fi {operation}: "
            "broker inventory verified.[/green]"
        )

    else:

        console.print(
            f"[yellow]Wi-Fi {operation}: "
            "not verified.[/yellow]"
        )

    console.print(
        "[dim]Existing telemetry faults are retained. "
        "Reconnection does not prove recovery.[/dim]"
    )

    return verified


async def ble_reconnect():

    disconnected = await ble_operation(
        "disconnect"
    )

    if not disconnected:

        return False

    console.print(
        "[cyan]ESP32 removed from broker inventory. "
        "Reconnect when the device is ready.[/cyan]"
    )

    return await ble_operation(
        "connect"
    )


# ============================================================
# 10. Device telemetry tests
# ============================================================

async def test_device(device_id):

    if device_id not in DEVICES:

        show_error("Unknown device.")

        return None

    if monitor.active:

        show_error(
            "Stop factory monitoring first."
        )

        return None

    tests = []

    for name in DEVICES[device_id]["telemetry"]:

        report = await read_telemetry(
            device_id,
            name
        )

        if report is None:
            break

        record = extract_record(report)

        valid = (
            record.get("response_verified") is True
            and record.get("success") is True
            and record.get("response_received") is True
        )

        data = record.get("result")

        value = (
            data.get("value")
            if valid and isinstance(data, dict)
            else None
        )

        tests.append({
            "telemetry": name,
            "status": "PASS" if valid else "FAIL",
            "value": value,
            "error": extract_error(report),
            "evidence_file": report.get(
                "evidence_file"
            )
        })

        # Do not continue reading a device
        # immediately after a failed request.

        if not valid:

            console.print(
                "[yellow]Device test suspended "
                "after failed telemetry.[/yellow]"
            )

            break

    tested = {
        item["telemetry"]
        for item in tests
    }

    for name in DEVICES[device_id]["telemetry"]:

        if name not in tested:

            tests.append({
                "telemetry": name,
                "status": "SKIP",
                "value": None,
                "error": "Previous request failed"
            })

    table = Table(
        title=f"TELEMETRY TEST: {device_id}",
        header_style="bold cyan"
    )

    table.add_column("Interface")
    table.add_column("Value")
    table.add_column("Result")

    for item in tests:

        status = item["status"]

        table.add_row(
            Text(item["telemetry"]),
            Text(
                str(item["value"])
                if item["value"] is not None
                else "UNAVAILABLE"
            ),
            Text(
                status,
                style=(
                    "green"
                    if status == "PASS"
                    else "yellow"
                    if status == "SKIP"
                    else "red"
                )
            )
        )

    console.print(table)

    return save_evidence({
        "version": VERSION,
        "timestamp": timestamp(),
        "mode": "device_telemetry_test",
        "device_id": device_id,
        "tests": tests,
        "source_freshness_verified": False,
        "physical_health_verified": False,
        "machine_permitted": False
    })


# ============================================================
# 11. Factory monitoring
# ============================================================

def monitoring_precheck():

    blockers = []

    now = time.monotonic()

    for device_id, config in DEVICES.items():

        for name in config["telemetry"]:

            key = telemetry_key(
                device_id,
                name
            )

            if key in TELEMETRY_FAULTS:

                blockers.append(
                    f"{key}: "
                    f"{TELEMETRY_FAULTS[key]['state']}"
                )

                continue

            last = LAST_SUCCESS.get(key)

            if last is None:

                blockers.append(
                    f"{key}: manual test required"
                )

            elif (
                now - last
                > STARTUP_TEST_MAX_AGE
            ):

                blockers.append(
                    f"{key}: manual test expired"
                )

    return blockers


async def start_factory():

    if monitor.active:

        snapshot = monitor.factory_snapshot()

        base.show_factory(snapshot)

        return snapshot

    blockers = monitoring_precheck()

    if blockers:

        show_panel(
            "MONITOR START INHIBITED",
            "\n".join(blockers)
            + "\n\nRun /arduino test and /wifi test first.",
            "yellow"
        )

        return {
            "status": "blocked",
            "blockers": blockers,
            "machine_permitted": False
        }

    await monitor.start()

    snapshot = monitor.factory_snapshot()

    base.show_factory(snapshot)

    return snapshot


async def stop_factory():

    await monitor.stop()

    snapshot = monitor.factory_snapshot()

    base.show_factory(snapshot)

    return snapshot


def show_factory_status():

    snapshot = monitor.factory_snapshot()

    base.show_factory(snapshot)

    return snapshot


def show_history():

    rows = monitor.recent_history(20)

    table = Table(
        title="RECENT FACTORY TELEMETRY",
        header_style="bold cyan"
    )

    for column in [
        "Cycle",
        "Device",
        "Telemetry",
        "Value",
        "Status"
    ]:

        table.add_column(column)

    for row in rows:

        valid = row.get("valid") is True

        table.add_row(
            Text(str(row.get("cycle"))),
            Text(str(row.get("device_id"))),
            Text(str(row.get("telemetry"))),
            Text(
                str(row.get("value"))
                if valid else "UNAVAILABLE"
            ),
            Text(
                "VALID" if valid else "INVALID",
                style="cyan" if valid else "yellow"
            )
        )

    console.print(table)

    return rows


# ============================================================
# 12. Rulebook integration
# ============================================================

async def handle_rulebook(message):

    return await rulebook_bridge.handle(
        message,
        monitor,
        execute_verified_v35,
        console
    )


# ============================================================
# 13. System status
# ============================================================

def show_system_status():

    table = key_value_table([
        ("Version", VERSION),
        ("Model", MODEL),
        (
            "Factory monitor",
            "ACTIVE"
            if monitor.active
            else "STOPPED"
        ),
        (
            "Manual telemetry faults",
            len(TELEMETRY_FAULTS)
        ),
        ("Rulebook", rb.VERSION),
        ("Hardware JSON parser", "ENABLED"),
        ("Automatic restart", "DISABLED"),
        ("Physical actuation", "DISABLED"),
        ("Machine startup permission", "NOT GRANTED")
    ])

    show_panel(
        "SYSTEM STATUS",
        table
    )

    return {
        "version": VERSION,
        "monitor_active": bool(monitor.active),
        "telemetry_faults": dict(
            TELEMETRY_FAULTS
        ),
        "machine_permitted": False
    }


# ============================================================
# 14. Help
# ============================================================

HELP = """
GENERAL

  /help
  /status
  /tools
  /raw
  /clear
  exit

DEVICE DISCOVERY

  /devices
  /adapters
  /scan
  /contract press_cell
  /contract conveyor_line
  /capabilities press_cell
  /capabilities conveyor_line

WI-FI

  Connect ESP32
  /connect wifi
  /connect wifi 192.168.1.50:3333
  /wifi status
  /wifi disconnect
  /wifi reconnect
  /wifi contract
  /wifi scan
  /wifi test

ARDUINO

  /arduino test

TELEMETRY

  /telemetry press_cell distance_cm
  /telemetry press_cell guard_closed
  /telemetry conveyor_line temp_c
  /telemetry conveyor_line humidity_pct
  /telemetry faults
  /telemetry reset <device> <name>

HARDWARE JSON

  /json
  /json <JSON message>
  Paste a JSON object directly

FACTORY

  /factory start
  /factory status
  /factory history
  /factory export
  /factory stop

SAFETY

  /interlock
  /interlock draft
  /interlock test
  /approval
  /simulate <invocation>

RULEBOOK

  /rulebook
  /rulebook status
  /rulebook explain
  /rulebook test
  /rulebook incident
  /rulebook export
  /rulebook check <invocation>
  /rulebook simulate <invocation>

All physical actuation is disabled.
"""


# ============================================================
# 15. Terminal
# ============================================================

async def terminal():

    history = []
    last_report = None

    show_banner()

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

            command = message.lower()

            if command in {
                "exit",
                "quit",
                "/exit"
            }:

                break

            try:

                # --------------------------------------------
                # General commands
                # --------------------------------------------

                if command == "/help":

                    show_panel(
                        "COMMAND REFERENCE",
                        HELP.strip()
                    )

                    continue

                if command == "/clear":

                    history.clear()

                    last_report = None

                    show_banner()

                    continue

                if command == "/raw":

                    if last_report is None:

                        console.print(
                            "No previous report."
                        )

                    else:

                        show_raw(last_report)

                    continue

                if command == "/status":

                    last_report = show_system_status()

                    continue

                if command == "/tools":

                    last_report = await show_tools()

                    continue

                # --------------------------------------------
                # Hardware JSON input
                # --------------------------------------------

                if message.startswith("{"):

                    last_report = parse_manual_json(
                        message
                    )

                    continue

                if command.startswith("/json "):

                    last_report = parse_manual_json(
                        message[6:]
                    )

                    continue

                if command == "/json":

                    console.print(
                        "Paste hardware JSON. "
                        "Type done to finish."
                    )

                    lines = []

                    while True:

                        line = await asyncio.to_thread(
                            console.input,
                            "[cyan]JSON[/cyan] > "
                        )

                        if line.strip().lower() == "done":

                            break

                        if line.strip():
                            lines.append(line)

                    last_report = parse_manual_json(
                        "\n".join(lines)
                    )

                    continue

                # --------------------------------------------
                # Rulebook
                # --------------------------------------------

                handled, report = (
                    await handle_rulebook(message)
                )

                if handled:

                    if report is not None:
                        last_report = report

                    continue

                # --------------------------------------------
                # Bluetooth management
                # --------------------------------------------

                if command in {
                    "connect esp32",
                    "connect bluetooth",
                    "connect ble",
                    "/wifi connect",
                    "/connect ble",
                    f"/connect wifi {WIFI_ADDRESS.lower()}"
                }:

                    connected = await ble_operation(
                        "connect"
                    )

                    last_report = {
                        "operation": "connect",
                        "broker_inventory_verified": connected
                    }

                    continue

                if command.startswith("/connect"):

                    show_error(
                        "Only the configured ESP32 "
                        "address is supported."
                    )

                    continue

                if command == "/wifi disconnect":

                    disconnected = await ble_operation(
                        "disconnect"
                    )

                    last_report = {
                        "operation": "disconnect",
                        "broker_inventory_verified": disconnected
                    }

                    continue

                if command == "/wifi reconnect":

                    connected = await ble_reconnect()

                    last_report = {
                        "operation": "reconnect",
                        "broker_inventory_verified": connected
                    }

                    continue

                if command in {
                    "/wifi status",
                    "check esp32",
                    "check bluetooth"
                }:

                    last_report = await ble_status()

                    continue

                if command == "/wifi contract":

                    message = (
                        f"/contract {CONVEYOR}"
                    )

                elif command == "/wifi scan":

                    message = "/scan"

                # --------------------------------------------
                # Device tests
                # --------------------------------------------

                if command == "/arduino test":

                    last_report = await test_device(
                        PRESS
                    )

                    continue

                if command == "/wifi test":

                    last_report = await test_device(
                        CONVEYOR
                    )

                    continue

                if command == "/telemetry faults":

                    last_report = (
                        show_telemetry_faults()
                    )

                    continue

                if command.startswith(
                    "/telemetry reset "
                ):

                    parts = message.split()

                    if len(parts) != 4:

                        show_error(
                            "Usage: /telemetry reset "
                            "<device> <name>"
                        )

                        continue

                    last_report = (
                        await reset_telemetry_fault(
                            parts[2],
                            parts[3]
                        )
                    )

                    continue

                if command.startswith("/telemetry "):

                    parts = message.split()

                    if len(parts) != 3:

                        show_error(
                            "Usage: /telemetry "
                            "<device> <name>"
                        )

                        continue

                    last_report = await read_telemetry(
                        parts[1],
                        parts[2]
                    )

                    continue

                # --------------------------------------------
                # Factory
                # --------------------------------------------

                if command in {
                    "/factory start",
                    "/monitor start",
                    "start monitoring",
                    "start factory monitoring"
                }:

                    last_report = await start_factory()

                    continue

                if command in {
                    "/factory",
                    "/factory status",
                    "/monitor status",
                    "show factory status"
                }:

                    last_report = show_factory_status()

                    continue

                if command in {
                    "/factory stop",
                    "/monitor stop",
                    "stop monitoring",
                    "stop factory monitoring"
                }:

                    last_report = await stop_factory()

                    continue

                if command == "/factory history":

                    last_report = show_history()

                    continue

                if command == "/factory export":

                    path = getattr(
                        monitor,
                        "csv_path",
                        None
                    )

                    show_panel(
                        "CSV EVIDENCE",
                        str(path)
                        if path is not None
                        else "No CSV available."
                    )

                    continue

                # --------------------------------------------
                # Interlock
                # --------------------------------------------

                if command in {
                    "/interlock",
                    "/interlock status",
                    "analyse factory safety",
                    "analyze factory safety"
                }:

                    last_report = (
                        base.interlock_status()
                    )

                    base.show_interlock(
                        last_report
                    )

                    continue

                if command == "/interlock draft":

                    with console.status(
                        "Generating disabled rule draft..."
                    ):

                        last_report = (
                            await base.generate_interlock_draft()
                        )

                    show_raw(last_report)

                    continue

                if command == "/interlock test":

                    with console.status(
                        "Running policy simulations..."
                    ):

                        last_report = (
                            await base.safety_regression()
                        )

                    base.show_regression(
                        last_report
                    )

                    continue

                if command == "/approval":

                    with console.status(
                        "Checking approval policy..."
                    ):

                        last_report = (
                            await base.approval_check()
                        )

                    show_raw(last_report)

                    continue

                # --------------------------------------------
                # Existing verified MCP + AI
                # --------------------------------------------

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

                show_mcp_report(last_report)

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
                            "content": last_report.get(
                                "answer",
                                last_report.get(
                                    "reply",
                                    ""
                                )
                            )
                        }
                    ])

                    history = history[-12:]

            except (EOFError, KeyboardInterrupt):

                console.print(
                    "[yellow]Operation cancelled.[/yellow]"
                )

            except Exception as exc:

                show_error(
                    str(exc)
                    or type(exc).__name__
                )

    finally:

        await monitor.stop()

        console.print(
            "\n[dim]SafeCell session ended.[/dim]"
        )


# ============================================================
# 16. REST API
# ============================================================

class JSONRequest(BaseModel):

    raw: str = Field(
        min_length=1,
        max_length=8192
    )


class TelemetryRequest(BaseModel):

    device_id: str = Field(
        min_length=1,
        max_length=64
    )

    telemetry: str = Field(
        min_length=1,
        max_length=64
    )


AUTH = [
    Depends(legacy.verify_api_key)
]


@app.get(
    "/api/v35/status",
    dependencies=AUTH
)
async def api_v35_status():

    return {
        "version": VERSION,
        "model": MODEL,
        "monitor_active": bool(monitor.active),
        "telemetry_faults": dict(
            TELEMETRY_FAULTS
        ),
        "machine_permitted": False,
        "physical_actuation": False
    }


@app.post(
    "/api/v35/json/parse",
    dependencies=AUTH
)
async def api_v35_parse(request: JSONRequest):

    parser = (
        telemetry_parser.TelemetryStreamParser()
    )

    results = parser.feed(
        request.raw + "\n"
    )

    return {
        "version": VERSION,
        "mode": "manual_json_recognition",
        "live_query": False,
        "mcp_verified": False,
        "results": results,
        "machine_permitted": False
    }


@app.post(
    "/api/v35/telemetry",
    dependencies=AUTH
)
async def api_v35_telemetry(
    request: TelemetryRequest
):

    report = await execute_verified_v35(
        "pull_telemetry",
        {
            "device_id": request.device_id,
            "telemetry": request.telemetry
        },
        source="v35_api_telemetry"
    )

    report["parsed_hardware_telemetry"] = (
        inspect_mcp_hardware_json(report)
    )

    return clean(report)


@app.get(
    "/api/v35/telemetry/faults",
    dependencies=AUTH
)
async def api_v35_faults():

    return {
        "faults": dict(TELEMETRY_FAULTS),
        "broker_pending_cleared": False,
        "machine_permitted": False
    }


@app.post(
    "/api/v35/factory/start",
    dependencies=AUTH
)
async def api_v35_factory_start():

    if monitor.active:

        return monitor.factory_snapshot()

    blockers = monitoring_precheck()

    if blockers:

        return {
            "status": "blocked",
            "blockers": blockers,
            "machine_permitted": False
        }

    await monitor.start()

    return monitor.factory_snapshot()


@app.post(
    "/api/v35/factory/stop",
    dependencies=AUTH
)
async def api_v35_factory_stop():

    await monitor.stop()

    return monitor.factory_snapshot()


# Avoid duplicate registration when V3.4
# already installed the Rulebook API.

existing_paths = {
    getattr(route, "path", "")
    for route in app.routes
}

if "/api/rulebook" not in existing_paths:

    rulebook_bridge.install_api(
        app=app,
        monitor=monitor,
        execute_verified=execute_verified_v35,
        verify_api_key=legacy.verify_api_key
    )

app.openapi_schema = None


# ============================================================
# 17. Application entry point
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
