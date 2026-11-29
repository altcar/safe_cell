"""Guard: authenticated, allowlisted, rate-limited, audited MCP front for the MDP.

Backends talk to the guard (MDP_URL=http://guard:9000/mcp) with their own
per-client token. Only the guard holds the real MDP token.

Env / files:
  GUARD_CLIENTS_FILE   JSON {"client-name": "token", ...}   (Docker secret)
  MDP_URL              upstream MCP endpoint (real station or mock-mdp)
  MDP_TOKEN_FILE       upstream bearer token file (re-read when it changes)
  AUDIT_PATH           default /audit/audit.jsonl
  GUARD_RATE_PER_MIN   per-client call budget (default 60)
  GUARD_HOST / GUARD_PORT   default 0.0.0.0 / 9000
  GUARD_ALLOWED_HOSTS  extra comma-separated Host header values

Rulebook guard (the AI proposes, the guard evaluates, only a pass is submitted):
  RULEBOOK_BASELINE_DIR   committed baseline contracts (default <repo>/contracts)
  RULEBOOK_TEAM           team name sent to the desk (fixed here, never set by the AI)
  RULEBOOK_SUBMIT_MODE    "auto" submits approved proposals, "review" (default) holds them
  RULEBOOK_PER_HOUR       max real submissions per hour (default 3)
  STATION_WEB             station web console (default https://mdp-station-1.tail1f333f.ts.net)
  GUARD_APPROVERS_FILE    JSON {"name": "token"} for the human approver endpoints
"""

from __future__ import annotations

import asyncio
import contextvars
import hmac
import json
import os
import re
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))  # software/ (mdp_client)

from audit import AuditLog, verify  # noqa: E402
from rulebook_guard import RulebookGuard  # noqa: E402
from mdp_client import MDPClient, MDPError  # noqa: E402
from mdp_client.client import token_claims  # noqa: E402

CLIENTS_FILE = Path(os.getenv("GUARD_CLIENTS_FILE", "/run/secrets/guard_clients"))
TOKEN_FILE = Path(os.getenv("MDP_TOKEN_FILE", "/run/secrets/mdp_token"))
AUDIT_PATH = os.getenv("AUDIT_PATH", "/audit/audit.jsonl")
RATE_PER_MIN = int(os.getenv("GUARD_RATE_PER_MIN", "60"))
PORT = int(os.getenv("GUARD_PORT", "9000"))
APPROVERS_FILE = Path(os.getenv("GUARD_APPROVERS_FILE", "/run/secrets/guard_approvers"))

ID_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
INVOCATION_RE = re.compile(r"^[A-Za-z0-9_]{1,40}\.[a-z_]{1,16}\.[A-Za-z0-9_]{1,40}(:[A-Za-z0-9_,.\-]{0,40})?$")
ADDR_RE = re.compile(r"^[A-Za-z0-9_:./\-]{1,128}$")
ADAPTERS = {"usb_serial", "ble", "wifi", "mqtt"}

CLIENT: contextvars.ContextVar[str] = contextvars.ContextVar("guard_client", default="?")
audit = AuditLog(AUDIT_PATH)
_hits: dict[str, deque] = defaultdict(deque)
_upstream: dict = {"client": None, "mtime": None}


# ---------------------------------------------------------------- helpers


