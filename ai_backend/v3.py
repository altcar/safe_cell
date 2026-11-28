
"""
SafeCell AI Backend V3.0.0

Deterministic MCP routing
Verified tool responses
Fail-closed safety assessment
Independent evidence recording

No autonomous physical actuation.
"""

import asyncio
import json
import re
import shlex
import sys
import uuid

from datetime import datetime, timezone

import uvicorn

from fastapi import Depends
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder

from ai_backend import service as legacy
from ai_backend.safety_engine import (
    evaluate_zone,
    decision_to_dict
)


VERSION = "3.0.0"

ROOT = legacy.ROOT
MODEL = legacy.MODEL

DEFAULT_DEVICE = "press_cell"

EVIDENCE_DIR = ROOT / "logs" / "v3"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

WARNING_DISTANCE_CM = 50

KNOWN_DEVICES = {
    "press_cell",
    "conveyor_line",
    "cell_wifi"
}

# Only read-only tools and dry-run simulation.
ALLOWED_TOOLS = {
    "list_connected_devices",
    "get_device_contract",
    "list_device_interfaces",
    "list_device_capabilities",
    "pull_telemetry",
    "list_adapters",
    "list_input_rules",
    "get_rule_schema",
    "get_audit_trail",
    "scan",
    "simulate_invocation"
}

# Qwen can only propose these read-only queries.
AI_ROUTABLE_TOOLS = {
    "list_connected_devices",
    "get_device_contract",
    "list_device_interfaces",
    "list_device_capabilities",
    "pull_telemetry",
    "list_adapters",
    "list_input_rules",
    "get_rule_schema"
}

ID_PATTERN = r"[A-Za-z0-9_-]{1,100}"

INVOCATION_PATTERN = (
    r"[A-Za-z0-9_-]+"
    r"\.(usb_serial|ble|wifi|mqtt)"
    r"\.[A-Za-z0-9_-]+"
    r"(?::[^\r\n]{1,256})?"
)


# ============================================================
# Utilities
# ============================================================

def timestamp():
    return datetime.now(timezone.utc).isoformat()


def pretty(data):
    return json.dumps(
        jsonable_encoder(legacy.redact(data)),
        indent=2,
        ensure_ascii=False
    )


def save_evidence(report):

    name = (
        datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        + "_"
        + uuid.uuid4().hex[:10]
        + ".json"
    )

    path = EVIDENCE_DIR / name

    report["evidence_file"] = str(
        path.relative_to(ROOT)
    )

    try:
        with path.open("x", encoding="utf-8") as f:
            f.write(pretty(report))

    except Exception:
        report["evidence_file"] = None
        report["evidence_error"] = (
            "Could not save local evidence."
        )

    return report


# ============================================================
# Deterministic argument validation
# ============================================================

def validate_identifier(value):

    return (
        isinstance(value, str)
        and re.fullmatch(ID_PATTERN, value)
        is not None
    )


def validate_arguments(tool, arguments):

    if tool not in ALLOWED_TOOLS:
        raise ValueError("Tool is not permitted.")

    if not isinstance(arguments, dict):
        raise ValueError("Arguments must be an object.")

    empty_tools = {
        "list_connected_devices",
        "list_adapters",
        "list_input_rules",
        "get_rule_schema",
        "scan"
    }

    device_tools = {
        "get_device_contract",
        "list_device_interfaces",
        "list_device_capabilities"
    }

    if tool in empty_tools:

        if arguments:
            raise ValueError("This tool requires no arguments.")

    elif tool in device_tools:

        if set(arguments) != {"device_id"}:
            raise ValueError("device_id is required.")

        if not validate_identifier(arguments["device_id"]):
            raise ValueError("Invalid device ID.")

    elif tool == "pull_telemetry":

        if set(arguments) != {"device_id", "telemetry"}:
            raise ValueError(
                "device_id and telemetry are required."
            )

        if not all(
            validate_identifier(arguments[key])
            for key in ("device_id", "telemetry")
        ):
            raise ValueError("Invalid telemetry arguments.")

    elif tool == "simulate_invocation":

        if set(arguments) != {"invocation"}:
            raise ValueError("invocation is required.")

        invocation = arguments["invocation"]

        if not isinstance(invocation, str):
            raise ValueError("Invocation must be a string.")

        if not re.fullmatch(
            INVOCATION_PATTERN,
            invocation
        ):
            raise ValueError("Invalid invocation format.")

    elif tool == "get_audit_trail":

        if (
            "correlation_id" not in arguments
            or not set(arguments).issubset({
                "correlation_id", "limit"
            })
        ):
            raise ValueError("Invalid audit arguments.")

        if not validate_identifier(
            arguments["correlation_id"]
        ):
            raise ValueError("Invalid correlation ID.")

        limit = arguments.get("limit", 200)

        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid audit limit.")

    return arguments


