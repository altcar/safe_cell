
"""
SafeCell AI V3.2.0

Live safety monitoring.
Automatic telemetry polling.
Deterministic state assessment.
Safety event history.
Dashboard monitoring API.

No autonomous physical actuation.
"""

import asyncio
import json
import math
import sys
import time
import uuid

from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import uvicorn

from fastapi import Depends, Query

from ai_backend import v31 as assistant


# ============================================================
# Configuration
# ============================================================

VERSION = "3.2.0"

core = assistant.core
legacy = assistant.legacy

ROOT = core.ROOT
MODEL = core.MODEL

DEVICE_ID = "press_cell"

POLL_INTERVAL_S = 5.0
CYCLE_TIMEOUT_S = 15.0
MAX_RECEIPT_AGE_S = 15.0

DANGER_DISTANCE_CM = 30.0
WARNING_DISTANCE_CM = 50.0

MAX_EVENTS = 200

MONITOR_DIR = ROOT / "logs" / "monitor"
MONITOR_DIR.mkdir(parents=True, exist_ok=True)

TELEMETRY_NAMES = (
    "distance_cm",
    "guard_closed"
)


# ============================================================
# Utilities
# ============================================================

def timestamp():

    return datetime.now(
        timezone.utc
    ).isoformat()


def valid_number(value):

    if type(value) not in (int, float):
        return False

    try:
        return math.isfinite(value)

    except (OverflowError, TypeError):
        return False


def valid_telemetry(name, value):

    if name == "distance_cm":

        return (
            valid_number(value)
            and value > 0
        )

    if name == "guard_closed":

        return (
            type(value) is bool
            or (
                valid_number(value)
                and value in (0, 1)
            )
        )

    return False


def empty_sample(name, error):

    return {
        "device_id": DEVICE_ID,
        "telemetry": name,
        "response_received": False,
        "valid": False,
        "value": None,
        "source_timestamp": None,
        "received_at": None,
        "received_monotonic": None,
        "source_freshness_verified": False,
        "raw_response": None,
        "error": error
    }


# ============================================================
# Deterministic telemetry client
# ============================================================

async def read_telemetry(session, name):

    arguments = {
        "device_id": DEVICE_ID,
        "telemetry": name
    }

    sample = empty_sample(name, None)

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

        data = core.legacy.parse_tool_result(
            result
        )

        sample["raw_response"] = (
            legacy.redact(data)
        )

        if result.isError:

            sample["error"] = "MCP tool error."
            return sample

        if not isinstance(data, dict):

            sample["error"] = "Invalid response format."
            return sample

        if data.get("status") != "ok":

            sample["error"] = (
                data.get("error")
                or "Telemetry request failed."
            )

            return sample

        if (
            data.get("device_id") != DEVICE_ID
            or data.get("telemetry") != name
        ):

            sample["error"] = (
                "Telemetry identity mismatch."
            )

            return sample

        value = data.get("value")

        sample["value"] = value

        sample["source_timestamp"] = data.get(
            "timestamp"
        )

        if not valid_telemetry(name, value):

            sample["error"] = (
                "Invalid or missing sensor value."
            )

            return sample

        sample["valid"] = True

        return sample

    except Exception as exc:

        sample["error"] = legacy.redact(
            str(exc)
        )

        return sample


# ============================================================
# Live safety monitor
# ============================================================

