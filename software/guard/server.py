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

Real commands (NOT an MCP tool, so the AI backends cannot see or call it):
  POST /actuate           only for clients listed in GUARD_ACTUATE_CLIENTS (default "console"),
                          only commands on actuation.ALLOWED, never an approval value.
  GUARD_ACTUATION         "on" (default) or "off": the kill switch for POST /actuate
  COLLECTOR_URL / COLLECTOR_TOKEN_FILE / SPOOL_PATH   mirror every audit record to the master audit (spooled
                          locally if the collector is down; unset to disable)
  GUARD_ACTUATE_PER_MIN   max real commands per minute per client (default 6)
  GUARD_ACTUATE_BUDGETS   per-client overrides, e.g. signaler=40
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
import actuation  # noqa: E402
from shipper import Shipper, make_event, should_ship  # noqa: E402
from mdp_client import MDPClient, MDPError  # noqa: E402
from mdp_client.client import token_claims  # noqa: E402

CLIENTS_FILE = Path(os.getenv("GUARD_CLIENTS_FILE", "/run/secrets/guard_clients"))
TOKEN_FILE = Path(os.getenv("MDP_TOKEN_FILE", "/run/secrets/mdp_token"))
AUDIT_PATH = os.getenv("AUDIT_PATH", "/audit/audit.jsonl")
RATE_PER_MIN = int(os.getenv("GUARD_RATE_PER_MIN", "60"))
PORT = int(os.getenv("GUARD_PORT", "9000"))
APPROVERS_FILE = Path(os.getenv("GUARD_APPROVERS_FILE", "/run/secrets/guard_approvers"))
ACTUATION_ON = os.getenv("GUARD_ACTUATION", "on").lower() == "on"
ACTUATE_CLIENTS = {c.strip() for c in os.getenv("GUARD_ACTUATE_CLIENTS", "console").split(",") if c.strip()}
ACTUATE_PER_MIN = int(os.getenv("GUARD_ACTUATE_PER_MIN", "6"))
# per-client budgets, e.g. "signaler=40" (a buzzer every 2 s needs about 30 a minute)
ACTUATE_BUDGETS = {k.strip(): int(v) for k, _, v in (p.partition("=") for p in os.getenv("GUARD_ACTUATE_BUDGETS", "").split(",") if "=" in p)}
_act_hits: dict[str, deque] = defaultdict(deque)

ID_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
INVOCATION_RE = re.compile(r"^[A-Za-z0-9_]{1,40}\.[a-z_]{1,16}\.[A-Za-z0-9_]{1,40}(:[A-Za-z0-9_,.\-]{0,40})?$")
ADDR_RE = re.compile(r"^[A-Za-z0-9_:./\-]{1,128}$")
ADAPTERS = {"usb_serial", "ble", "wifi", "mqtt"}

CLIENT: contextvars.ContextVar[str] = contextvars.ContextVar("guard_client", default="?")


class _ShippedAudit:
    """The guard's own hash-chained log, plus a copy of every record sent to the collector."""

    def __init__(self, inner: AuditLog, shipper: Shipper | None):
        self._inner, self._shipper = inner, shipper

    def write(self, client, tool, args, status, detail=""):
        rec = self._inner.write(client, tool, args, status, detail)
        if self._shipper is not None and should_ship(client, tool):
            try:
                self._shipper.submit(make_event("guard", tool, client, status, detail, args))
            except Exception:       # shipping must never break a request
                pass
        return rec


def _make_shipper() -> Shipper | None:
    url, tfile = os.getenv("COLLECTOR_URL"), os.getenv("COLLECTOR_TOKEN_FILE")
    if not url or not tfile or not Path(tfile).exists():
        return None
    return Shipper(url, Path(tfile).read_text().strip(), os.getenv("SPOOL_PATH", "/audit/spool.jsonl"))


SHIPPER = _make_shipper()
audit = _ShippedAudit(AuditLog(AUDIT_PATH), SHIPPER)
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
    if not ID_RE.fullmatch(value):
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
    if not re.fullmatch(r"^[A-Za-z0-9_\-]{1,64}$", correlation_id):
        _reject("correlation_id", correlation_id)
    return await _forward("get_audit_trail", {"correlation_id": correlation_id, "limit": max(1, min(limit, 500))})


