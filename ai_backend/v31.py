
"""
SafeCell AI V3.1.0

Hybrid conversational assistant.
Verified MCP queries and policy simulation.
Session-local conversation memory.

Physical actuation is disabled.
"""

import asyncio
import json
import math
import re
import sys

import uvicorn

from fastapi import Depends

from ai_backend import v3 as core


VERSION = "3.1.0"

legacy = core.legacy
MODEL = core.MODEL
DEFAULT_DEVICE = "press_cell"

MAX_HISTORY = 12

KNOWN_DEVICES = {
    "press_cell",
    "conveyor_line",
    "cell_wifi"
}


# ============================================================
# General conversation
# ============================================================

CHAT_PROMPT = """
You are SafeCell AI V3.1, a helpful robotics
and industrial safety assistant.

You run locally using Qwen.

Project context:
SafeCell is a factory-floor safety prototype
developed for the NearHuman Hackathon.

Its architecture includes:

- Arduino UNO press station: press_cell
- ESP32 BLE conveyor: conveyor_line
- ESP32 Wi-Fi actuator: cell_wifi
- NearHuman MDP broker
- Signed device contracts
- Deterministic policy enforcement
- Human approval
- Verified MCP communication

You are currently in GENERAL CHAT mode.

You do not have live device data in this mode.
You cannot execute MCP tools.
You cannot control physical hardware.

Never claim that you have read a live sensor,
executed a command, received an approval,
or verified a hardware state.

Do not fabricate MCP responses, timestamps,
correlation IDs or audit records.

If asked for current hardware information,
explain that a verified device query is needed.

Answer naturally and helpfully.
Use the same language as the user.
Distinguish project design from verified results.
"""


async def general_chat(message, history=None):

    history = history or []

    messages = [
        {
            "role": "system",
            "content": CHAT_PROMPT
        }
    ]

    messages.extend(history[-MAX_HISTORY:])

    messages.append({
        "role": "user",
        "content": message
    })

    response = await asyncio.wait_for(
        legacy.llm.chat(
            model=MODEL,
            messages=messages,
            stream=False
        ),
        timeout=90
    )

    answer = legacy.redact(
        response.message.content or ""
    ).strip()

    if not answer:
        raise ValueError("The model returned an empty reply.")

    return {
        "version": VERSION,
        "timestamp": core.timestamp(),
        "model": MODEL,
        "mode": "general_chat",
        "status": "ok",
        "answer": answer,
        "reply": (
            "[General Chat - No live MCP data]\n\n"
            + answer
        ),
        "mcp_connected": False,
        "mcp_session_open": False,
        "mcp_attempted": False,
        "mcp_used": False,
        "tool_count": 0,
        "response_count": 0,
        "successful_tools": 0,
        "failed_tools": 0,
        "blocked_tools": 0,
        "tool_calls": [],
        "evidence_file": None,
        "physical_execution_verified": False
    }


# ============================================================
# Deterministic English aliases
# ============================================================

DIRECT_ALIASES = {

    "list devices": "/devices",
    "show devices": "/devices",
    "show connected devices": "/devices",
    "what devices are connected": "/devices",

    "read distance": "/distance",
    "check distance": "/distance",
    "current distance": "/distance",
    "what is the distance": "/distance",
    "read distance sensor": "/distance",
    "how far is the object": "/distance",

    "read guard": "/guard",
    "check guard": "/guard",
    "guard status": "/guard",
    "is the guard closed": "/guard",

    "show contract": "/contract press_cell",
    "show press contract": "/contract press_cell",

    "show capabilities": "/capabilities press_cell",
    "show press capabilities": "/capabilities press_cell",

    "list adapters": "/adapters",
    "show adapters": "/adapters",

    "list rules": "/rules",
    "show rules": "/rules",

    "scan devices": "/scan",

    "simulate led on":
        "/simulate press_cell.usb_serial.run_led_on",

    "simulate led off":
        "/simulate press_cell.usb_serial.run_led_off",

    "simulate press stop":
        "/simulate press_cell.usb_serial.press_stop",

    "simulate safe stop":
        "/simulate press_cell.usb_serial.press_stop"
}


