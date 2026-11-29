
"""
SafeCell AI V3.3.0

Multi-device intelligence
Quiet MCP telemetry polling
Unified factory monitoring
Telemetry history and CSV export
Server-Sent Events

Read-only monitoring.
No autonomous physical actuation.
"""

import asyncio
import csv
import io
import json
import math
import sys
import time
import uuid

from collections import deque
from contextlib import asynccontextmanager

import httpx
import uvicorn

from fastapi import Depends, Query, Request
from fastapi.responses import Response, StreamingResponse

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from ai_backend import v32 as base


# ============================================================
# Configuration
# ============================================================

VERSION = "3.3.0"

assistant = base.assistant
core = base.core
legacy = base.legacy

ROOT = core.ROOT
MODEL = core.MODEL

MAX_HISTORY_ROWS = 2000

FACTORY_DIR = ROOT / "logs" / "factory"
FACTORY_DIR.mkdir(parents=True, exist_ok=True)

PROJECT_DEVICES = {
    "press_cell": {
        "name": "Press Station",
        "adapter": "usb_serial",
        "telemetry": [
            "distance_cm",
            "guard_closed"
        ]
    },
    "conveyor_line": {
        "name": "Conveyor and Andon Tower",
        "adapter": "wifi",
        "telemetry": [
            "temp_c",
            "humidity_pct"
        ]
    },
    "cell_wifi": {
        "name": "Wi-Fi Actuator",
        "adapter": "wifi",

        # No confirmed telemetry capabilities yet.
        "telemetry": []
    }
}

CSV_FIELDS = [
    "run_id",
    "cycle",
    "polled_at",
    "received_at",
    "device_id",
    "telemetry",
    "value",
    "source_timestamp",
    "valid",
    "response_received",
    "source_freshness_verified",
    "error"
]


# ============================================================
# Utilities
# ============================================================

def timestamp():
    return base.timestamp()


def clean(data):

    # Prevent invalid numeric values from breaking JSON APIs.

    if isinstance(data, float):
        return data if math.isfinite(data) else None

    if isinstance(data, dict):
        return {
            key: clean(value)
            for key, value in data.items()
        }

    if isinstance(data, (list, tuple)):
        return [clean(value) for value in data]

    return data


def valid_number(value):

    return base.valid_number(value)


def valid_telemetry(name, value):

    if name in ("distance_cm", "guard_closed"):
        return base.valid_telemetry(name, value)

    if name == "temp_c":
        return valid_number(value)

    if name == "humidity_pct":
        return (
            valid_number(value)
            and 0 <= value <= 100
        )

    return False


def empty_sample(device_id, name, error):

    sample = base.empty_sample(name, error)

    sample["device_id"] = device_id

    return sample


# ============================================================
# Quiet MCP transport
# ============================================================

@asynccontextmanager
async def quiet_mdp_session():

    headers = {
        "Authorization": f"Bearer {legacy.MDP_TOKEN}"
    }

    async with httpx.AsyncClient(
        headers=headers,
        timeout=httpx.Timeout(60.0)
    ) as client:

        async with streamable_http_client(
            legacy.MDP_URL,
            http_client=client
        ) as (read, write, _):

            async with ClientSession(
                read,
                write
            ) as session:

                info = await session.initialize()

                yield session, info


# ============================================================
# Device discovery
# ============================================================

async def discover_devices(session):

    result = await session.call_tool(
        "list_connected_devices",
        arguments={}
    )

    data = legacy.parse_tool_result(result)

    if result.isError:
        raise RuntimeError("Device discovery failed.")

    if (
        not isinstance(data, dict)
        or data.get("status") != "ok"
        or not isinstance(data.get("devices"), list)
    ):
        raise RuntimeError(
            "Invalid device discovery response."
        )

    inventory = {}

    for device in data["devices"]:

        if not isinstance(device, dict):
            continue

        device_id = device.get("device_id")

        if device_id not in PROJECT_DEVICES:
            continue

        if device_id in inventory:
            raise RuntimeError(
                "Duplicate project device ID."
            )

        inventory[device_id] = clean(
            legacy.redact(device)
        )

    return inventory


# ============================================================
# Verified multi-device telemetry
# ============================================================