def _load_clients() -> dict[str, str]:
    try:
        data = json.loads(CLIENTS_FILE.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read guard clients file {CLIENTS_FILE}: {exc}") from None
    if not data or any(len(str(v)) < 24 for v in data.values()):
        raise RuntimeError("every guard client token must be at least 24 characters")
    return {str(k): str(v) for k, v in data.items()}


def _identify(auth_header: str | None) -> str | None:
    """Constant-time match of a Bearer token to a client name."""
    if not auth_header or not auth_header.startswith("Bearer "):
        return None
    presented = auth_header[7:].strip().encode()
    found = None
    for name, token in CLIENTS.items():  # no early exit: constant work per client
        if hmac.compare_digest(presented, token.encode()):
            found = name
    return found


def _rate_ok(client: str) -> bool:
    now, q = time.monotonic(), _hits[client]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE_PER_MIN:
        return False
    q.append(now)
    return True


def _mdp() -> MDPClient:
    """Upstream client; rebuilt when the token file changes (rotation = replace file)."""
    mtime = TOKEN_FILE.stat().st_mtime if TOKEN_FILE.exists() else None
    if _upstream["client"] is None or _upstream["mtime"] != mtime:
        _upstream["client"] = MDPClient(token_file=TOKEN_FILE)
        _upstream["mtime"] = mtime
    return _upstream["client"]


async def _forward(tool: str, args: dict):
    client = CLIENT.get()
    if not _rate_ok(client):
        audit.write(client, tool, args, "rate_limited")
        raise RuntimeError("rate limit exceeded")
    try:
        result = await asyncio.to_thread(_mdp().call, tool, args)
    except MDPError as exc:
        audit.write(client, tool, args, "upstream_error", str(exc))
        raise RuntimeError(f"MDP error: {exc}") from None
    status = result.get("status", "ok") if isinstance(result, dict) else "ok"
    audit.write(client, tool, args, str(status))
    return result


def _reject(what: str, value: object) -> None:
    """Record a validation failure in the audit log, then refuse."""
    audit.write(CLIENT.get(), "validation", {"field": what, "value": str(value)[:80]}, "rejected")
    raise ValueError(f"invalid {what}")


def _need_id(value: str, what: str) -> None:
    if not ID_RE.match(value):
        _reject(what, value)


# ------------------------------------------------------- allowlisted tools

mcp = MCPServer("safe-cell-guard", version="0.1")


@mcp.tool()
async def list_adapters() -> list:
    """List registered hardware adapters."""
    return await _forward("list_adapters", {})


@mcp.tool()
async def list_connected_devices() -> dict:
    """List all currently connected devices."""
    return await _forward("list_connected_devices", {})


@mcp.tool()
async def get_rule_schema() -> dict:
    """Return the canonical rule schema and invocation format."""
    return await _forward("get_rule_schema", {})


@mcp.tool()
async def list_input_rules() -> dict:
    """List registered input-based rules."""
    return await _forward("list_input_rules", {})


@mcp.tool()
async def get_device_contract(device_id: str) -> dict:
    """Get the full device contract for a connected device."""
    _need_id(device_id, "device_id")
    return await _forward("get_device_contract", {"device_id": device_id})


@mcp.tool()
async def list_device_interfaces(device_id: str) -> dict:
    """List declared interfaces (capabilities) of a device."""
    _need_id(device_id, "device_id")
    return await _forward("list_device_interfaces", {"device_id": device_id})


@mcp.tool()
async def list_device_capabilities(device_id: str) -> dict:
    """List full capability metadata for a device."""
    _need_id(device_id, "device_id")
    return await _forward("list_device_capabilities", {"device_id": device_id})


@mcp.tool()
async def pull_telemetry(device_id: str, telemetry: str) -> dict:
    """Pull the current value of a telemetry capability from a device."""
    _need_id(device_id, "device_id")
    _need_id(telemetry, "telemetry")
    return await _forward("pull_telemetry", {"device_id": device_id, "telemetry": telemetry})


@mcp.tool()
async def get_audit_trail(correlation_id: str, limit: int = 200) -> dict:
    """Explain what happened to an invocation or rule firing."""
    if not re.match(r"^[A-Za-z0-9_\-]{1,64}$", correlation_id):
        _reject("correlation_id", correlation_id)
    return await _forward("get_audit_trail", {"correlation_id": correlation_id, "limit": max(1, min(limit, 500))})


@mcp.tool()
async def simulate_invocation(invocation: str) -> dict:
    """Dry run: ask the MDP what it would do with <device_id>.<adapter>.<interface>[:args].
    Nothing is sent, queued or locked."""
    if not INVOCATION_RE.match(invocation):
        _reject("invocation", invocation)
    return await _forward("simulate_invocation", {"invocation": invocation})


@mcp.tool()
async def scan() -> dict:
    """Scan all adapters for available hardware devices."""
    return await _forward("scan", {})


@mcp.tool()
async def connect_device(adapter: str, address: str) -> dict:
    """Connect to a hardware device via adapter."""
    if adapter not in ADAPTERS:
        _reject("adapter", adapter)
    if not ADDR_RE.match(address):
        _reject("address", address)
    return await _forward("connect_device", {"adapter": adapter, "address": address})


def _make_rulebook_guard() -> RulebookGuard | None:
    base = os.getenv("RULEBOOK_BASELINE_DIR", str(HERE.parents[1] / "contracts"))
    try:
        return RulebookGuard(
            base,
            team=os.getenv("RULEBOOK_TEAM", "Team 102"),
            station_web=os.getenv("STATION_WEB", "https://mdp-station-1.tail1f333f.ts.net"),
            mode=os.getenv("RULEBOOK_SUBMIT_MODE", "review"),
            per_hour=int(os.getenv("RULEBOOK_PER_HOUR", "3")),
        )
    except (RuntimeError, ValueError) as exc:
        print(f"rulebook guard disabled: {exc}", file=sys.stderr)
        return None


RB = _make_rulebook_guard()


@mcp.tool()
async def rulebook_propose(csv_text: str, allow: list[str], note: str = "") -> dict:
    """Propose a rulebook. The guard evaluates it against the committed safety baseline.
    verdict 'approved' may be submitted to the MDP desk automatically; 'needs_review' is held
    for a human; 'rejected' lists what to fix. You cannot weaken limits, drop approvals or safe
    states, or raise risk. allow: lines like usb_serial=/dev/ttyACM0 or ble=AA:BB:CC:DD:EE:FF."""
    client = CLIENT.get()
    if RB is None:
        raise RuntimeError("rulebook guard is not configured")
    if not _rate_ok(client):
        audit.write(client, "rulebook_propose", {}, "rate_limited")
        raise RuntimeError("rate limit exceeded")
    if len(csv_text) > 65536 or len(allow) > 16 or len(note) > 500:
        audit.write(client, "rulebook_propose", {}, "rejected", "input too large")
        raise ValueError("input too large")
    result = await asyncio.to_thread(RB.propose, csv_text, allow, note)
    status = "submitted" if result.get("submitted") else "held" if result.get("held") else \
        "duplicate" if result.get("duplicate") else "rate_limited" if result.get("rate_limited") else result["verdict"]
    audit.write(client, "rulebook_propose",
                {"sha": result["sha"], "devices": result.get("devices", []), "verdict": result["verdict"]},
                status, "; ".join(result.get("reasons", []))[:400])
    return result


ALLOWLIST = {
    "list_adapters", "list_connected_devices", "get_rule_schema", "list_input_rules",
    "get_device_contract", "list_device_interfaces", "list_device_capabilities",
    "pull_telemetry", "get_audit_trail", "scan", "connect_device", "simulate_invocation",
}


# ------------------------------------------------------------------- app


def _status() -> dict:
    claims = {}
    try:
        claims = token_claims(TOKEN_FILE.read_text().strip())
    except OSError:
        pass
    left = (claims["exp"] - time.time()) / 3600 if "exp" in claims else None
    return {
        "mdp_token_hours_left": None if left is None else round(left, 1),
        "token_warning": left is not None and left < 1,
        "audit": verify(AUDIT_PATH),
        "clients": sorted(CLIENTS),
        "rate_per_min": RATE_PER_MIN,
    }


async def _approver_routes(scope, receive, send, path, headers):
    """Human-only: list, approve or drop held rulebooks. Separate tokens from the AI clients."""
    who = None
    presented = (headers.get("authorization") or "")
    if presented.startswith("Bearer "):
        for name, tok in APPROVERS.items():  # constant work per approver
            if hmac.compare_digest(presented[7:].strip().encode(), tok.encode()):
                who = name
    if who is None or RB is None:
        audit.write("?", "rulebook_admin", {"path": path}, "unauthorized")
        return await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
    method = scope["method"]
    if path == "/rulebook/pending" and method == "GET":
        body = [{k: v for k, v in item.items() if k != "csv"} | {"csv_bytes": len(item["csv"])}
                for item in RB.pending.values()]
        return await JSONResponse({"pending": body})(scope, receive, send)
    if path in ("/rulebook/approve", "/rulebook/reject") and method == "POST":
        chunks, more = [], True
        while more:
            msg = await receive()
            chunks.append(msg.get("body", b""))
            more = msg.get("more_body", False)
        try:
            pid = str(json.loads(b"".join(chunks) or b"{}").get("id", ""))
        except json.JSONDecodeError:
            pid = ""
        if not re.match(r"^[0-9a-f]{8}$", pid):
            return await JSONResponse({"error": "invalid id"}, status_code=422)(scope, receive, send)
        approving = path.endswith("approve")
        result = await asyncio.to_thread(RB.approve if approving else RB.reject, pid)
        audit.write(who, "rulebook_approve" if approving else "rulebook_reject", {"id": pid},
                    "submitted" if result.get("submitted") else "done" if result.get("removed") else "failed",
                    str(result.get("error", ""))[:200])
        return await JSONResponse(result)(scope, receive, send)
    return await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)