# ============================================================
# Verified response interpretation
# ============================================================

def verify_response(tool, arguments, data, is_error):

    result = {
        "response_verified": False,
        "success": False,
        "decision": None,
        "decision_reason": None,
        "error": None
    }

    if is_error:
        result["error"] = "MCP returned an error."
        return result

    # Simulation must be evaluated separately.
    #
    # A successful simulation may correctly REFUSE
    # an unsafe invocation.

    if tool == "simulate_invocation":

        valid = (
            isinstance(data, dict)
            and data.get("status") == "simulated"
            and data.get("would") in {
                "send", "hold", "refuse", "cannot"
            }
            and data.get("invocation")
                == arguments["invocation"]
            and data.get("sent") is False
        )

        if not valid:
            result["error"] = (
                "Unexpected or unverified simulation response."
            )
            return result

        result.update({
            "response_verified": True,
            "success": True,
            "decision": data["would"],
            "decision_reason": (
                data.get("error")
                or data.get("reason")
            ),
            "physical_execution": False
        })

        return result

    # Tools with a documented status-less response.

    if tool == "list_adapters":

        if isinstance(data, list) and all(
            isinstance(item, str)
            for item in data
        ):
            result["response_verified"] = True
            result["success"] = True
            return result

    if not isinstance(data, dict):
        result["error"] = "Unexpected response format."
        return result

    status = str(data.get("status", "")).lower()

    if status in {
        "error", "failed", "failure", "denied",
        "rejected", "blocked", "refused",
        "timeout", "unauthorized", "forbidden"
    } or data.get("error"):

        result["response_verified"] = True
        result["error"] = (
            data.get("error")
            or data.get("detail")
            or status
        )

        return result

    if tool == "get_audit_trail":

        valid = (
            data.get("correlation_id")
                == arguments["correlation_id"]
            and type(data.get("found")) is int
            and data["found"] >= 0
            and isinstance(data.get("records"), list)
        )

        result["response_verified"] = valid
        result["success"] = valid

        if not valid:
            result["error"] = "Invalid audit response."

        return result

    if tool == "get_rule_schema":

        valid = all(
            key in data
            for key in (
                "rule",
                "trigger_expr",
                "condition",
                "invocation_format"
            )
        )

        if valid:
            result["response_verified"] = True
            result["success"] = True
            return result

    if status not in {
        "ok", "success", "succeeded",
        "completed", "connected"
    }:
        result["error"] = (
            "Unrecognised application response."
        )
        return result

    result["response_verified"] = True
    result["success"] = True

    # Check contract identity and availability.

    if tool == "get_device_contract":

        if data.get("device_id") != arguments["device_id"]:
            result["response_verified"] = False
            result["success"] = False
            result["error"] = "Device ID mismatch."

        elif (
            data.get("contract") is None
            or data.get("capabilities_available") is not True
        ):
            result["success"] = False
            result["error"] = "Device contract unavailable."

    if tool == "list_connected_devices":

        if not isinstance(data.get("devices"), list):
            result["success"] = False
            result["response_verified"] = False
            result["error"] = "Invalid device list."

    if tool == "pull_telemetry":

        # Response receipt is not proof of fresh
        # or physically correct sensor measurements.

        result["telemetry_freshness_verified"] = False

        for key in ("device_id", "telemetry"):

            if key in data and data[key] != arguments[key]:
                result["success"] = False
                result["response_verified"] = False
                result["error"] = (
                    "Telemetry identity mismatch."
                )

    return result