async def read_sample(session, device_id, name, *, validate_payload=None):

    sample = empty_sample(
        device_id,
        name,
        None
    )

    arguments = {
        "device_id": device_id,
        "telemetry": name
    }

    try:

        core.validate_arguments(
            "pull_telemetry",
            arguments
        )

        result = await session.call_tool(
            "pull_telemetry",
            arguments=arguments
        )

        sample["response_received"] = True
        sample["received_at"] = timestamp()

        sample["received_monotonic"] = (
            time.monotonic()
        )

        data = legacy.parse_tool_result(result)

        sample["raw_response"] = clean(
            legacy.redact(data)
        )

        if result.isError:

            sample["error"] = "MCP tool error."

            return sample

        if not isinstance(data, dict):

            sample["error"] = (
                "Invalid telemetry response."
            )

            return sample

        if data.get("status") != "ok":

            sample["error"] = (
                data.get("error")
                or "Telemetry request failed."
            )

            return sample

        if (
            data.get("device_id") != device_id
            or data.get("telemetry") != name
        ):

            sample["error"] = (
                "Telemetry identity mismatch."
            )

            return sample

        value = data.get("value")

        sample["value"] = clean(value)

        sample["source_timestamp"] = clean(
            data.get("timestamp")
        )

        if not valid_telemetry(name, value):

            sample["error"] = (
                "Invalid or missing sensor value."
            )

            return sample

        if validate_payload is not None and not validate_payload(data, device_id, name):
            sample["error"] = "Telemetry parser rejected the sensor payload."
            return sample

        sample["valid"] = True

        return sample

    except Exception as exc:

        sample["error"] = legacy.redact(
            str(exc)
        )

        return sample


def sample_view(sample):

    data = dict(sample)

    received = data.pop(
        "received_monotonic",
        None
    )

    age = (
        max(0.0, time.monotonic() - received)
        if received is not None
        else None
    )

    data["receipt_age_s"] = (
        round(age, 3)
        if age is not None
        else None
    )

    data["recent_response"] = (
        age is not None
        and age <= base.MAX_RECEIPT_AGE_S
    )

    # Receipt age does not establish source freshness.

    data["source_freshness_verified"] = False

    return data


# ============================================================
# Multi-device monitor
# ============================================================