def build_app():
    hosts = {f"localhost:{PORT}", f"127.0.0.1:{PORT}", f"guard:{PORT}"}
    hosts |= {h.strip() for h in os.getenv("GUARD_ALLOWED_HOSTS", "").split(",") if h.strip()}
    inner = mcp.streamable_http_app(
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=sorted(hosts),
            allowed_origins=[],
        ),
    )

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return await inner(scope, receive, send)
        path = scope["path"]
        if path == "/healthz":  # unauthenticated, reveals nothing
            return await JSONResponse({"ok": True})(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        if path.startswith("/rulebook/"):
            return await _approver_routes(scope, receive, send, path, headers)
        name = _identify(headers.get("authorization"))
        if name is None:
            audit.write("?", "auth", {"path": path}, "unauthorized")
            return await JSONResponse(
                {"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )(scope, receive, send)
        if path == "/status":
            return await JSONResponse(_status())(scope, receive, send)
        token = CLIENT.set(name)
        try:
            return await inner(scope, receive, send)
        finally:
            CLIENT.reset(token)

    return app


CLIENTS = _load_clients() if CLIENTS_FILE.exists() else {}
APPROVERS = json.loads(APPROVERS_FILE.read_text()) if APPROVERS_FILE.exists() else {}
if any(len(str(t)) < 24 or t in CLIENTS.values() for t in APPROVERS.values()):
    raise SystemExit("approver tokens must be 24+ characters and different from every client token")

if __name__ == "__main__":
    if not CLIENTS:
        raise SystemExit(f"no guard clients: create {CLIENTS_FILE}")
    uvicorn.run(build_app(), host=os.getenv("GUARD_HOST", "0.0.0.0"), port=PORT, log_level="warning")