class LiveSafetyMonitor:

    def __init__(self):

        self.task = None

        self.lock = asyncio.Lock()

        self.samples = {}

        self.events = deque(
            maxlen=MAX_EVENTS
        )

        self.started_at = None
        self.started_monotonic = None

        self.last_cycle_at = None
        self.last_cycle_monotonic = None

        self.last_cycle_error = None

        self.last_signature = None
        self.evidence_error = None

        self.cycle_count = 0

    @property
    def active(self):

        return (
            self.task is not None
            and not self.task.done()
        )

    # --------------------------------------------------------
    # Monitoring lifecycle
    # --------------------------------------------------------

    async def start(self):

        async with self.lock:

            if self.active:
                return self.snapshot()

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

            self.task = asyncio.create_task(
                self.run(),
                name="safecell-live-monitor"
            )

            self.publish_event()

            return self.snapshot()

    async def stop(self):

        async with self.lock:

            task = self.task

            self.task = None

            if task is not None:

                task.cancel()

                try:
                    await task

                except asyncio.CancelledError:
                    pass

                except Exception as exc:

                    self.last_cycle_error = (
                        legacy.redact(str(exc))
                    )

            self.publish_event()

            return self.snapshot()

    # --------------------------------------------------------
    # One complete polling cycle
    # --------------------------------------------------------

    async def poll_once(self):

        samples = {}

        cycle_error = None

        try:

            async with asyncio.timeout(
                CYCLE_TIMEOUT_S
            ):

                async with legacy.mdp_session() as (
                    session,
                    info
                ):

                    for name in TELEMETRY_NAMES:

                        samples[name] = (
                            await read_telemetry(
                                session,
                                name
                            )
                        )

        except TimeoutError:

            cycle_error = (
                "Telemetry polling cycle timed out."
            )

        except Exception as exc:

            cycle_error = legacy.redact(
                str(exc)
            )

        for name in TELEMETRY_NAMES:

            if name not in samples:

                samples[name] = empty_sample(
                    name,
                    cycle_error
                    or "No response received."
                )

        self.samples = samples

        self.last_cycle_at = timestamp()

        self.last_cycle_monotonic = (
            time.monotonic()
        )

        self.last_cycle_error = cycle_error

        self.cycle_count += 1

        self.publish_event()

    async def run(self):

        while True:

            await self.poll_once()

            await asyncio.sleep(
                POLL_INTERVAL_S
            )

    # --------------------------------------------------------
    # Response receipt age
    # --------------------------------------------------------

    def sample_view(self, name):

        sample = dict(
            self.samples.get(
                name,
                empty_sample(
                    name,
                    "Not yet sampled."
                )
            )
        )

        received = sample.pop(
            "received_monotonic",
            None
        )

        age = None

        if received is not None:

            age = max(
                0.0,
                time.monotonic() - received
            )

        sample["receipt_age_s"] = (
            round(age, 3)
            if age is not None
            else None
        )

        sample["recent_response"] = (
            age is not None
            and age <= MAX_RECEIPT_AGE_S
        )

        # Local receipt age is NOT sensor source age.

        sample["source_freshness_verified"] = False

        return sample

    # --------------------------------------------------------
    # Deterministic safety assessment
    # --------------------------------------------------------

    def snapshot(self):

        distance = self.sample_view(
            "distance_cm"
        )

        guard = self.sample_view(
            "guard_closed"
        )

        distance_value = distance["value"]
        guard_value = guard["value"]

        distance_valid = (
            distance["valid"]
            and distance["recent_response"]
        )

        guard_valid = (
            guard["valid"]
            and guard["recent_response"]
        )

        reasons = []

        zone = "UNKNOWN"
        guard_state = "UNKNOWN"

        if distance_valid:

            if distance_value < DANGER_DISTANCE_CM:

                zone = "DANGER"

            elif distance_value <= WARNING_DISTANCE_CM:

                zone = "WARNING"

            else:

                zone = "OUTSIDE_WARNING_ZONE"

        if guard_valid:

            guard_state = (
                "CLOSED"
                if guard_value == 1
                else "OPEN"
            )

        cycle_age = None

        if self.last_cycle_monotonic is not None:

            cycle_age = max(
                0.0,
                time.monotonic()
                - self.last_cycle_monotonic
            )

        if not self.active:

            state = "STOPPED"

            reasons.append(
                "Automatic monitoring is stopped."
            )

        elif self.last_cycle_monotonic is None:

            elapsed = (
                time.monotonic()
                - self.started_monotonic
            )

            if elapsed > CYCLE_TIMEOUT_S:

                state = "STALE"

                reasons.append(
                    "Initial polling cycle has not completed."
                )

            else:

                state = "WAITING"

                reasons.append(
                    "Waiting for the first polling cycle."
                )

        elif cycle_age > MAX_RECEIPT_AGE_S:

            state = "STALE"

            reasons.append(
                "No recent completed polling cycle."
            )

        elif self.last_cycle_error:

            state = "UNKNOWN"

            reasons.append(
                self.last_cycle_error
            )

        elif zone == "DANGER" or guard_state == "OPEN":

            state = "DANGER_REPORTED"

        elif not distance_valid or not guard_valid:

            if any(
                sample["valid"]
                and not sample["recent_response"]
                for sample in (distance, guard)
            ):

                state = "STALE"

            else:

                state = "UNKNOWN"

        elif zone == "WARNING":

            state = "WARNING_REPORTED"

        else:

            state = "NO_HAZARD_REPORTED"

        if zone == "DANGER":

            reasons.append(
                "Reported object distance is below 30 cm."
            )

        elif zone == "WARNING":

            reasons.append(
                "Reported object distance is 30-50 cm."
            )

        if guard_state == "OPEN":

            reasons.append(
                "The safety guard is reported open."
            )

        if not distance_valid:

            reasons.append(
                "Distance telemetry is unavailable "
                "or its recent receipt is unverified."
            )

        if not guard_valid:

            reasons.append(
                "Guard telemetry is unavailable "
                "or its recent receipt is unverified."
            )

        reasons.append(
            "Sensor source timestamps are not verified."
        )

        reasons.append(
            "Emergency stop state and authorised "
            "reset are not verified."
        )

        return {
            "version": VERSION,
            "timestamp": timestamp(),
            "device_id": DEVICE_ID,
            "monitor_active": self.active,
            "state": state,
            "distance_zone": zone,
            "guard_state": guard_state,
            "distance_cm": distance_value,
            "guard_closed": (
                bool(guard_value)
                if guard_valid
                else None
            ),
            "poll_interval_s": POLL_INTERVAL_S,
            "cycle_timeout_s": CYCLE_TIMEOUT_S,
            "cycle_count": self.cycle_count,
            "started_at": self.started_at,
            "last_cycle_at": self.last_cycle_at,
            "last_cycle_age_s": (
                round(cycle_age, 3)
                if cycle_age is not None
                else None
            ),
            "last_cycle_error": self.last_cycle_error,
            "telemetry": {
                "distance_cm": distance,
                "guard_closed": guard
            },
            "warning_required": (
                state != "NO_HAZARD_REPORTED"
            ),
            "attention_required": True,
            "source_freshness_verified": False,
            "estop_verified": False,
            "live_machine_safety_verified": False,
            "eligible_for_approval": False,
            "machine_permitted": False,
            "automatic_actuation": False,
            "reasons": reasons,
            "evidence_error": self.evidence_error,
            "thresholds": {
                "danger_below_cm": DANGER_DISTANCE_CM,
                "warning_at_or_below_cm":
                    WARNING_DISTANCE_CM
            },
            "note": (
                "Prototype observation only. "
                "NO_HAZARD_REPORTED is not a safety "
                "clearance or machine startup permission."
            )
        }

    # --------------------------------------------------------
    # Independent evidence recording
    # --------------------------------------------------------

    def publish_event(self):

        snapshot = self.snapshot()

        signature = (
            snapshot["state"],
            snapshot["distance_zone"],
            snapshot["guard_state"],
            snapshot["monitor_active"]
        )

        if signature == self.last_signature:
            return

        self.last_signature = signature

        event = {
            "event_id": uuid.uuid4().hex,
            "timestamp": timestamp(),
            "event_type": "monitor.state_changed",
            "state": snapshot["state"],
            "distance_cm": snapshot["distance_cm"],
            "guard_state": snapshot["guard_state"],
            "snapshot": snapshot
        }

        filename = (
            datetime.now(timezone.utc).strftime(
                "%Y%m%d_%H%M%S"
            )
            + "_"
            + event["event_id"][:10]
            + ".json"
        )

        path = MONITOR_DIR / filename

        event["evidence_file"] = str(
            path.relative_to(ROOT)
        )

        try:

            with path.open(
                "x",
                encoding="utf-8"
            ) as f:

                f.write(
                    core.pretty(event)
                )

            self.evidence_error = None

        except Exception as exc:

            event["evidence_file"] = None

            self.evidence_error = (
                legacy.redact(str(exc))
            )

        self.events.append(event)

    def event_history(self, limit=20):

        return list(
            reversed(self.events)
        )[:limit]