class FactoryMonitor(base.LiveSafetyMonitor):

    validate_telemetry_payload = None

    def __init__(self):

        super().__init__()

        self.inventory = {}

        self.inventory_verified = False

        self.factory_samples = {}

        self.history = deque(
            maxlen=MAX_HISTORY_ROWS
        )

        self.run_id = uuid.uuid4().hex

        self.csv_path = FACTORY_DIR / (
            f"telemetry_{self.run_id[:12]}.csv"
        )

        self.history_error = None

        self.previous_factory_state = None

    async def start(self):

        if not self.active:

            self.inventory = {}

            self.inventory_verified = False

            self.factory_samples = {}

            self.run_id = uuid.uuid4().hex

            self.previous_factory_state = None

        return await super().start()

    # --------------------------------------------------------
    # Automatic polling
    # --------------------------------------------------------

    async def poll_once(self):

        inventory = {}

        samples = {}

        inventory_verified = False

        cycle_error = None

        try:

            async with asyncio.timeout(
                base.CYCLE_TIMEOUT_S
            ):

                async with quiet_mdp_session() as (
                    session,
                    info
                ):

                    inventory = await discover_devices(
                        session
                    )

                    inventory_verified = True

                    for device_id, config in (
                        PROJECT_DEVICES.items()
                    ):

                        device = inventory.get(
                            device_id
                        )

                        for name in config["telemetry"]:

                            key = (device_id, name)

                            if device is None:

                                samples[key] = empty_sample(
                                    device_id,
                                    name,
                                    "Device not connected."
                                )

                                continue

                            if (
                                device.get("adapter")
                                != config["adapter"]
                            ):

                                samples[key] = empty_sample(
                                    device_id,
                                    name,
                                    "Adapter mismatch."
                                )

                                continue

                            if (
                                device.get(
                                    "capabilities_available"
                                ) is not True
                            ):

                                samples[key] = empty_sample(
                                    device_id,
                                    name,
                                    "Capabilities unavailable."
                                )

                                continue

                            interfaces = device.get(
                                "interfaces",
                                []
                            )

                            if (
                                not isinstance(interfaces, list)
                                or name not in interfaces
                            ):

                                samples[key] = empty_sample(
                                    device_id,
                                    name,
                                    "Telemetry not declared."
                                )

                                continue

                            samples[key] = await read_sample(
                                session,
                                device_id,
                                name,
                                validate_payload=self.validate_telemetry_payload
                            )

        except TimeoutError:

            cycle_error = (
                "Factory polling cycle timed out."
            )

        except Exception as exc:

            cycle_error = legacy.redact(
                str(exc)
            )

        # Never reuse an old sensor value as a new reading.

        for device_id, config in PROJECT_DEVICES.items():

            for name in config["telemetry"]:

                key = (device_id, name)

                if key not in samples:

                    samples[key] = empty_sample(
                        device_id,
                        name,
                        cycle_error
                        or "No response received."
                    )

        self.inventory = inventory

        self.inventory_verified = (
            inventory_verified
        )

        self.factory_samples = samples

        # Preserve the existing V3.2 press monitor interface.

        self.samples = {
            name: samples[("press_cell", name)]
            for name in (
                "distance_cm",
                "guard_closed"
            )
        }

        self.last_cycle_at = timestamp()

        self.last_cycle_monotonic = (
            time.monotonic()
        )

        self.last_cycle_error = cycle_error

        self.cycle_count += 1

        self.record_history()

        # Existing V3.2 JSON safety event recording.
        self.publish_event()

        # Print only when factory status changes.
        self.print_state_change()

    # --------------------------------------------------------
    # Record every polling cycle
    # --------------------------------------------------------

    def record_history(self):

        rows = []

        for (device_id, name), sample in (
            self.factory_samples.items()
        ):

            row = {
                "run_id": self.run_id,
                "cycle": self.cycle_count,
                "polled_at": self.last_cycle_at,
                "received_at": sample["received_at"],
                "device_id": device_id,
                "telemetry": name,
                "value": sample["value"],
                "source_timestamp":
                    sample["source_timestamp"],
                "valid": sample["valid"],
                "response_received":
                    sample["response_received"],
                "source_freshness_verified": False,
                "error": sample["error"]
            }

            row = clean(
                legacy.redact(row)
            )

            self.history.append(row)

            rows.append(row)

        try:

            needs_header = (
                not self.csv_path.exists()
                or self.csv_path.stat().st_size == 0
            )

            with self.csv_path.open(
                "a",
                newline="",
                encoding="utf-8"
            ) as file:

                writer = csv.DictWriter(
                    file,
                    fieldnames=CSV_FIELDS
                )

                if needs_header:
                    writer.writeheader()

                writer.writerows(rows)

            self.history_error = None

        except Exception as exc:

            self.history_error = legacy.redact(
                str(exc)
            )

    # --------------------------------------------------------
    # Device status
    # --------------------------------------------------------

    def inventory_recent(self):

        return (
            self.active
            and self.inventory_verified
            and self.last_cycle_monotonic is not None
            and (
                time.monotonic()
                - self.last_cycle_monotonic
            ) <= base.MAX_RECEIPT_AGE_S
        )

    def device_view(self, device_id):

        config = PROJECT_DEVICES[device_id]

        device = self.inventory.get(device_id)

        recent = self.inventory_recent()

        if not self.active:

            status = "MONITOR_STOPPED"

        elif not recent:

            status = "UNKNOWN"

        elif device is None:

            status = "NOT_CONNECTED"

        elif device.get("adapter") != config["adapter"]:

            status = "ADAPTER_MISMATCH"

        elif device.get(
            "capabilities_available"
        ) is not True:

            status = "CAPABILITIES_UNAVAILABLE"

        else:

            status = "BROKER_LISTED"

        telemetry = {}

        for name in config["telemetry"]:

            sample = self.factory_samples.get(
                (device_id, name),
                empty_sample(
                    device_id,
                    name,
                    "Not yet sampled."
                )
            )

            view = sample_view(sample)

            view["usable_for_observation"] = (
                status == "BROKER_LISTED"
                and view["valid"]
                and view["recent_response"]
            )

            telemetry[name] = view

        return {
            "device_id": device_id,
            "name": config["name"],
            "expected_adapter": config["adapter"],
            "observed_adapter": (
                device.get("adapter")
                if device else None
            ),
            "status": status,
            "broker_device_status": (
                device.get("device_status")
                if device else None
            ),
            "capabilities_available": (
                device.get("capabilities_available")
                is True
                if device else False
            ),
            "interfaces": (
                device.get("interfaces", [])
                if device else []
            ),
            "telemetry": telemetry,
            "source_freshness_verified": False,
            "physical_health_verified": False
        }

    # --------------------------------------------------------
    # Unified factory status
    # --------------------------------------------------------

    def factory_snapshot(self):

        press = super().snapshot()

        devices = {
            device_id: self.device_view(device_id)
            for device_id in PROJECT_DEVICES
        }

        available = sum(
            device["status"] == "BROKER_LISTED"
            for device in devices.values()
        )

        unavailable = [
            device_id
            for device_id, device in devices.items()
            if device["status"] != "BROKER_LISTED"
        ]

        invalid_telemetry = [
            f"{device_id}.{name}"
            for device_id, device in devices.items()
            for name, sample in device["telemetry"].items()
            if not sample["usable_for_observation"]
        ]

        if not self.active:

            state = "STOPPED"

        elif press["state"] == "DANGER_REPORTED":

            state = "DANGER_REPORTED"

        elif press["state"] == "WARNING_REPORTED":

            state = "WARNING_REPORTED"

        elif press["state"] == "WAITING":

            state = "WAITING"

        elif press["state"] == "STALE":

            state = "STALE"

        elif (
            unavailable
            or invalid_telemetry
            or self.last_cycle_error
            or press["state"] == "UNKNOWN"
        ):

            state = "INCOMPLETE"

        else:

            state = "OBSERVATION_ONLY"

        return clean({
            "version": VERSION,
            "timestamp": timestamp(),
            "run_id": self.run_id,
            "monitor_active": self.active,
            "factory_state": state,
            "expected_devices": len(PROJECT_DEVICES),
            "broker_listed_devices": available,
            "unavailable_devices": unavailable,
            "unavailable_telemetry": invalid_telemetry,
            "devices": devices,
            "press_safety": press,
            "cycle_count": self.cycle_count,
            "last_cycle_at": self.last_cycle_at,
            "last_cycle_error": self.last_cycle_error,
            "history_rows": len(self.history),
            "history_error": self.history_error,
            "csv_file": (
                str(self.csv_path.relative_to(ROOT))
                if self.csv_path.exists()
                else None
            ),
            "source_freshness_verified": False,
            "live_machine_safety_verified": False,
            "machine_permitted": False,
            "automatic_actuation": False,
            "note": (
                "Factory observation only. "
                "No safety clearance is issued. "
                "Broker-listed devices are not "
                "necessarily physically healthy."
            )
        })

    # --------------------------------------------------------
    # Quiet terminal logging
    # --------------------------------------------------------

    def print_state_change(self):

        data = self.factory_snapshot()

        signature = (
            data["factory_state"],
            data["press_safety"]["guard_state"],
            tuple(
                (key, value["status"])
                for key, value in data["devices"].items()
            )
        )

        if signature == self.previous_factory_state:

            return

        self.previous_factory_state = signature

        print(
            "\n[FACTORY]"
            f" State: {data['factory_state']}"
            f" | Devices: "
            f"{data['broker_listed_devices']}/"
            f"{data['expected_devices']}"
            f" | Distance: "
            f"{data['press_safety']['distance_cm']} cm"
        )

    # --------------------------------------------------------
    # Export bounded recent history
    # --------------------------------------------------------

    def recent_history(self, limit=100):

        return list(self.history)[-limit:]

    def export_csv(self):

        buffer = io.StringIO()

        writer = csv.DictWriter(
            buffer,
            fieldnames=CSV_FIELDS
        )

        writer.writeheader()

        writer.writerows(self.history)

        return buffer.getvalue()