GREETINGS = {
    "hello",
    "hi",
    "hey",
    "good morning",
    "good afternoon",
    "good evening",
    "how are you",
    "who are you",
    "thank you",
    "thanks"
}


def normalize(message):

    return re.sub(
        r"\s+",
        " ",
        message.strip().casefold()
    ).rstrip("?!.")


def parse_explicit_request(message):

    text = message.strip()
    normalized = normalize(text)

    # Explicit general conversation.
    if text.lower().startswith("/ask "):

        prompt = text[5:].strip()

        if not prompt:
            raise ValueError("Missing chat message.")

        return "chat", prompt

    if normalized in GREETINGS:
        return "chat", text

    # English aliases reuse the existing V3 router.
    if normalized in DIRECT_ALIASES:

        command = DIRECT_ALIASES[normalized]

        print("[V3.1 DIRECT ROUTER]", command)

        tool, arguments = core.parse_direct_command(
            command
        )

        return "mcp", (tool, arguments)

    # Explicit natural-language simulation.
    # These patterns only match simulation requests.

    match = re.fullmatch(
        r"simulate (?:press|servo) "
        r"(?:angle |to )?"
        r"(-?\d+)(?: degrees?|°)?",
        normalized
    )

    if match:

        angle = int(match.group(1))

        return "mcp", (
            "simulate_invocation",
            {
                "invocation": (
                    "press_cell.usb_serial."
                    f"press_set:{angle}"
                )
            }
        )

    match = re.fullmatch(
        r"simulate (?:alarm|buzzer) "
        r"(-?\d+)(?:\s*ms)?",
        normalized
    )

    if match:

        duration = int(match.group(1))

        return "mcp", (
            "simulate_invocation",
            {
                "invocation": (
                    "press_cell.usb_serial."
                    f"alarm_beep:{duration}"
                )
            }
        )

    # Existing slash commands and explicit tool calls.

    if (
        text.startswith("/")
        or text.lower().startswith("call ")
    ):

        direct = core.parse_direct_command(text)

        if direct:
            return "mcp", direct

        raise ValueError("Unsupported command.")

    # Do not let an ambiguous simulation request
    # silently fall back into general conversation.

    if re.match(
        r"^(simulate|simulation|dry[- ]run)\b",
        normalized
    ):

        raise ValueError(
            "Use /simulate INVOCATION for this simulation."
        )

    return None


# ============================================================
# Structured Qwen intent classification
# ============================================================

INTENTS = [
    "chat",
    "devices",
    "contract",
    "capabilities",
    "interfaces",
    "distance",
    "guard",
    "telemetry",
    "adapters",
    "rules",
    "rule_schema",
    "unsupported"
]


INTENT_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": INTENTS
        },
        "device_id": {
            "type": "string"
        },
        "telemetry": {
            "type": "string"
        }
    },
    "required": [
        "intent",
        "device_id",
        "telemetry"
    ],
    "additionalProperties": False
}


INTENT_PROMPT = """
Classify the user's request for SafeCell AI.

Return JSON only, following the provided schema.

Use an empty string for unused fields.

Intents:

chat:
General conversation, greetings,
technical explanations and project discussions.

devices:
List connected devices.

contract:
Read a signed device contract.

capabilities:
List device capabilities.

interfaces:
List device interfaces.

distance:
Read distance_cm from the press station.

guard:
Read guard_closed from the press station.

telemetry:
Read another explicitly identified sensor.

adapters:
List available communication adapters.

rules:
List input rules.

rule_schema:
Read the rule schema.

unsupported:
Physical actuation, approval, connection changes,
rule registration, unclear requests or unsupported
simulations.

Known device IDs:

press_cell
conveyor_line
cell_wifi

For distance and guard queries about the press
station, use press_cell.

Never invent a device ID.
Never return sensor values.
Never generate a hardware execution result.
Never interpret an actuation request as permission
to control hardware.

Examples:

User: Hello.
{"intent":"chat","device_id":"","telemetry":""}

User: Explain how safety interlocks work.
{"intent":"chat","device_id":"","telemetry":""}

User: Show connected devices.
{"intent":"devices","device_id":"","telemetry":""}

User: How far is the object from the press?
{"intent":"distance","device_id":"press_cell","telemetry":"distance_cm"}

User: Is the press guard closed?
{"intent":"guard","device_id":"press_cell","telemetry":"guard_closed"}

User: Show the conveyor contract.
{"intent":"contract","device_id":"conveyor_line","telemetry":""}

User: Read conveyor temperature.
{"intent":"telemetry","device_id":"conveyor_line","telemetry":"temp_c"}

User: Start the press.
{"intent":"unsupported","device_id":"","telemetry":""}
"""


