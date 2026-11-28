"""Safe Cell MCP server: prompt-driven access to the MDP station.

Sits in front of the station's MCP endpoint and exposes a SAFE subset:
inspect, scan, connect, simulate, and build/validate/submit rulebooks.
It deliberately does NOT expose invoke_direct, invoke_rule_by_id,
stop_running_rule, cancel_invocation or disconnect_device.

Run (stdio, for Claude Code / any MCP client), from software/:
    backend/.venv/bin/python -m mcp_server.server

Token: MDP_TOKEN env var or software/secrets/mdp_token (never logged).
"""

from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

SOFTWARE = Path(__file__).resolve().parents[1]
REPO = SOFTWARE.parent
sys.path.insert(0, str(SOFTWARE))
sys.path.insert(0, str(REPO / "hardware" / "tools"))

import gen_rulebook  # noqa: E402  (hardware/tools/gen_rulebook.py)
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mdp_client import MDPClient, MDPError  # noqa: E402

STATION_WEB = "https://mdp-station-1.tail1f333f.ts.net"

mcp = MCPServer(
    "safe-cell-mdp",
    instructions=(
        "Tools for the Safe Cell MDP station. Read and connect only: this server "
        "cannot start or stop machinery. The safety interlock (distance_cm > 50) is "
        "enforced by the MDP, not by you. Always call get_rule_schema before "
        "proposing a rule. rulebook_submit sends a rulebook to the organizers' desk: "
        "only call it with confirm=true after the user explicitly approves."
    ),
)

_client: MDPClient | None = None


def _mdp() -> MDPClient:
    global _client
    if _client is None:
        _client = MDPClient()
    return _client


def _call(tool: str, args: dict | None = None):
    try:
        return _mdp().call(tool, args or {})
    except MDPError:
        # Session may be stale: reconnect once, then surface the error.
        _mdp().connect()
        return _mdp().call(tool, args or {})


# ---------------------------------------------------------------- station


@mcp.tool()
def mdp_status() -> dict:
    """Connection check: identity, token expiry, adapters and connected devices."""
    c = _mdp()
    left = c.seconds_until_expiry()
    info = c.connect()
    return {
        "endpoint": c.url,
        "identity": c.claims.get("sub"),
        "scopes": c.claims.get("scope"),
        "token_hours_left": None if left is None else round(left / 3600, 1),
        "server": info.get("serverInfo"),
        "adapters": _call("list_adapters"),
        "devices": [d["device_id"] for d in _call("list_connected_devices").get("devices", [])],
    }


@mcp.tool()
def list_devices() -> dict:
    """List devices currently connected to the MDP, with their interfaces."""
    return _call("list_connected_devices")


@mcp.tool()
def scan_hardware(include_unnamed_ble: bool = False) -> dict:
    """Scan all adapters. Output is trimmed: USB ports and named BLE devices only
    unless include_unnamed_ble is true (the raw scan returns ~100 anonymous BLE entries)."""
    raw = _call("scan")
    devices = raw.get("devices", [])
    keep = []
    for d in devices:
        if d["adapter"] != "ble":
            keep.append(d)
        elif include_unnamed_ble or not str(d["info"]).rstrip().endswith("None"):
            keep.append(d)
    return {"total_found": raw.get("count"), "shown": len(keep), "devices": keep}


@mcp.tool()
def connect_device(adapter: str, address: str) -> dict:
    """Connect a device. adapter: usb_serial | ble | wifi | mqtt.
    address examples: /dev/ttyACM0, AA:BB:CC:DD:EE:FF, 192.168.1.20:3333.
    The device must already be in a signed rulebook allow-list."""
    return _call("connect_device", {"adapter": adapter, "address": address})


@mcp.tool()
def get_device_contract(device_id: str) -> dict:
    """Full signed contract (capabilities, constraints, risk) of a connected device."""
    return _call("get_device_contract", {"device_id": device_id})


@mcp.tool()
def pull_telemetry(device_id: str, telemetry: str = "distance_cm") -> dict:
    """Read one live telemetry value. Note distance_cm reads 0 on a missed echo."""
    return _call("pull_telemetry", {"device_id": device_id, "telemetry": telemetry})


@mcp.tool()
def simulate_invocation(invocation: str) -> dict:
    """Dry-run a command through the MDP policy checks; nothing is sent.
    invocation format: <device_id>.<adapter>.<interface>[:args], e.g.
    cell_uno.usb_serial.buzzer_beep:500"""
    return _call("simulate_invocation", {"invocation": invocation})


@mcp.tool()
def get_rule_schema() -> dict:
    """The station's canonical rule grammar. Call before proposing any rule."""
    return _call("get_rule_schema")


@mcp.tool()
def list_rules() -> dict:
    """Rules currently registered on the MDP."""
    return _call("list_input_rules")


@mcp.tool()
def get_audit_trail(correlation_id: str, limit: int = 200) -> dict:
    """Explain what happened to an invocation or rule firing."""
    return _call("get_audit_trail", {"correlation_id": correlation_id, "limit": limit})


# --------------------------------------------------------------- rulebook


@mcp.tool()
def rulebook_generate(prefix: str = "cell") -> dict:
    """Generate the three device rulebook CSVs (uno/ble/wifi) from
    hardware/tools/gen_rulebook.py and validate them. Returns CSV text per device."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = gen_rulebook.write_rulebooks(Path(tmp), prefix)
        out = {}
        for p in paths:
            out[p.name] = {
                "errors": gen_rulebook.validate_csv(p),
                "csv": p.read_text(encoding="utf-8"),
            }
    return out


@mcp.tool()
def rulebook_validate(csv_text: str) -> dict:
    """Validate a rulebook CSV (header + device rows) with the repo's validator."""
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "candidate.csv"
        p.write_text(csv_text, encoding="utf-8")
        errors = gen_rulebook.validate_csv(p)
    return {"valid": not errors, "errors": errors}


@mcp.tool()
def rulebook_submit(
    team: str,
    csv_text: str,
    allow: list[str],
    note: str = "",
    confirm: bool = False,
) -> dict:
    """Send a rulebook to the MDP desk for signing (outward-facing, not undoable).

    allow: allow-list lines, e.g. ["usb_serial=/dev/ttyACM0", "ble=AA:BB:CC:DD:EE:FF"].
    Without confirm=true this only validates and previews. Set confirm=true only
    after the user has explicitly approved this exact rulebook."""
    check = rulebook_validate(csv_text)
    if not check["valid"]:
        return {"submitted": False, "reason": "validation failed", **check}
    if not confirm:
        return {
            "submitted": False,
            "reason": "confirm=true required; nothing was sent",
            "team": team,
            "allow": allow,
            "csv_bytes": len(csv_text),
        }
    body = json.dumps({"team": team, "csv": csv_text, "allow": "\n".join(allow), "note": note}).encode()
    req = urllib.request.Request(
        f"{STATION_WEB}/api/rulebook", body, {"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return {"submitted": True, "http": resp.status, "response": resp.read().decode()[:2000]}
    except urllib.error.HTTPError as exc:
        return {"submitted": False, "http": exc.code, "response": exc.read().decode()[:2000]}
    except urllib.error.URLError as exc:
        return {"submitted": False, "error": str(exc.reason)}


if __name__ == "__main__":
    mcp.run()