@mcp.tool()
async def simulate_invocation(invocation: str) -> dict:
    """Dry run: ask the MDP what it would do with <device_id>.<adapter>.<interface>[:args].
    Nothing is sent, queued or locked."""
    if not INVOCATION_RE.fullmatch(invocation):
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
    if not ADDR_RE.fullmatch(address):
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
        "master_audit": None if SHIPPER is None else {"waiting_to_ship": SHIPPER.pending(), **SHIPPER.stats},
        "clients": sorted(CLIENTS),
        "rate_per_min": RATE_PER_MIN,
    }


def _act_rate_ok(client: str) -> bool:
    now, q = time.monotonic(), _act_hits[client]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= ACTUATE_BUDGETS.get(client, ACTUATE_PER_MIN):
        return False
    q.append(now)
    return True


async def _read_body(receive, limit: int = 2048) -> bytes | None:
    chunks, more, size = [], True, 0
    while more:
        msg = await receive()
        chunk = msg.get("body", b"")
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
        more = msg.get("more_body", False)
    return b"".join(chunks)


async def _actuate_routes(scope, receive, send, path, client):
    """GET /actuate/allowed (any client) and POST /actuate (allowed clients only)."""
    method = scope["method"]
    if path == "/actuate/allowed" and method == "GET":
        return await JSONResponse({"enabled": ACTUATION_ON, "allowed_here": client in ACTUATE_CLIENTS,
                                   "allowed": actuation.catalog()})(scope, receive, send)
    if path != "/actuate" or method != "POST":
        return await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)
    if client not in ACTUATE_CLIENTS:
        audit.write(client, "actuate", {}, "forbidden")
        return await JSONResponse({"error": "this client may not send commands"}, status_code=403)(scope, receive, send)
    if not ACTUATION_ON:
        audit.write(client, "actuate", {}, "disabled")
        return await JSONResponse({"error": "actuation is switched off (GUARD_ACTUATION=off)"}, status_code=503)(scope, receive, send)
    raw = await _read_body(receive)
    try:
        body = json.loads(raw or b"null") if raw is not None else None
    except json.JSONDecodeError:
        body = None
    if not isinstance(body, dict) or set(body) - {"invocation"}:   # no approval or any other field is accepted
        audit.write(client, "actuate", {}, "rejected", "bad body")
        return await JSONResponse({"error": "body must be {\"invocation\": \"...\"} and nothing else"}, status_code=422)(scope, receive, send)
    inv = body.get("invocation")
    ok, why = actuation.validate(inv, client)
    if not ok:
        audit.write(client, "actuate", {"invocation": str(inv)[:80]}, "rejected", why)
        return await JSONResponse({"error": why}, status_code=422)(scope, receive, send)
    if not _act_rate_ok(client):
        audit.write(client, "actuate", {"invocation": inv}, "rate_limited")
        return await JSONResponse({"error": "too many commands, wait a minute"}, status_code=429)(scope, receive, send)
    async def _invoke(i):   # never passes an approval value
        return await asyncio.to_thread(_mdp().call, "invoke_direct", {"invocation": i})

    async def _trail(c):
        return await asyncio.to_thread(_mdp().call, "get_audit_trail", {"correlation_id": c})

    try:
        # "sent" only means queued: learn the real outcome from the MDP's audit trail, and retry ONCE on
        # the "Bluetooth link not ready" error (it happens before the board hears anything).
        (result, outcome, reason), attempts = await actuation.execute(inv, _invoke, _trail, lambda: _act_rate_ok(client))
    except MDPError as exc:
        audit.write(client, "actuate", {"invocation": inv}, "upstream_error", str(exc))
        return await JSONResponse({"error": f"MDP error: {exc}"}, status_code=502)(scope, receive, send)
    result = result if isinstance(result, dict) else {"result": result}
    cid = result.get("correlation_id")
    audit.write(client, "actuate", {"invocation": inv, "correlation_id": cid, "attempts": len(attempts)}, outcome,
                (reason or str(result.get("detail") or result.get("error") or ""))[:200])
    return await JSONResponse({"invocation": inv, **result, "outcome": outcome, "reason": reason,
                               "retried": len(attempts) > 1, "attempts": attempts})(scope, receive, send)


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
        if not re.fullmatch(r"^[0-9a-f]{8}$", pid):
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
        if path == "/actuate" or path.startswith("/actuate/"):
            return await _actuate_routes(scope, receive, send, path, name)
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
