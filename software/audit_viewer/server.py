"""Safe Cell console: master-audit viewer, live telemetry and an MCP-style tool runner.

The browser authenticates with HTTP Basic: user name "admin", password = the viewer
token. This service can only READ and DRY-RUN. It has no way to send a command to a
device: the guard client key it holds is used for the allowlisted calls below, and the
one POST route is restricted to read tools plus simulate_invocation.

Env / files:
  VIEWER_TOKEN_FILE   file holding the viewer token (Docker secret)
  COLLECTOR_URL       default http://collector:9200
  GUARD_URL           guard MCP endpoint, default http://guard:9000/mcp
  GUARD_TOKEN_FILE    this console's guard client key (Docker secret)
  POLL_SECONDS        telemetry poll interval, default 8
  VIEWER_HOST / VIEWER_PORT   default 0.0.0.0 / 9300
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import sys

import uvicorn
from starlette.responses import JSONResponse, Response

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))  # software/ (mdp_client)
from telemetry import Telemetry  # noqa: E402
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/live.js": ("live.js", "text/javascript; charset=utf-8"),
    "/run.js": ("run.js", "text/javascript; charset=utf-8"),
}
USERNAME = "admin"
SOURCE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
ID_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
CORR_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
INVOCATION_RE = re.compile(r"^[A-Za-z0-9_]{1,40}\.[a-z_]{1,16}\.[A-Za-z0-9_]{1,40}(:[A-Za-z0-9_,.\-]{0,40})?$")

# The ONLY tools the page may run. Read-only or dry-run; no actuation, no connect, no scan,
# no manual telemetry pull (that would collide with the poller; use the live cache).
RUNNER_TOOLS = {
    "list_connected_devices": {"help": "Devices the MDP currently has", "args": []},
    "get_device_contract": {"help": "Signed contract of a device", "args": [("device_id", "id")]},
    "list_device_capabilities": {"help": "Capabilities of a device", "args": [("device_id", "id")]},
    "simulate_invocation": {"help": "Dry run: what would the MDP do? Nothing is sent",
                            "args": [("invocation", "invocation")]},
    "get_audit_trail": {"help": "What happened to one correlation id", "args": [("correlation_id", "corr")]},
    "list_input_rules": {"help": "Rules registered on the MDP", "args": []},
    "get_rule_schema": {"help": "The station's rule grammar", "args": []},
    "list_adapters": {"help": "Adapters the MDP has", "args": []},
}
ARG_CHECK = {"id": ID_RE, "invocation": INVOCATION_RE, "corr": CORR_RE}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def make_fetch(collector_url: str, token: str, timeout: float = 8.0):
    """Return fetch(path) -> parsed JSON from the collector, authenticated with the viewer token."""
    def fetch(path: str):
        req = urllib.request.Request(collector_url.rstrip("/") + path,
                                     headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    return fetch


def _password_ok(header: str | None, token: str) -> bool:
    if not header or not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:], validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return False
    user, _, password = decoded.partition(":")
    # evaluate both comparisons so timing does not reveal which part was wrong
    user_ok = hmac.compare_digest(user.encode(), USERNAME.encode())
    pass_ok = hmac.compare_digest(password.encode(), token.encode())
    return user_ok and pass_ok


def build_app(token: str, fetch, telemetry=None, guard_call=None, poll_seconds: float = 1.0):
    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            task = None
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    if telemetry is not None:
                        task = asyncio.create_task(_poll_loop(telemetry, poll_seconds))
                    await send({"type": "lifespan.startup.complete"})
                else:
                    if task:
                        task.cancel()
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return

        path, method = scope["path"], scope["method"]
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}

        if path == "/healthz":
            return await JSONResponse({"ok": True}, headers=SECURITY_HEADERS)(scope, receive, send)

        if method not in ("GET", "HEAD") and not (method == "POST" and path == "/api/call"):
            return await Response("method not allowed", 405, headers=SECURITY_HEADERS)(scope, receive, send)

        if not _password_ok(headers.get("authorization"), token):
            return await Response(
                "authentication required", 401,
                headers={**SECURITY_HEADERS, "WWW-Authenticate": 'Basic realm="Safe Cell audit"'},
            )(scope, receive, send)

        if path in FILES:
            name, ctype = FILES[path]
            return await Response((STATIC / name).read_bytes(), media_type=ctype,
                                  headers=SECURITY_HEADERS)(scope, receive, send)

        if path == "/api/live":
            if telemetry is None:
                return await JSONResponse({"error": "telemetry not enabled"}, 503, headers=SECURITY_HEADERS)(scope, receive, send)
            return await JSONResponse(telemetry.snapshot(), headers=SECURITY_HEADERS)(scope, receive, send)

        if path == "/api/tools":
            tools = [{"name": n, "help": t["help"], "args": [{"name": a, "kind": k} for a, k in t["args"]]}
                     for n, t in RUNNER_TOOLS.items()]
            return await JSONResponse({"tools": tools}, headers=SECURITY_HEADERS)(scope, receive, send)

        if path == "/api/call":
            return await _handle_call(scope, receive, send, headers, guard_call)

        if path in ("/api/events", "/api/status"):
            query = urllib.parse.parse_qs(scope["query_string"].decode(), keep_blank_values=False)
            try:
                if path == "/api/events":
                    try:
                        limit = max(1, min(int(query.get("limit", ["200"])[0]), 500))
                    except ValueError:
                        limit = 200
                    qs = f"?limit={limit}"
                    source = query.get("source", [""])[0]
                    if source:
                        if not SOURCE_RE.match(source):
                            return await JSONResponse({"error": "bad source"}, 422, headers=SECURITY_HEADERS)(scope, receive, send)
                        qs += "&source=" + urllib.parse.quote(source)
                    data = await _in_thread(fetch, "/events" + qs)
                else:
                    data = {**(await _in_thread(fetch, "/status")), "verify": await _in_thread(fetch, "/verify")}
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
                return await JSONResponse({"error": "collector unreachable"}, 502, headers=SECURITY_HEADERS)(scope, receive, send)
            return await JSONResponse(data, headers=SECURITY_HEADERS)(scope, receive, send)

        return await Response("not found", 404, headers=SECURITY_HEADERS)(scope, receive, send)

    return app


async def _in_thread(fn, *a):
    return await asyncio.to_thread(fn, *a)


async def _poll_loop(telemetry: Telemetry, every: float) -> None:
    while True:
        try:
            await asyncio.to_thread(telemetry.poll_once)
        except Exception as exc:  # never let the poller die
            telemetry.last_error = str(exc)[:160]
        await asyncio.sleep(every)


def validate_call(body: object) -> tuple[str, dict] | str:
    """Return (tool, arguments) or an error string."""
    if not isinstance(body, dict):
        return "body must be a JSON object"
    tool, args = body.get("tool"), body.get("arguments", {})
    spec = RUNNER_TOOLS.get(tool) if isinstance(tool, str) else None
    if spec is None:
        return "tool not allowed"
    if not isinstance(args, dict) or set(args) - {a for a, _ in spec["args"]}:
        return "unexpected arguments"
    clean = {}
    for name, kind in spec["args"]:
        v = args.get(name)
        if not isinstance(v, str) or not ARG_CHECK[kind].match(v):
            return f"invalid {name}"
        clean[name] = v
    return tool, clean


async def _handle_call(scope, receive, send, headers, guard_call):
    h = SECURITY_HEADERS
    # CSRF defence: a custom header plus a JSON body cannot be sent cross-site without a CORS preflight,
    # and we never answer preflights.
    if headers.get("x-requested-with") != "console" or "application/json" not in headers.get("content-type", ""):
        return await JSONResponse({"error": "forbidden"}, 403, headers=h)(scope, receive, send)
    if guard_call is None:
        return await JSONResponse({"error": "tool runner not enabled"}, 503, headers=h)(scope, receive, send)
    chunks, more, size = [], True, 0
    while more:
        msg = await receive()
        chunk = msg.get("body", b"")
        size += len(chunk)
        if size > 4096:
            return await JSONResponse({"error": "body too large"}, 413, headers=h)(scope, receive, send)
        chunks.append(chunk)
        more = msg.get("more_body", False)
    try:
        body = json.loads(b"".join(chunks) or b"null")
    except json.JSONDecodeError:
        return await JSONResponse({"error": "invalid JSON"}, 400, headers=h)(scope, receive, send)
    checked = validate_call(body)
    if isinstance(checked, str):
        return await JSONResponse({"error": checked}, 422, headers=h)(scope, receive, send)
    tool, args = checked
    try:
        result = await asyncio.to_thread(guard_call, tool, args)
    except Exception as exc:  # MDPError, network, etc.: report, do not crash
        return await JSONResponse({"ok": False, "tool": tool, "error": str(exc)[:300]}, headers=h)(scope, receive, send)
    return await JSONResponse({"ok": True, "tool": tool, "result": result}, headers=h)(scope, receive, send)


if __name__ == "__main__":
    tok = Path(os.environ["VIEWER_TOKEN_FILE"]).read_text().strip()
    if len(tok) < 24:
        raise SystemExit("viewer token must be at least 24 characters")
    fetch = make_fetch(os.getenv("COLLECTOR_URL", "http://collector:9200"), tok)
    telemetry = guard_call = None
    if os.getenv("GUARD_TOKEN_FILE"):
        from mdp_client import MDPClient
        url, tfile = os.getenv("GUARD_URL", "http://guard:9000/mcp"), Path(os.environ["GUARD_TOKEN_FILE"])
        poll_client, run_client = MDPClient(url=url, token_file=tfile), MDPClient(url=url, token_file=tfile)
        telemetry = Telemetry(poll_client.call, interval=float(os.getenv("POLL_SECONDS", "8")))
        guard_call = run_client.call
    app = build_app(tok, fetch, telemetry, guard_call)
    uvicorn.run(app, host=os.getenv("VIEWER_HOST", "0.0.0.0"), port=int(os.getenv("VIEWER_PORT", "9300")), log_level="warning")