# ============================================================
# Actual MCP execution
# ============================================================

async def execute_verified(tool, arguments, source="direct"):

    report = {
        "version": VERSION,
        "timestamp": timestamp(),
        "model": MODEL,
        "route_source": source,
        "status": "error",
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
        "reply": "",
        "error": None,
        "physical_execution_verified": False
    }

    try:
        validate_arguments(tool, arguments)

    except ValueError as exc:

        report["status"] = "invalid_request"
        report["blocked_tools"] = 1
        report["error"] = str(exc)
        report["reply"] = str(exc)

        return save_evidence(report)

    record = {
        "timestamp": timestamp(),
        "name": tool,
        "arguments": arguments,
        "executed": False,
        "response_received": False,
        "response_verified": False,
        "success": False,
        "application_status": None,
        "result": None,
        "error": None
    }

    report["tool_calls"].append(record)
    report["mcp_attempted"] = True

    try:

        async with legacy.mdp_session() as (session, info):

            report["mcp_connected"] = True

            print(f"[V3 MCP CALL] {tool}")
            print(pretty(arguments))

            record["executed"] = True
            report["tool_count"] = 1

            raw = await session.call_tool(
                tool,
                arguments=arguments
            )

            record["response_received"] = True

            report["response_count"] = 1
            report["mcp_used"] = True

            data = legacy.parse_tool_result(raw)

            record["result"] = data

            if isinstance(data, dict):
                record["application_status"] = data.get(
                    "status"
                )

            verification = verify_response(
                tool,
                arguments,
                data,
                raw.isError
            )

            record.update(verification)

            print("[V3 ACTUAL MCP RESPONSE]")
            print(pretty(data))

    except Exception as exc:

        record["error"] = legacy.redact(str(exc))

    finally:

        report["mcp_session_open"] = False

    if record["success"]:

        report["status"] = "ok"
        report["successful_tools"] = 1

        report["reply"] = (
            "Verified MCP response received.\n"
            + pretty(record["result"])
        )

        if tool == "simulate_invocation":

            report["reply"] += (
                "\nSimulation decision: "
                + str(record["decision"])
                + "\nNo physical command was sent."
            )

        elif tool == "pull_telemetry":

            report["reply"] += (
                "\nSensor freshness and physical accuracy "
                "have not been independently verified."
            )

    else:

        report["failed_tools"] = int(
            record["executed"]
        )

        report["error"] = (
            record["error"]
            or "No verified result."
        )

        if record["response_received"]:
            report["reply"] = (
                "MCP returned a response, but the "
                "requested operation was not verified "
                "as successful.\n"
                + pretty(record["result"])
                + "\n"
                + str(report["error"])
            )

        else:
            report["reply"] = (
                "UNVERIFIED: No MCP tool response "
                "was received.\n"
                + str(report["error"])
            )

    report["verification_note"] = (
        "Actual MCP tool response received."
        if report["response_count"] > 0
        else "No fresh MCP tool response."
    )

    return save_evidence(
        legacy.redact(report)
    )


# ============================================================
# Explicit command router
# ============================================================