monitor = FactoryMonitor()


# Reuse V3.2 monitor routes and shutdown lifecycle.

base.monitor = monitor
base.VERSION = VERSION

# Keep the assistant identity consistent.

assistant.VERSION = VERSION

assistant.CHAT_PROMPT = (
    assistant.CHAT_PROMPT.replace(
        "V3.1",
        "V3.3"
    )
)


# ============================================================
# Deterministic factory explanation
# ============================================================

def factory_summary(data):

    lines = [
        "SAFECELL FACTORY STATUS",
        "=" * 60,
        f"Version: {VERSION}",
        f"Factory state: {data['factory_state']}",
        f"Monitoring: {data['monitor_active']}",
        (
            f"Devices: {data['broker_listed_devices']}"
            f"/{data['expected_devices']}"
        ),
        f"Completed cycles: {data['cycle_count']}",
        f"Last cycle: {data['last_cycle_at']}",
        ""
    ]

    for device_id, device in data["devices"].items():

        lines.append(
            f"{device_id} [{device['expected_adapter']}]"
        )

        lines.append(
            f"  Status: {device['status']}"
        )

        for name, sample in device["telemetry"].items():

            if sample["usable_for_observation"]:

                lines.append(
                    f"  {name}: {sample['value']}"
                )

            else:

                lines.append(
                    f"  {name}: UNAVAILABLE"
                )

        lines.append("")

    press = data["press_safety"]

    lines.extend([
        "PRESS SAFETY",
        f"State: {press['state']}",
        f"Distance zone: {press['distance_zone']}",
        f"Guard: {press['guard_state']}",
        "",
        "Source freshness: NOT VERIFIED",
        "Emergency stop: NOT VERIFIED",
        "Machine startup: BLOCKED",
        "Automatic actuation: DISABLED",
        "",
        f"History rows: {data['history_rows']}",
        f"CSV evidence: {data['csv_file']}"
    ])

    return "\n".join(lines)