monitor = LiveSafetyMonitor()


# ============================================================
# Monitor command processing
# ============================================================

def monitor_summary(data):

    return "\n".join([
        "LIVE SAFETY MONITOR",
        "=" * 50,
        f"Device: {data['device_id']}",
        f"Monitoring: {data['monitor_active']}",
        f"State: {data['state']}",
        f"Distance: {data['distance_cm']} cm",
        f"Distance zone: {data['distance_zone']}",
        f"Guard: {data['guard_state']}",
        f"Completed cycles: {data['cycle_count']}",
        f"Last cycle: {data['last_cycle_at']}",
        "Source freshness: NOT VERIFIED",
        "Emergency stop: NOT VERIFIED",
        "Machine startup: BLOCKED",
        "=" * 50,
        "Reasons:",
        *[
            "- " + reason
            for reason in data["reasons"]
        ]
    ])


async def process_monitor_command(message):

    command = " ".join(
        message.strip().lower().split()
    )

    if command in {
        "/monitor start",
        "start monitoring",
        "start safety monitor"
    }:

        return monitor_summary(
            await monitor.start()
        )

    if command in {
        "/monitor stop",
        "stop monitoring",
        "stop safety monitor"
    }:

        return monitor_summary(
            await monitor.stop()
        )

    if command in {
        "/monitor",
        "/monitor status",
        "monitor status",
        "show safety status"
    }:

        return monitor_summary(
            monitor.snapshot()
        )

    if command in {
        "/monitor events",
        "show safety events"
    }:

        return core.pretty(
            monitor.event_history()
        )

    if command in {
        "/monitor raw",
        "show raw monitor data"
    }:

        return core.pretty(
            monitor.snapshot()
        )

    if command.startswith("/monitor "):

        return (
            "Unknown monitor command. "
            "Use /monitor start, stop, status, "
            "events or raw."
        )

    return None