def parse_direct_command(message):

    text = message.strip()

    normalized = re.sub(r"\s+", "", text)
    normalized = normalized.rstrip("？?。！!")

    chinese_routes = {
        "读取距离": "/distance",
        "查询距离": "/distance",
        "当前距离是多少": "/distance",
        "距离是多少": "/distance",
        "现在人员距离机器多远": "/distance",
        "现在冲压机前方的人距离机器有多远": "/distance",
        "超声波传感器数据": "/distance",

        "防护门状态": "/guard",
        "读取防护门状态": "/guard",
        "查询防护门状态": "/guard",
        "防护门现在关闭了吗": "/guard",
        "防护门关闭了吗": "/guard",

        "查看设备": "/devices",
        "查询设备": "/devices",
        "当前连接了哪些设备": "/devices",
        "查看设备列表": "/devices",

        "查看冲压机合约": "/contract press_cell",
        "查看冲压机能力": "/capabilities press_cell"
    }

    if normalized in chinese_routes:

        text = chinese_routes[normalized]

        print(
            "[V3 CHINESE ROUTER]",
            text
        )


    if text.startswith("/"):

        parts = shlex.split(text)

        cmd = parts[0].lower()
        args = parts[1:]

        if cmd == "/devices" and not args:
            return "list_connected_devices", {}

        if cmd == "/adapters" and not args:
            return "list_adapters", {}

        if cmd == "/rules" and not args:
            return "list_input_rules", {}

        if cmd == "/rule-schema" and not args:
            return "get_rule_schema", {}

        if cmd == "/scan" and not args:
            return "scan", {}

        if cmd == "/contract" and len(args) == 1:

            return "get_device_contract", {
                "device_id": args[0]
            }

        if cmd == "/capabilities" and len(args) == 1:

            return "list_device_capabilities", {
                "device_id": args[0]
            }

        if cmd == "/distance" and len(args) <= 1:

            return "pull_telemetry", {
                "device_id": args[0] if args else DEFAULT_DEVICE,
                "telemetry": "distance_cm"
            }

        if cmd == "/guard" and not args:

            return "pull_telemetry", {
                "device_id": DEFAULT_DEVICE,
                "telemetry": "guard_closed"
            }

        if cmd == "/telemetry" and len(args) == 2:

            return "pull_telemetry", {
                "device_id": args[0],
                "telemetry": args[1]
            }

        if cmd == "/simulate" and len(args) == 1:

            return "simulate_invocation", {
                "invocation": args[0]
            }

        if cmd == "/audit" and len(args) == 1:

            return "get_audit_trail", {
                "correlation_id": args[0],
                "limit": 200
            }

        raise ValueError(
            "Unsupported or malformed CLI command."
        )

    # Match the explicit English commands used during testing.

    cleaned = re.sub(
        r"\.\s*Return\s+(?:the\s+)?"
        r"(?:complete\s+)?(?:actual\s+|raw\s+)?"
        r"MCP response\.?$",
        "",
        text,
        flags=re.IGNORECASE
    )

    cleaned = cleaned.replace('"', "").replace("'", "")
    cleaned = cleaned.rstrip(".")

    match = re.fullmatch(
        r"Call simulate_invocation with invocation (.+)",
        cleaned,
        re.IGNORECASE
    )

    if match:
        return "simulate_invocation", {
            "invocation": match.group(1)
        }

    match = re.fullmatch(
        r"Call pull_telemetry with device_id "
        r"(\S+) and telemetry (\S+)",
        cleaned,
        re.IGNORECASE
    )

    if match:
        return "pull_telemetry", {
            "device_id": match.group(1),
            "telemetry": match.group(2)
        }

    match = re.fullmatch(
        r"Call (get_device_contract|"
        r"list_device_interfaces|"
        r"list_device_capabilities)"
        r"(?: for| with)? device_id (\S+)",
        cleaned,
        re.IGNORECASE
    )

    if match:
        return match.group(1).lower(), {
            "device_id": match.group(2)
        }

    if cleaned.lower().startswith("call "):

        raise ValueError(
            "Unsupported explicit tool request. "
            "Use a supported slash command."
        )

    return None


# ============================================================
# Qwen intent classification
# ============================================================

ROUTER_PROMPT = """
You are the SafeCell V3.0 read-only intent classifier.

Return a JSON object only:

{
  "tool": "tool_name",
  "arguments": {}
}

Allowed tools:

list_connected_devices
get_device_contract
list_device_interfaces
list_device_capabilities
pull_telemetry
list_adapters
list_input_rules
get_rule_schema

Known devices:

press_cell: Arduino press station
conveyor_line: ESP32 BLE conveyor
cell_wifi: ESP32 Wi-Fi actuator

press_cell readings:
distance_cm, guard_closed

The default device for distance or guard queries is press_cell.

Never execute or propose physical actuation.
Never invent tool responses or sensor values.
Never generate fake MCP output.
Never select simulate_invocation.

If the request is ambiguous, unsupported, asks for
multiple different operations, or asks for actuation,
return:

{"tool": "unsupported", "arguments": {}}

Simulation requests must use explicit /simulate commands.
"""