async def classify_request(message):

    print("[V3.1 QWEN] Classifying request...")

    response = await asyncio.wait_for(
        legacy.llm.chat(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": INTENT_PROMPT
                },
                {
                    "role": "user",
                    "content": message
                }
            ],
            format=INTENT_SCHEMA,
            options={
                "temperature": 0
            },
            stream=False
        ),
        timeout=90
    )

    data = json.loads(
        response.message.content
    )

    if not isinstance(data, dict):
        raise ValueError("Invalid intent response.")

    if set(data) != {
        "intent",
        "device_id",
        "telemetry"
    }:

        raise ValueError("Invalid intent fields.")

    if not all(
        isinstance(value, str)
        for value in data.values()
    ):

        raise ValueError("Invalid intent field types.")

    print("[V3.1 QWEN INTENT]")
    print(core.pretty(data))

    intent = data["intent"]

    if intent not in INTENTS:
        raise ValueError("Unknown intent.")

    if intent == "chat":
        return "chat", message

    if intent == "unsupported":

        raise ValueError(
            "Unsupported operation. "
            "Physical control is disabled."
        )

    device_id = data["device_id"]
    telemetry = data["telemetry"]

    if device_id and device_id not in KNOWN_DEVICES:

        raise ValueError(
            "Unrecognised project device."
        )

    no_argument_tools = {
        "devices": "list_connected_devices",
        "adapters": "list_adapters",
        "rules": "list_input_rules",
        "rule_schema": "get_rule_schema"
    }

    if intent in no_argument_tools:

        return "mcp", (
            no_argument_tools[intent],
            {}
        )

    device_tools = {
        "contract": "get_device_contract",
        "capabilities": "list_device_capabilities",
        "interfaces": "list_device_interfaces"
    }

    if intent in device_tools:

        if not device_id:
            raise ValueError("A device ID is required.")

        return "mcp", (
            device_tools[intent],
            {"device_id": device_id}
        )

    if intent == "distance":

        return "mcp", (
            "pull_telemetry",
            {
                "device_id": device_id or DEFAULT_DEVICE,
                "telemetry": "distance_cm"
            }
        )

    if intent == "guard":

        return "mcp", (
            "pull_telemetry",
            {
                "device_id": device_id or DEFAULT_DEVICE,
                "telemetry": "guard_closed"
            }
        )

    if intent == "telemetry":

        if not device_id or not telemetry:

            raise ValueError(
                "Device ID and telemetry are required."
            )

        return "mcp", (
            "pull_telemetry",
            {
                "device_id": device_id,
                "telemetry": telemetry
            }
        )

    raise ValueError("Unable to route request.")


# ============================================================
# Deterministic telemetry interpretation
# ============================================================

def interpret_telemetry(data):

    name = data.get("telemetry")
    value = data.get("value")
    device = data.get("device_id")

    lines = [
        f"Device: {device}",
        f"Telemetry: {name}",
        f"Reported value: {value}"
    ]

    if name == "distance_cm":

        valid = (
            type(value) in (int, float)
            and math.isfinite(value)
            and value > 0
        )

        if not valid:

            lines.append(
                "Zone: UNKNOWN - invalid or missing reading."
            )

        elif value < 30:

            lines.append("Zone: DANGER")

        elif value <= 50:

            lines.append("Zone: WARNING")

        else:

            lines.append("Zone: CLEAR by distance only")

        lines.append(
            "Thresholds are prototype settings, "
            "not certified industrial safety distances."
        )

        lines.append(
            "The sensor measures an object, "
            "not verified human presence."
        )

    elif name == "guard_closed":

        if value is True or (
            type(value) in (int, float)
            and value == 1
        ):

            lines.append("Reported guard state: CLOSED")

        elif value is False or (
            type(value) in (int, float)
            and value == 0
        ):

            lines.append("Reported guard state: OPEN")

        else:

            lines.append("Reported guard state: UNKNOWN")

    elif name == "temp_c":

        lines.append("Expected unit: Celsius")

    elif name == "humidity_pct":

        lines.append("Expected unit: percent RH")

    lines.extend([
        "Data freshness: NOT VERIFIED",
        "Live machine safety: NOT VERIFIED",
        "Machine startup permission: BLOCKED"
    ])

    return "\n".join(lines)