# ============================================================
# Factory commands
# ============================================================

FACTORY_STATUS_COMMANDS = {
    "/factory",
    "/factory status",
    "show factory status",
    "show all device status",
    "analyse factory safety",
    "analyze factory safety"
}


async def process_factory_command(message):

    command = " ".join(
        message.strip().lower().split()
    ).rstrip("?!.")

    if command in {
        "/factory start",
        "start factory monitoring"
    }:

        await monitor.start()

        return factory_summary(
            monitor.factory_snapshot()
        )

    if command in {
        "/factory stop",
        "stop factory monitoring"
    }:

        await monitor.stop()

        return factory_summary(
            monitor.factory_snapshot()
        )

    if command in FACTORY_STATUS_COMMANDS:

        return factory_summary(
            monitor.factory_snapshot()
        )

    if command in {
        "/factory raw",
        "show raw factory data"
    }:

        return core.pretty(
            monitor.factory_snapshot()
        )

    if command in {
        "/factory history",
        "show telemetry history"
    }:

        return core.pretty(
            monitor.recent_history(20)
        )

    if command in {
        "/factory export",
        "export telemetry"
    }:

        if not monitor.csv_path.exists():

            return "No CSV telemetry evidence yet."

        return (
            "CSV telemetry evidence:\n"
            + str(monitor.csv_path)
        )

    if command.startswith("/factory "):

        return (
            "Unknown factory command. "
            "Use /help."
        )

    return None


# ============================================================
# FastAPI integration
# ============================================================

app = base.app

app.title = "SafeCell AI V3.3"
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


@app.get("/api/version", dependencies=AUTH)
async def api_version():

    return {
        "version": VERSION,
        "model": MODEL,
        "general_chat": True,
        "verified_mcp": True,
        "multi_device_monitoring": True,
        "telemetry_history": True,
        "csv_export": True,
        "sse_streaming": True,
        "monitor_active": monitor.active,
        "automatic_actuation": False
    }


@app.post("/api/chat", dependencies=AUTH)
async def api_chat(request: legacy.ChatRequest):

    command = " ".join(
        request.message.strip().lower().split()
    ).rstrip("?!.")

    if command in FACTORY_STATUS_COMMANDS:

        data = monitor.factory_snapshot()

        return {
            "version": VERSION,
            "mode": "factory_snapshot",
            "status": "ok",
            "reply": factory_summary(data),
            "factory": data,
            "mcp_used": False,
            "tool_count": 0,
            "response_count": 0,
            "tool_calls": [],
            "data_origin": "cached_monitor_snapshot",
            "machine_permitted": False
        }

    report = await assistant.process_message(
        request.message
    )

    return core.api_response(report)


@app.post("/api/factory/start", dependencies=AUTH)
async def api_factory_start():

    await monitor.start()

    return monitor.factory_snapshot()


@app.post("/api/factory/stop", dependencies=AUTH)
async def api_factory_stop():

    await monitor.stop()

    return monitor.factory_snapshot()