async def classify_intent(message):

    intent_schema = {
        "type": "object",
        "properties": {
            "tool": {
                "type": "string",
                "enum": sorted(AI_ROUTABLE_TOOLS)
                        + ["unsupported"]
            },
            "arguments": {
                "type": "object",
                "properties": {
                    "device_id": {
                        "type": "string"
                    },
                    "telemetry": {
                        "type": "string"
                    }
                },
                "additionalProperties": False
            }
        },
        "required": [
            "tool",
            "arguments"
        ],
        "additionalProperties": False
    }

    response = await asyncio.wait_for(
        legacy.llm.chat(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": ROUTER_PROMPT + """

Examples:

User: 现在冲压机前方的人距离机器有多远？
Output:
{"tool":"pull_telemetry","arguments":{"device_id":"press_cell","telemetry":"distance_cm"}}

User: 防护门现在关闭了吗？
Output:
{"tool":"pull_telemetry","arguments":{"device_id":"press_cell","telemetry":"guard_closed"}}

User: 当前连接了哪些设备？
Output:
{"tool":"list_connected_devices","arguments":{}}

User: 查看冲压机的设备合约
Output:
{"tool":"get_device_contract","arguments":{"device_id":"press_cell"}}

User: 让冲压机旋转90度
Output:
{"tool":"unsupported","arguments":{}}

Always use device_id, never device.
Always use telemetry, never sensor or name.
"""
                },
                {
                    "role": "user",
                    "content": message
                }
            ],
            format=intent_schema,
            options={
                "temperature": 0
            },
            stream=False
        ),
        timeout=90
    )

    content = response.message.content

    print("[V3 QWEN RAW INTENT]")
    print(legacy.redact(content))

    data = json.loads(content)

    if not isinstance(data, dict):
        raise ValueError("Invalid Qwen intent.")

    tool = data.get("tool")
    arguments = data.get("arguments", {})

    if tool not in AI_ROUTABLE_TOOLS:
        raise ValueError(
            "Unsupported request. "
            "No MCP tool was executed."
        )

    if not isinstance(arguments, dict):
        raise ValueError("Invalid arguments.")

    validate_arguments(tool, arguments)

    if (
        "device_id" in arguments
        and arguments["device_id"] not in KNOWN_DEVICES
    ):
        raise ValueError("Unrecognised project device.")

    return tool, arguments

    response = await asyncio.wait_for(
        legacy.llm.chat(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": ROUTER_PROMPT
                },
                {
                    "role": "user",
                    "content": message
                }
            ],
            format="json",
            stream=False
        ),
        timeout=90
    )

    content = response.message.content

    data = json.loads(content)

    if not isinstance(data, dict):
        raise ValueError("Invalid Qwen intent.")

    tool = data.get("tool")
    arguments = data.get("arguments", {})

    if tool not in AI_ROUTABLE_TOOLS:
        raise ValueError(
            "Unsupported request. No MCP tool was executed."
        )

    validate_arguments(tool, arguments)

    # AI-generated queries are restricted to project devices.

    if (
        "device_id" in arguments
        and arguments["device_id"] not in KNOWN_DEVICES
    ):
        raise ValueError("Unrecognised project device.")

    return tool, arguments


# ============================================================
# Unified chat entry point
# ============================================================

async def process_message(message):
    greetings = {
        "你好", "您好", "hello", "hi", "hey"
    }

    if (
        message.strip().lower().rstrip("！!。") in greetings
        or message.startswith("/ask ")
    ):
        prompt = (
            message[5:].strip()
            if message.startswith("/ask ")
            else message
        )

        try:
            response = await asyncio.wait_for(
                legacy.llm.chat(
                    model=MODEL,
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are SafeCell AI, a helpful "
                                "bilingual robotics assistant. "
                                "This is general chat mode. "
                                "You have no live MCP data or "
                                "hardware control permissions. "
                                "Never claim to have checked "
                                "or controlled a device."
                            )
                        },
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ],
                    stream=False
                ),
                timeout=90
            )

            return {
                "version": VERSION,
                "mode": "general_chat",
                "status": "ok",
                "reply": (
                    "[General Chat - No live MCP data]\n"
                    + response.message.content
                ),
                "mcp_connected": False,
                "mcp_used": False,
                "tool_count": 0,
                "response_count": 0,
                "successful_tools": 0,
                "physical_execution_verified": False
            }

        except Exception as exc:
            return {
                "status": "error",
                "mode": "general_chat",
                "reply": legacy.redact(str(exc)),
                "mcp_used": False,
                "tool_count": 0,
                "response_count": 0
            }
            
    try:

        direct = parse_direct_command(message)

        if direct:

            tool, arguments = direct

            return await execute_verified(
                tool,
                arguments,
                source="deterministic_router"
            )

        print("[V3 QWEN] Classifying read-only intent...")

        tool, arguments = await classify_intent(message)

        print("[V3 VALIDATED INTENT]")
        print(pretty({
            "tool": tool,
            "arguments": arguments
        }))

        return await execute_verified(
            tool,
            arguments,
            source="qwen_intent_router"
        )

    except Exception as exc:

        reason = legacy.redact(str(exc))

        return save_evidence({
            "version": VERSION,
            "timestamp": timestamp(),
            "model": MODEL,
            "status": "invalid_request",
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
            "reply": (
                "UNVERIFIED: No MCP tool was called.\n"
                + reason
            ),
            "error": reason
        })


# ============================================================
# Deterministic safety assessment
# ============================================================

def evaluate_safety(data):

    distance = data.get("distance_cm")
    age = data.get("telemetry_age_s")
    online = data.get("device_online", False)

    guard = data.get("guard_closed")
    estop = data.get("estop_active")
    reset_verified = data.get("reset_verified", False)

    decision = decision_to_dict(
        evaluate_zone(
            distance_cm=distance,
            telemetry_age_s=age,
            device_online=online
        )
    )

    zone = decision.get("zone_status")

    # Existing Safety Engine V1.0 used a different
    # boundary at exactly 50 cm.

    if zone == "CLEAR" and distance == WARNING_DISTANCE_CM:
        zone = "WARNING"

    guard_verified_closed = (
        guard is True
        or (type(guard) is int and guard == 1)
    )

    reasons = []

    if zone != "CLEAR":
        reasons.append("Distance zone is not clear.")

    if not guard_verified_closed:
        reasons.append("Guard is open or unverified.")

    if estop is not False:
        reasons.append("Emergency stop is active or unknown.")

    if reset_verified is not True:
        reasons.append("Authorised reset is unverified.")

    return {
        "version": VERSION,
        "timestamp": timestamp(),
        "assessment_type": "hypothetical_input",
        "zone_status": zone,
        "distance_cm": decision.get("distance_cm"),
        "telemetry_age_s": decision.get("telemetry_age_s"),
        "guard_closed": guard,
        "estop_active": estop,
        "hypothetical_conditions_met": not reasons,
        "warning_required": bool(reasons),
        "eligible_for_approval": False,
        "machine_permitted": False,
        "reasons": reasons,
        "live_hardware_state_verified": False,
        "note": (
            "Caller-supplied data is not authenticated "
            "live telemetry. This assessment cannot "
            "authorise machine startup."
        )
    }


# ============================================================
# FastAPI integration
# ============================================================

app = legacy.app

app.title = "SafeCell AI Backend V3"
app.version = VERSION

# Replace selected V2.1 routes without modifying service.py.

REPLACED_ROUTES = {
    "/api/chat",
    "/api/simulate",
    "/api/telemetry",
    "/api/devices",
    "/api/contract/{device_id}",
    "/api/audit"
}

app.router.routes[:] = [
    route
    for route in app.router.routes
    if getattr(route, "path", None)
       not in REPLACED_ROUTES
]

app.openapi_schema = None

AUTH = [
    Depends(legacy.verify_api_key)
]


def api_response(report, flatten=False):

    body = dict(report)

    if flatten and report.get("tool_calls"):
        body.update(report["tool_calls"][0])

    status = report.get("status")

    if status == "invalid_request":
        code = 400

    elif status == "ok":
        code = 200

    else:
        code = 502

    return JSONResponse(
        content=jsonable_encoder(
            legacy.redact(body)
        ),
        status_code=code
    )


@app.post("/api/chat", dependencies=AUTH)
async def api_chat(request: legacy.ChatRequest):

    report = await process_message(request.message)

    return api_response(report)


@app.post("/api/simulate", dependencies=AUTH)
async def api_simulate(request: legacy.ToolRequest):

    report = await execute_verified(
        "simulate_invocation",
        request.arguments,
        source="rest_api"
    )

    return api_response(report, flatten=True)


@app.post("/api/telemetry", dependencies=AUTH)
async def api_telemetry(request: legacy.ToolRequest):

    report = await execute_verified(
        "pull_telemetry",
        request.arguments,
        source="rest_api"
    )

    return api_response(report, flatten=True)


@app.get("/api/devices", dependencies=AUTH)
async def api_devices():

    report = await execute_verified(
        "list_connected_devices",
        {},
        source="rest_api"
    )

    return api_response(report, flatten=True)


@app.get(
    "/api/contract/{device_id}",
    dependencies=AUTH
)
async def api_contract(device_id: str):

    report = await execute_verified(
        "get_device_contract",
        {"device_id": device_id},
        source="rest_api"
    )

    return api_response(report, flatten=True)


@app.post("/api/audit", dependencies=AUTH)
async def api_audit(request: legacy.ToolRequest):

    report = await execute_verified(
        "get_audit_trail",
        request.arguments,
        source="rest_api"
    )

    return api_response(report, flatten=True)


@app.post("/api/safety/evaluate", dependencies=AUTH)
async def api_safety(data: dict):

    result = evaluate_safety(data)

    return JSONResponse(
        content=jsonable_encoder(
            save_evidence(result)
        )
    )


@app.get("/api/version", dependencies=AUTH)
async def api_version():

    return {
        "version": VERSION,
        "model": MODEL,
        "default_device": DEFAULT_DEVICE,
        "deterministic_routing": True,
        "simulation_supported": True,
        "autonomous_actuation": False,
        "evidence_recording": True
    }


# ============================================================
# Terminal interface
# ============================================================

HELP = """
SafeCell V3.0 Commands

/devices
/adapters
/contract DEVICE_ID
/capabilities DEVICE_ID

/distance
/distance DEVICE_ID
/guard
/telemetry DEVICE_ID TELEMETRY_NAME

/simulate INVOCATION

/rules
/rule-schema
/audit CORRELATION_ID
/scan

/help
exit

Natural-language read-only requests are also supported.

Physical actuation and device connection changes
are intentionally unavailable in V3 chat.
"""


async def terminal():

    print("=" * 60)
    print("SAFECELL AI BACKEND")
    print(f"Version: {VERSION}")
    print(f"Model: {MODEL}")
    print(f"Default device: {DEFAULT_DEVICE}")
    print("Deterministic MCP routing: ENABLED")
    print("Autonomous actuation: DISABLED")
    print("=" * 60)

    print(HELP)

    while True:

        try:
            message = input("\nYou: ").strip()

        except (EOFError, KeyboardInterrupt):
            break

        if message.lower() in {
            "exit", "quit", "/exit"
        }:
            break

        if not message:
            continue

        if message == "/help":
            print(HELP)
            continue

        if message == "/clear":
            print("[V3] Requests are stateless.")
            continue

        report = await process_message(message)

        print("\nSafeCell V3:")
        print(report.get("reply"))

        print("-" * 60)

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

        print(
            "Evidence:",
            report.get("evidence_file")
        )

        print("-" * 60)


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