# ============================================================
# Deterministic simulation interpretation
# ============================================================

def interpret_simulation(data):

    decision = data.get("would")

    decisions = {
        "send": "Policy simulation would allow dispatch.",
        "hold": "Policy simulation would hold the request.",
        "refuse": "Policy simulation would refuse the request.",
        "cannot": "The invocation cannot be evaluated or sent."
    }

    lines = [
        f"Invocation: {data.get('invocation')}",
        f"Decision: {str(decision).upper()}",
        decisions.get(
            decision,
            "Unrecognised decision."
        )
    ]

    if data.get("error"):
        lines.append(
            f"Reason: {data['error']}"
        )

    if data.get("detail"):
        lines.append(
            f"Detail: {data['detail']}"
        )

    lines.extend([
        "Physical command sent: NO",
        "Actual machine safety: NOT VERIFIED"
    ])

    return "\n".join(lines)


# ============================================================
# Verified MCP gateway
# ============================================================

async def verified_request(tool, arguments, source):

    # Retain the V3.0 validation and evidence pipeline.

    report = await core.execute_verified(
        tool,
        arguments,
        source=source
    )

    report["evidence_backend_version"] = report.get(
        "version"
    )

    report["version"] = VERSION

    report["mode"] = (
        "simulation"
        if tool == "simulate_invocation"
        else "device_query"
    )

    records = report.get("tool_calls", [])

    record = records[0] if records else {}

    if (
        report.get("response_count") != 1
        or record.get("response_verified") is not True
        or record.get("success") is not True
    ):

        return report

    data = record.get("result")

    if not isinstance(data, dict):
        return report

    interpretation = None

    if tool == "pull_telemetry":

        interpretation = interpret_telemetry(data)

    elif tool == "simulate_invocation":

        interpretation = interpret_simulation(data)

    if interpretation:

        report["interpretation"] = interpretation

        report["reply"] = (
            "[Verified MCP Response]\n\n"
            + interpretation
            + "\n\nRaw MCP Data:\n"
            + core.pretty(data)
        )

    return report


# ============================================================
# Unified request processing
# ============================================================

async def process_message(message, history=None):

    try:

        if not isinstance(message, str):
            raise ValueError("Message must be a string.")

        message = message.strip()

        if not message:
            raise ValueError("Empty message.")

        explicit = parse_explicit_request(message)

        if explicit:

            mode, payload = explicit

            source = "deterministic_router"

        else:

            mode, payload = await classify_request(
                message
            )

            source = "qwen_intent_router"

        if mode == "chat":

            return await general_chat(
                payload,
                history=history
            )

        if mode == "mcp":

            tool, arguments = payload

            # Independent validation remains mandatory.
            core.validate_arguments(tool, arguments)

            return await verified_request(
                tool,
                arguments,
                source
            )

        raise ValueError("Unsupported request mode.")

    except Exception as exc:

        reason = legacy.redact(str(exc))

        return {
            "version": VERSION,
            "timestamp": core.timestamp(),
            "model": MODEL,
            "mode": "rejected",
            "status": "invalid_request",
            "reply": (
                "UNVERIFIED: Request could not be completed.\n"
                + reason
            ),
            "error": reason,
            "mcp_connected": False,
            "mcp_used": False,
            "mcp_attempted": False,
            "tool_count": 0,
            "response_count": 0,
            "successful_tools": 0,
            "failed_tools": 0,
            "blocked_tools": 1,
            "tool_calls": [],
            "evidence_file": None,
            "physical_execution_verified": False
        }


