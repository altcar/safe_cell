"""Mock MDP station: devices, rulebooks, telemetry, leases, approvals, audit."""
from __future__ import annotations

import json
import time
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, Request

from allowlist import AllowList
from audit import AuditLog
from passkey import (
    auth_begin,
    auth_complete,
    enroll_begin,
    enroll_complete,
)
from rulebook import validate_csv_text
from telemetry import TelemetryStore

app = FastAPI(title="Safe Cell Mock MDP", version="1.0.0")
AUDIT = AuditLog("audit.jsonl")
TELE = TelemetryStore()
ALLOW = AllowList()
ALLOW.parse_lines(["usb_serial=/dev/ttyACM0", "wifi=192.168.1.50:3333", "wifi=192.168.1.51:3333", "ble=AA:BB:CC:DD:EE:FF"])

TOKENS = {"demo-token": {"sub": "team1", "scopes": "read read:telemetry connect actuate", "exp": time.time() + 12 * 3600}}
DEVICES: dict[str, dict] = {}
RULEBOOKS: dict[str, dict] = {}
RULES: list[dict] = []
LEASES: dict[str, dict] = {}
PENDING_APPROVALS: dict[str, dict] = {}
SCANS: list[dict] = []

def _now(): return time.time()

def auth(authorization: str = Header(None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    tok = authorization.split(" ", 1)[1]
    info = TOKENS.get(tok)
    if not info:
        raise HTTPException(401, "invalid token")
    if info["exp"] < _now():
        raise HTTPException(401, "token expired")
    return info

def scope_ok(info: dict, scope: str) -> bool:
    return scope in info["scopes"].split()

def audit(client, tool, args, status, detail=""):
    return AUDIT.write(client, tool, args, status, detail)

DEVICE_TIER = 3
DEVICE_CONTRACTS = {
    "press_cell": {"device_id": "press_cell", "adapter": "usb_serial", "tier": 3,
        "capabilities": [
            {"name": "press_set", "kind": "action", "risk": "medium", "params": [{"name": "angle", "type": "int"}], "outcome": "human_confirmation", "safe_state_command": "press_retract"},
            {"name": "press_retract", "kind": "action", "risk": "low", "params": [], "safe_state": True},
            {"name": "press_stop", "kind": "action", "risk": "low", "params": [], "safe_state": True},
            {"name": "run_led_on", "kind": "action", "risk": "low", "params": [], "safe_state_command": "run_led_off"},
            {"name": "run_led_off", "kind": "action", "risk": "low", "params": [], "safe_state": True},
            {"name": "alarm_beep", "kind": "action", "risk": "low", "params": [{"name": "ms", "type": "int"}]},
            {"name": "lcd_status", "kind": "action", "risk": "low", "params": [{"name": "code", "type": "int"}]},
            {"name": "distance_cm", "kind": "telemetry", "risk": "low", "params": []},
            {"name": "guard_closed", "kind": "telemetry", "risk": "low", "params": []},
        ],
        "constraints": [{"capability": "press_set", "param": "angle", "type": "range", "min": 0, "max": 120},
                        {"capability": "alarm_beep", "param": "ms", "type": "range", "min": 0, "max": 1000}],
    },
    "conveyor_line": {"device_id": "conveyor_line", "adapter": "wifi", "tier": 3,
        "capabilities": [
            {"name": "conveyor_start", "kind": "action", "risk": "medium", "params": [], "lease_ms": 5000, "max_run_s": 30, "safe_state_command": "conveyor_stop"},
            {"name": "conveyor_stop", "kind": "action", "risk": "low", "params": [], "safe_state": True},
            {"name": "andon_green", "kind": "action", "risk": "low", "params": [], "safe_state_command": "andon_red"},
            {"name": "andon_yellow", "kind": "action", "risk": "low", "params": [], "safe_state_command": "andon_red"},
            {"name": "andon_red", "kind": "action", "risk": "low", "params": [], "safe_state": True},
            {"name": "set_indicator_color", "kind": "action", "risk": "medium", "params": [{"name": "r", "type": "int"}, {"name": "g", "type": "int"}, {"name": "b", "type": "int"}], "safe_state_command": "set_indicator_off"},
            {"name": "set_indicator_off", "kind": "action", "risk": "low", "params": [], "safe_state": True},
            {"name": "temp_c", "kind": "telemetry", "risk": "low", "params": []},
            {"name": "humidity_pct", "kind": "telemetry", "risk": "low", "params": []},
        ],
        "constraints": [{"capability": "set_indicator_color", "param": "*", "type": "magnitude", "scale_max": 255, "max_pct": 50}],
    },
    "cell_wifi": {"device_id": "cell_wifi", "adapter": "wifi", "tier": 3,
        "capabilities": [
            {"name": "set_indicator_color", "kind": "action", "risk": "medium", "params": [{"name": "r", "type": "int"}, {"name": "g", "type": "int"}, {"name": "b", "type": "int"}], "safe_state_command": "set_indicator_off"},
            {"name": "set_indicator_off", "kind": "action", "risk": "low", "params": [], "safe_state": True},
            {"name": "actuator_set_position", "kind": "action", "risk": "medium", "params": [{"name": "angle", "type": "int"}], "safe_state_command": "actuator_retract"},
            {"name": "actuator_retract", "kind": "action", "risk": "low", "params": [], "safe_state": True},
        ],
        "constraints": [{"capability": "actuator_set_position", "param": "angle", "type": "range", "min": 0, "max": 120},
                        {"capability": "set_indicator_color", "param": "*", "type": "magnitude", "scale_max": 255, "max_pct": 80}],
    },
}

def _risk_ok(risk: str) -> bool:
    return risk in {"low", "medium"}

def _check_limits(dev_id: str, action: str, args: str) -> tuple[bool, str]:
    c = DEVICE_CONTRACTS[dev_id]
    # find capability
    cap = next((x for x in c["capabilities"] if x["name"] == action), None)
    if not cap:
        return False, "capability_not_found"
    if cap.get("risk") not in {"low", "medium"}:
        return False, "device_tier_insufficient"
    # parse constraints
    for cons in c.get("constraints", []):
        if cons.get("capability") != action:
            continue
        ctype = cons.get("type")
        if ctype == "range":
            try:
                v = int(args)
            except ValueError:
                return False, "bad_arg"
            if v < cons["min"] or v > cons["max"]:
                return False, "range_violation"
        elif ctype == "magnitude":
            try:
                parts = [int(x) for x in args.split(",")]
            except ValueError:
                return False, "bad_arg"
            scale = cons.get("scale_max", 255)
            maxpct = cons.get("max_pct", 100)
            limit = int(scale * maxpct / 100)
            if any(p > limit for p in parts):
                return False, "magnitude_violation"
        elif ctype == "rate":
            # tracked loosely; always allow in mock
            pass
    return True, "ok"

# ---------- REST endpoints ----------
@app.get("/health")
def health():
    return {"status": "ok", "service": "mock-mdp", "time": _now()}

@app.get("/list_adapters")
def list_adapters(info=Depends(auth)):
    return ["usb_serial", "ble", "wifi", "mqtt"]

@app.get("/list_connected_devices")
def list_connected_devices(info=Depends(auth)):
    return {"devices": list(DEVICES.values())}

@app.post("/scan")
def scan(info=Depends(auth)):
    return {"count": len(SCANS), "devices": SCANS}

@app.post("/connect_device")
def connect_device(body: dict, info=Depends(auth)):
    adapter = body.get("adapter")
    address = body.get("address")
    if not ALLOW.is_allowed(adapter, address):
        audit(info["sub"], "connect_device", body, "denied", "address not on allow-list")
        raise HTTPException(403, "device.connect_refused")
    dev_id = body.get("device_id") or address
    # resolve device_id from rulebook if present
    DEVICES[dev_id] = {"device_id": dev_id, "adapter": adapter, "address": address, "connected_at": _now()}
    audit(info["sub"], "connect_device", body, "ok", f"connected {dev_id}")
    return {"status": "connected", "device_id": dev_id}

@app.get("/get_device_contract")
def get_device_contract(device_id: str, info=Depends(auth)):
    c = DEVICE_CONTRACTS.get(device_id)
    if not c:
        raise HTTPException(404, "unknown device")
    return c

@app.post("/pull_telemetry")
def pull_telemetry(body: dict, info=Depends(auth)):
    dev = body.get("device_id")
    name = body.get("telemetry", "distance_cm")
    r = TELE.get(dev, name)
    if r is None:
        audit(info["sub"], "pull_telemetry", body, "not_found", "no reading")
        raise HTTPException(404, "no telemetry")
    status = "stale" if r.stale else "ok"
    audit(info["sub"], "pull_telemetry", body, status, f"{name}={r.value}")
    return {"device_id": dev, "telemetry": name, "value": r.value, "age_s": round(r.age, 2), "status": status}

@app.get("/get_rule_schema")
def get_rule_schema(info=Depends(auth)):
    try:
        json.load(open("rule_schema.json")) if False else None
    except Exception:
        pass
    return {"rule": {"description": "string", "enabled": "bool", "when": "trigger_expr", "execution": {"mode": "once|loop", "on_start": [], "on_stop": []}},
            "trigger_expr": {"op": "any|all", "items": [], "telemetry": {"device_id": "str", "name": "str", "op": "<=", "value": "any"}, "event": {}, "time": {}},
            "condition": {"telemetry": {}, "all": [], "any": [], "not": {}},
            "invocation_format": "<device_id>.<adapter>.<interface>[:args]",
            "notes": ["mock schema"]}

@app.get("/list_input_rules")
def list_input_rules(info=Depends(auth)):
    return {"rules": RULES}

@app.post("/simulate_invocation")
def simulate_invocation(body: dict, info=Depends(auth)):
    inv = body.get("invocation", "")
    parts = inv.split(":")
    head = parts[0]
    args = parts[1] if len(parts) > 1 else ""
    segs = head.split(".")
    if len(segs) != 3:
        return {"status": "invalid_format", "invocation": inv}
    dev, adapter, action = segs
    if dev not in DEVICE_CONTRACTS:
        return {"status": "device_unknown", "invocation": inv}
    # adapter allow-list is checked at connect time; here we only validate format
    ok, reason = _check_limits(dev, action, args)
    audit(info["sub"], "simulate_invocation", body, "simulated" if ok else reason, "dry run")
    return {"status": "simulated" if ok else "denied", "reason": None if ok else reason, "invocation": inv}

@app.post("/invoke_direct")
def invoke_direct(body: dict, info=Depends(auth)):
    if not scope_ok(info, "actuate"):
        raise HTTPException(403, "scope missing: actuate")
    inv = body.get("invocation", "")
    parts = inv.split(":")
    head = parts[0]
    args = parts[1] if len(parts) > 1 else ""
    segs = head.split(".")
    if len(segs) != 3:
        raise HTTPException(400, "bad invocation format")
    dev, adapter, action = segs
    if dev not in DEVICE_CONTRACTS:
        raise HTTPException(404, "unknown device")
    # approval check
    cap = next((c for c in DEVICE_CONTRACTS[dev]["capabilities"] if c["name"] == action), None)
    if not cap:
        raise HTTPException(404, "capability not found")
    if cap.get("outcome") == "human_confirmation":
        pid = str(uuid.uuid4())
        PENDING_APPROVALS[pid] = {"invocation": inv, "client": info["sub"], "created": _now(), "approved": False}
        audit(info["sub"], "invoke_direct", body, "approval_pending", f"held: {inv}")
        return {"status": "approval_pending", "approval_id": pid, "invocation": inv}
    ok, reason = _check_limits(dev, action, args)
    if not ok:
        audit(info["sub"], "invoke_direct", body, "denied", reason)
        raise HTTPException(403, reason)
    audit(info["sub"], "invoke_direct", body, "dispatched", f"{inv} sent")
    return {"status": "actuation.dispatched", "invocation": inv, "correlation_id": str(uuid.uuid4())[:16]}

@app.post("/approve")
def approve(body: dict, info=Depends(auth)):
    pid = body.get("approval_id")
    p = PENDING_APPROVALS.get(pid)
    if not p:
        raise HTTPException(404, "unknown approval")
    if _now() - p["created"] > 120:
        del PENDING_APPROVALS[pid]
        audit(info["sub"], "approve", body, "timeout", "approval expired")
        raise HTTPException(408, "approval timed out")
    p["approved"] = True
    inv = p["invocation"]
    audit(info["sub"], "approve", body, "approval.granted", f"approved {inv}")
    audit(info["sub"], "invoke_direct", {"invocation": inv}, "dispatched", f"{inv} sent after approval")
    del PENDING_APPROVALS[pid]
    return {"status": "actuation.dispatched", "invocation": inv}

@app.post("/stop_running_rule")
def stop_running_rule(body: dict, info=Depends(auth)):
    audit(info["sub"], "stop_running_rule", body, "ok", "all rules stopped (mock)")
    return {"status": "ok"}

@app.post("/cancel_invocation")
def cancel_invocation(body: dict, info=Depends(auth)):
    audit(info["sub"], "cancel_invocation", body, "ok", "cancelled (mock)")
    return {"status": "ok"}

@app.post("/disconnect_device")
def disconnect_device(body: dict, info=Depends(auth)):
    dev = body.get("device_id")
    DEVICES.pop(dev, None)
    audit(info["sub"], "disconnect_device", body, "ok", f"disconnected {dev}")
    return {"status": "ok"}

@app.get("/get_audit_trail")
def get_audit_trail(correlation_id: str = "", limit: int = 200, info=Depends(auth)):
    lines = []
    if AUDIT.path.exists():
        for line in AUDIT.path.open(encoding="utf-8"):
            if line.strip():
                lines.append(json.loads(line))
    if correlation_id:
        lines = [entry for entry in lines if correlation_id in json.dumps(entry)]
    return {"correlation_id": correlation_id, "found": len(lines), "records": lines[-limit:]}

@app.get("/verify_audit")
@app.post("/verify_audit")
def verify_audit(info=Depends(auth)):
    return __import__("audit").verify(AUDIT.path)

@app.post("/rulebook/submit")
def rulebook_submit(body: dict, info=Depends(auth)):
    csv_text = body.get("csv", "")
    errors = validate_csv_text(csv_text)
    if errors:
        return {"submitted": False, "errors": errors}
    allow = body.get("allow", [])
    al = AllowList()
    try:
        al.parse_lines(allow)
    except ValueError as e:
        return {"submitted": False, "errors": [str(e)]}
    sub_id = str(uuid.uuid4())[:8]
    RULEBOOKS[sub_id] = {"id": sub_id, "csv": csv_text, "allow": al.to_dict(), "status": "signed", "signed_at": _now()}
    audit(info["sub"], "rulebook.submit", {"submission": sub_id}, "ok", f"signed {sub_id}")
    return {"submitted": True, "submission_id": sub_id, "status": "signed"}

@app.post("/lease/start")
def lease_start(body: dict, info=Depends(auth)):
    dev = body.get("device_id")
    ms = body.get("ms", 5000)
    maxrun = body.get("max_run", 30000)
    safe = body.get("safe", "conveyor_stop")
    LEASES[dev] = {"active": True, "started": _now(), "last_renew": _now(), "ms": ms, "max_run": maxrun, "safe": safe}
    audit(info["sub"], "lease_start", body, "ok", f"lease armed for {dev}")
    return {"status": "device.lease_started", "device_id": dev}

@app.post("/lease/renew")
def lease_renew(body: dict, info=Depends(auth)):
    dev = body.get("device_id")
    safe = body.get("safe")
    L = LEASES.get(dev)
    if not L or not L["active"] or L["safe"] != safe:
        raise HTTPException(400, "no active lease")
    L["last_renew"] = _now()
    return {"status": "ok"}

@app.post("/lease/end")
def lease_end(body: dict, info=Depends(auth)):
    dev = body.get("device_id")
    if dev in LEASES:
        LEASES[dev]["active"] = False
    return {"status": "ok"}

@app.post("/lease/check")
def lease_check(body: dict, info=Depends(auth)):
    dev = body.get("device_id")
    L = LEASES.get(dev)
    if not L or not L["active"]:
        return {"expired": False, "active": False}
    now = _now()
    if now - L["started"] >= L["max_run"] / 1000.0:
        L["active"] = False
        audit("system", "lease_expired", {"device_id": dev}, "device.lease_expired", f"max_run: {L['safe']}")
        return {"expired": True, "reason": "max_run", "safe_command": L["safe"]}
    if now - L["last_renew"] >= L["ms"] / 1000.0:
        L["active"] = False
        audit("system", "lease_expired", {"device_id": dev}, "device.lease_expired", f"no_renewal: {L['safe']}")
        return {"expired": True, "reason": "no_renewal", "safe_command": L["safe"]}
    return {"expired": False, "active": True}

@app.post("/rule/register")
def rule_register(body: dict, info=Depends(auth)):
    RULES.append(body.get("rule", {}))
    audit(info["sub"], "rule.register", body, "ok", "rule registered")
    return {"status": "ok", "count": len(RULES)}

@app.post("/rule/stop")
def rule_stop(body: dict, info=Depends(auth)):
    audit(info["sub"], "stop_running_rule", body, "ok", "stopped")
    return {"status": "ok"}

@app.post("/rule/remove")
def rule_remove(body: dict, info=Depends(auth)):
    audit(info["sub"], "remove_rule", body, "ok", "removed")
    return {"status": "ok"}

@app.post("/telemetry/push")
def telemetry_push(body: dict, info=Depends(auth)):
    TELE.push(body["device_id"], body["telemetry"], body["value"])
    audit(info["sub"], "telemetry.push", body, "ok", f"{body['device_id']} {body['telemetry']}={body['value']}")
    return {"status": "ok"}

@app.get("/passkey/enroll/begin")
def passkey_enroll_begin(user: str, info=Depends(auth)):
    return enroll_begin(user)

@app.post("/passkey/enroll/complete")
def passkey_enroll_complete(body: dict, info=Depends(auth)):
    return enroll_complete(body["user"], body["response"])

@app.get("/passkey/auth/begin")
def passkey_auth_begin(user: str, info=Depends(auth)):
    return auth_begin(user)

@app.post("/passkey/auth/complete")
def passkey_auth_complete(body: dict, info=Depends(auth)):
    return auth_complete(body["user"], body["response"])

@app.post("/claims/export")
def claims_export(body: dict, info=Depends(auth)):
    records = body.get("records", [])
    return {"csv": __import__("audit").claims_csv(records)}

# ---------- MCP JSON-RPC shim ----------
TOOLS = [
    "list_adapters", "list_connected_devices", "get_device_contract", "list_input_rules",
    "get_rule_schema", "get_audit_trail", "pull_telemetry", "scan", "connect_device",
    "simulate_invocation", "invoke_direct",
]

@app.post("/mcp")
async def mcp_rpc(request: Request, info=Depends(auth)):
    body = await request.json()
    method = body.get("method")
    rid = body.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "safe-cell-mock", "version": "1.0.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [{"name": t, "description": t, "inputSchema": {"type": "object"}} for t in TOOLS]}}
    if method == "tools/call":
        name = body["params"]["name"]
        args = body["params"].get("arguments", {})
        # dispatch to local function by name
        globals().get(name)
        # map tool names to handlers
        handlers = {
            "list_adapters": lambda a: list_adapters(info),
            "list_connected_devices": lambda a: list_connected_devices(info),
            "get_device_contract": lambda a: get_device_contract(a.get("device_id"), info),
            "list_input_rules": lambda a: list_input_rules(info),
            "get_rule_schema": lambda a: get_rule_schema(info),
            "get_audit_trail": lambda a: get_audit_trail(a.get("correlation_id", ""), a.get("limit", 200), info),
            "pull_telemetry": lambda a: pull_telemetry(a, info),
            "scan": lambda a: scan(info),
            "connect_device": lambda a: connect_device(a, info),
            "simulate_invocation": lambda a: simulate_invocation(a, info),
            "invoke_direct": lambda a: invoke_direct(a, info),
        }
        if name not in handlers:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "tool not found"}}
        try:
            res = handlers[name](args)
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": json.dumps(res)}]}}
        except HTTPException as e:
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": json.dumps({"error": e.detail})}], "isError": True}}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}
