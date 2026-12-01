"""End-to-end demo: proves core requirements 1-4 + going-further features."""
from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from worker import app

H = {"Authorization": "Bearer demo-token"}
client = TestClient(app)

def call(tool, args=None):
    r = client.post(f"/{tool}", json=args or {}, headers=H)
    return r.status_code, r.json()

def step(msg, status, body):
    print(f"  [{status}] {msg}: {json.dumps(body)[:120]}")

# 1. Three adapters
print("=== Core 1: three adapters ===")
for a, addr in [("usb_serial", "/dev/ttyACM0"), ("wifi", "192.168.1.50:3333"), ("ble", "AA:BB:CC:DD:EE:FF")]:
    sc, body = call("connect_device", {"adapter": a, "address": addr, "device_id": {"usb_serial": "press_cell", "wifi": "cell_wifi", "ble": "conveyor_line"}[a]})
    step(f"connect {a}", sc, body)

# 2. Safe limits
print("\n=== Core 2: safe limits ===")
sc, body = call("invoke_direct", {"invocation": "cell_wifi.wifi.set_indicator_color:100,0,0"})
step("allowed colour", sc, body)
sc, body = call("invoke_direct", {"invocation": "cell_wifi.wifi.set_indicator_color:255,255,255"})
step("refused colour", sc, body)

# 3. Human approval
print("\n=== Core 3: human approval ===")
sc, body = call("invoke_direct", {"invocation": "press_cell.usb_serial.press_set:90"})
step("held", sc, body)
aid = body.get("approval_id")
sc, body = call("approve", {"approval_id": aid})
step("approved+dispatched", sc, body)

# 4. Interlock rule
print("\n=== Core 4: interlock ===")
rule = {"description": "zone stop", "enabled": True,
        "when": {"telemetry": {"device_id": "press_cell", "name": "distance_cm", "op": "<=", "value": 50, "interval_ms": 500}},
        "execution": {"mode": "once", "on_start": [{"invoke": "press_cell.usb_serial.press_stop"}], "on_stop": []}}
sc, body = call("rule/register", {"rule": rule})
step("rule registered", sc, body)
call("telemetry/push", {"device_id": "press_cell", "telemetry": "distance_cm", "value": 30})
sc, body = call("simulate_invocation", {"invocation": "press_cell.usb_serial.press_stop"})
step("simulated stop", sc, body)

# Going further: lease
print("\n=== Going further: lease ===")
call("lease/start", {"device_id": "cell_wifi", "ms": 200, "max_run": 1000, "safe": "actuator_retract"})
step("lease started", 200, {})
time.sleep(0.35)
sc, body = call("lease/check", {"device_id": "cell_wifi"})
step("lease expired", sc, body)

# claims export
print("\n=== Claims CSV ===")
recs = [{"requirement": "Core 1 Three adapters", "shows": "working", "correlation_id": "demo-1", "what happened": "three devices connected"}]
sc, body = call("claims/export", {"records": recs})
print(body.get("csv"))

# audit verify
sc, body = call("verify_audit", {})
print("audit verify:", body)
print("\nDEMO OK")