# ============================================================
# FastAPI integration
# ============================================================

app = assistant.app

app.title = "SafeCell AI V3.2"
app.version = VERSION

AUTH = [
    Depends(legacy.verify_api_key)
]

# Preserve the existing application lifespan.
# Stop the monitor when the server shuts down.

previous_lifespan = app.router.lifespan_context


@asynccontextmanager
async def lifespan(application):

    async with previous_lifespan(application):

        try:
            yield

        finally:
            await monitor.stop()


app.router.lifespan_context = lifespan

# Replace only the version endpoint.

app.router.routes[:] = [
    route
    for route in app.router.routes
    if getattr(route, "path", None)
    != "/api/version"
]

app.openapi_schema = None


@app.get("/api/version", dependencies=AUTH)
async def api_version():

    return {
        "version": VERSION,
        "model": MODEL,
        "default_device": DEVICE_ID,
        "general_chat": True,
        "verified_mcp": True,
        "simulation_supported": True,
        "live_monitoring": True,
        "automatic_actuation": False,
        "monitor_active": monitor.active
    }


@app.post("/api/monitor/start", dependencies=AUTH)
async def api_monitor_start():

    return legacy.redact(
        await monitor.start()
    )


@app.post("/api/monitor/stop", dependencies=AUTH)
async def api_monitor_stop():

    return legacy.redact(
        await monitor.stop()
    )


@app.get("/api/monitor/status", dependencies=AUTH)
async def api_monitor_status():

    return legacy.redact(
        monitor.snapshot()
    )


@app.get("/api/monitor/events", dependencies=AUTH)
async def api_monitor_events(
    limit: int = Query(
        default=20,
        ge=1,
        le=MAX_EVENTS
    )
):

    return legacy.redact({
        "version": VERSION,
        "events": monitor.event_history(limit)
    })


# ============================================================
# Terminal interface
# ============================================================

MONITOR_HELP = """
LIVE SAFETY MONITOR
============================================================

/monitor start
/monitor stop
/monitor status
/monitor events
/monitor raw

English aliases:

Start monitoring
Stop monitoring
Show safety status
Show safety events

Monitoring is read-only.
No machine commands will be dispatched.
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
    print("Live Safety Monitoring: AVAILABLE")
    print("Automatic Actuation: DISABLED")
    print("=" * 60)

    print("Type /help for commands.")
    print("Type /monitor start to begin monitoring.")

    try:

        while True:

            try:

                # Non-blocking terminal input allows the
                # polling task to run concurrently.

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
                "exit",
                "quit",
                "/exit"
            }:

                break

            if message.lower() == "/help":

                print(assistant.HELP)
                print(MONITOR_HELP)

                continue

            if message.lower() == "/clear":

                history.clear()

                print("[CHAT] History cleared.")

                continue

            monitor_reply = (
                await process_monitor_command(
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
# Main entry point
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