@app.get("/api/factory/status", dependencies=AUTH)
async def api_factory_status():

    return monitor.factory_snapshot()


@app.get("/api/factory/devices", dependencies=AUTH)
async def api_factory_devices():

    return {
        "version": VERSION,
        "devices": monitor.factory_snapshot()["devices"]
    }


@app.get("/api/factory/history", dependencies=AUTH)
async def api_factory_history(
    limit: int = Query(
        default=100,
        ge=1,
        le=MAX_HISTORY_ROWS
    )
):

    return {
        "version": VERSION,
        "rows": monitor.recent_history(limit)
    }


@app.get("/api/factory/history.csv", dependencies=AUTH)
async def api_factory_csv():

    return Response(
        content=monitor.export_csv(),
        media_type="text/csv",
        headers={
            "Content-Disposition":
                'attachment; filename="telemetry.csv"'
        }
    )


# ============================================================
# Server-Sent Events
# ============================================================

@app.get("/api/factory/stream", dependencies=AUTH)
async def api_factory_stream(request: Request):

    async def event_generator():

        while not await request.is_disconnected():

            data = monitor.factory_snapshot()

            payload = json.dumps(
                clean(data),
                ensure_ascii=False,
                allow_nan=False
            )

            yield (
                "event: factory_status\n"
                f"data: {payload}\n\n"
            )

            await asyncio.sleep(2)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no"
        }
    )


# ============================================================
# Terminal interface
# ============================================================

FACTORY_HELP = """
FACTORY MONITORING
============================================================

/factory start
/factory stop
/factory status
/factory raw
/factory history
/factory export

English aliases:

Start factory monitoring
Stop factory monitoring
Show factory status
Show all device status
Analyse factory safety
Show telemetry history
Export telemetry

The existing /monitor commands remain available.

No physical actuator commands will be sent.
============================================================
"""


async def terminal():

    history = []

    print("=" * 60)
    print("SAFECELL AI ASSISTANT")
    print(f"Version: {VERSION}")
    print(f"Model: {MODEL}")
    print("General Chat: ENABLED")
    print("Verified MCP: ENABLED")
    print("Multi-Device Monitoring: AVAILABLE")
    print("Telemetry History: ENABLED")
    print("CSV Evidence: ENABLED")
    print("Automatic Actuation: DISABLED")
    print("=" * 60)

    print("Type /help for commands.")

    try:

        while True:

            try:

                message = await asyncio.to_thread(
                    input,
                    "\nYou: "
                )

            except (EOFError, KeyboardInterrupt):

                break

            message = message.strip()

            if not message:
                continue

            if message.lower() in {
                "exit", "quit", "/exit"
            }:

                break

            if message.lower() == "/help":

                print(assistant.HELP)
                print(base.MONITOR_HELP)
                print(FACTORY_HELP)

                continue

            if message.lower() == "/clear":

                history.clear()

                print("[CHAT] History cleared.")

                continue

            factory_reply = (
                await process_factory_command(message)
            )

            if factory_reply is not None:

                print("\nSafeCell Factory:")
                print(factory_reply)

                continue

            monitor_reply = (
                await base.process_monitor_command(
                    message
                )
            )

            if monitor_reply is not None:

                print("\nSafeCell Monitor:")
                print(monitor_reply)

                continue

            report = await assistant.process_message(
                message,
                history=history
            )

            print("\nSafeCell AI:")
            print(report.get("reply", ""))

            if (
                report.get("mode") == "general_chat"
                and report.get("status") == "ok"
            ):

                history.extend([
                    {
                        "role": "user",
                        "content": message
                    },
                    {
                        "role": "assistant",
                        "content": report["answer"]
                    }
                ])

                history = history[
                    -assistant.MAX_HISTORY:
                ]

            print("-" * 60)

            print(
                "[MODE]",
                report.get("mode", "unknown")
            )

            print(
                "[MCP USED]",
                "YES"
                if report.get("mcp_used")
                else "NO"
            )

            print(
                "Responses:",
                report.get("response_count", 0)
            )

            if report.get("evidence_file"):

                print(
                    "Evidence:",
                    report["evidence_file"]
                )

            print("-" * 60)

    finally:

        await monitor.stop()

        print("\nSafeCell AI session ended.")


# ============================================================
# Application entry point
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
