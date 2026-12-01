import time

from fastapi.testclient import TestClient

from allowlist import AllowList
from audit import AuditLog, claims_csv, verify
from passkey import enroll_begin
from rulebook import validate_csv_text
from telemetry import STALE_AFTER_S, TelemetryStore
from worker import app

H = {"Authorization": "Bearer demo-token"}
client = TestClient(app)

def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

def test_rulebook_validation():
    csv = ("device_id,device_name,model,manufacturer,version,capabilities,policies,constraints,sequence,issuer,signature\n"
           "press_cell,Press,press_cell,T,0.1,"
           '"[{""name"":""press_stop"",""kind"":""action"",""risk"":""low"",""params"":[],""safe_state"":true}]",'
           '"[]","[]",,,\n')
    errs = validate_csv_text(csv)
    assert errs == [], errs
    # bad: signed columns filled
    bad = csv.replace(",,,\n", ",seq,iss,sig\n")
    assert validate_csv_text(bad)

def test_allowlist():
    al = AllowList()
    al.parse_lines("usb_serial=/dev/ttyACM0\nwifi=192.168.1.50:3333")
    assert al.is_allowed("usb_serial", "/dev/ttyACM0")
    assert not al.is_allowed("usb_serial", "/dev/ttyUSB0")
    try:
        al.parse_lines("foo=bar")
        assert False
    except ValueError:
        pass

def test_telemetry_freshness():
    ts = TelemetryStore()
    r = ts.push("d", "t", 5)
    assert ts.status("d", "t") == "OK"
    r.ts -= STALE_AFTER_S + 1
    assert ts.status("d", "t") == "STALE"

def test_audit_chain():
    import os
    import tempfile
    p = os.path.join(tempfile.gettempdir(), "t_audit.jsonl")
    if os.path.exists(p):
        os.remove(p)
    a = AuditLog(p)
    a.write("c", "tool", {"x": 1}, "ok", "d")
    a.write("c", "tool2", {}, "ok")
    v = verify(p)
    assert v["ok"] and v["entries"] == 2
    # tamper
    lines = open(p).read().splitlines()
    lines[0] = lines[0].replace('"ok"', '"nope"')
    open(p, "w").write("\n".join(lines) + "\n")
    v2 = verify(p)
    assert not v2["ok"]

def test_mcp_tools_list():
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=H)
    assert r.status_code == 200
    tools = [t["name"] for t in r.json()["result"]["tools"]]
    assert "invoke_direct" in tools and "pull_telemetry" in tools

def test_invoke_refused():
    r = client.post("/invoke_direct", json={"invocation": "cell_wifi.wifi.set_indicator_color:255,255,255"}, headers=H)
    assert r.status_code == 403

def test_approval_hold_and_dispatch():
    r = client.post("/invoke_direct", json={"invocation": "press_cell.usb_serial.press_set:90"}, headers=H)
    assert r.status_code == 200
    aid = r.json()["approval_id"]
    r2 = client.post("/approve", json={"approval_id": aid}, headers=H)
    assert r2.status_code == 200
    assert r2.json()["status"] == "actuation.dispatched"

def test_lease_expiry():
    client.post("/lease/start", json={"device_id": "cell_wifi", "ms": 100, "max_run": 200, "safe": "actuator_retract"}, headers=H)
    time.sleep(0.25)
    r = client.post("/lease/check", json={"device_id": "cell_wifi"}, headers=H)
    assert r.json().get("expired") is True

def test_passkey_enroll_and_auth():
    enroll_begin("alice")
    # mock ceremony: we can't run real WebAuthn in tests; check begin returns options
    opts = enroll_begin("bob")
    assert "challenge" in opts or "publicKey" in opts or "rp" in opts

def test_claims_csv():
    csv = claims_csv([{"requirement": "Core 2", "shows": "working", "correlation_id": "abc", "what happened": "x,y"}])
    assert "Core 2" in csv and '"x,y"' in csv

def test_connect_refused():
    r = client.post("/connect_device", json={"adapter": "wifi", "address": "1.2.3.4:3333", "device_id": "x"}, headers=H)
    assert r.status_code == 403

def test_verify_audit():
    r = client.get("/verify_audit", headers=H)
    assert r.json()["ok"] is True