# ============================================================
# FastAPI integration
# ============================================================

app = core.app

app.title = "SafeCell AI V3.1"
app.version = VERSION

# Reuse the existing V3 API routes.
# Replace only the chat and version endpoints.

app.router.routes[:] = [
    route
    for route in app.router.routes
    if getattr(route, "path", None) not in {
        "/api/chat",
        "/api/version"
    }
]

app.openapi_schema = None

AUTH = [
    Depends(legacy.verify_api_key)
]


@app.post("/api/chat", dependencies=AUTH)
async def api_chat(request: legacy.ChatRequest):

    # REST requests remain stateless.
    # No conversation history is shared between users.

    report = await process_message(
        request.message
    )

    return core.api_response(report)


@app.get("/api/version", dependencies=AUTH)
async def api_version():

    return {
        "version": VERSION,
        "model": MODEL,
        "default_device": DEFAULT_DEVICE,
        "general_chat": True,
        "natural_language_routing": True,
        "deterministic_routing": True,
        "verified_mcp": True,
        "simulation_supported": True,
        "autonomous_actuation": False,
        "cli_conversation_memory": True,
        "api_conversation_memory": False
    }


# ============================================================
# Terminal interface
# ============================================================

HELP = """
Available Commands
============================================================

GENERAL CHAT

Hello
Who are you?
/ask MESSAGE
/clear

DEVICE QUERIES

/devices
/adapters
/contract DEVICE_ID
/capabilities DEVICE_ID
/distance
/guard
/telemetry DEVICE_ID TELEMETRY_NAME

SAFETY SIMULATION

/simulate INVOCATION

Example:

/simulate press_cell.usb_serial.press_set:150

Natural-language examples:

Read distance
Check guard
Show connected devices
Simulate press angle 90 degrees
Simulate press angle 150 degrees
Simulate alarm 1500 ms
Simulate safe stop

OTHER TOOLS

/rules
/rule-schema
/audit CORRELATION_ID
/scan

/help
exit

Physical actuation is disabled.
============================================================
"""


async def terminal():

    history = []

    print("=" * 60)
    print("SAFECELL AI ASSISTANT")
    print(f"Version: {VERSION}")
    print(f"Model: {MODEL}")
    print("General Chat: ENABLED")
    print("MCP Verification: ENABLED")
    print("Conversation Memory: ENABLED")
    print("Physical Actuation: DISABLED")
    print("=" * 60)

    print("Type /help for available commands.")

    while True:

        try:

            message = input("\nYou: ").strip()

        except (EOFError, KeyboardInterrupt):

            break

        if not message:
            continue

        if message.lower() in {
            "exit", "quit", "/exit"
        }:

            break

        if message.lower() == "/help":

            print(HELP)
            continue

        if message.lower() == "/clear":

            history.clear()

            print("[CHAT] History cleared.")
            continue

        report = await process_message(
            message,
            history=history
        )

        print("\nSafeCell AI:")
        print(report.get("reply", ""))

        # Only ordinary conversation enters model memory.
        # Raw MCP records remain outside chat history.

        if (
            report.get("mode") == "general_chat"
            and report.get("status") == "ok"
        ):

            history.append({
                "role": "user",
                "content": message
            })

            history.append({
                "role": "assistant",
                "content": report["answer"]
            })

            history = history[-MAX_HISTORY:]

        print("-" * 60)

        print(
            "[MODE]",
            report.get("mode", "unknown")
        )

        print(
            "[MCP USED]",
            "YES" if report.get("mcp_used") else "NO"
        )

        print(
            "Tool calls:",
            report.get("tool_count", 0)
        )

        print(
            "Responses:",
            report.get("response_count", 0)
        )

        print(
            "Successful:",
            report.get("successful_tools", 0)
        )

        if report.get("evidence_file"):

            print(
                "Evidence:",
                report["evidence_file"]
            )

        print("-" * 60)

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
            port=legacy.AI_PORT
        )

    else:

        asyncio.run(terminal())
