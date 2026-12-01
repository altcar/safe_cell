"""Safe Cell console: master-audit viewer, live telemetry and an MCP-style tool runner.

The browser authenticates with HTTP Basic: user name "admin", password = the viewer
token. Reads and dry runs go through /api/call (fixed tool list). Real commands go through
/api/send, which (1) needs a CSRF header and an explicit confirm, (2) needs a dry run of the
exact same command within SEND_WINDOW_S that answered SEND, and (3) is forwarded to the
guard's /actuate, which only accepts its own fixed list of safe-state / low-risk commands
and never an approval value. This service holds no way to approve anything.

Env / files:
  VIEWER_TOKEN_FILE   file holding the viewer token (Docker secret)
  COLLECTOR_URL       default http://collector:9200
  GUARD_URL           guard MCP endpoint, default http://guard:9000/mcp
  GUARD_TOKEN_FILE    this console's guard client key (Docker secret)
  GUARD_HTTP_URL      guard base URL for /actuate, default http://guard:9000
  STATION_WEB         station web console, used for the approvals link
  CHAT_URL            our AI backend's /api/chat (default http://backend-qwen:8000/api/chat); Qwen itself
                      lives wherever that backend's OLLAMA_URL points
  CHAT_KEY_FILE       the key for that backend (Docker secret)
  PROFILE_PATH        where the active scenario profile is saved (default /data/profile.json)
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
import time

import uvicorn
from starlette.responses import JSONResponse, Response

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))  # software/ (mdp_client)
sys.path.insert(0, str(HERE.parent / "guard"))  # the shipper is shared with the guard
from chat import clean_reply, proposals_from_text  # noqa: E402
from rulebook_builder import ASK_PROMPT as RB_PROMPT, RulebookStore, make as make_rulebook  # noqa: E402
from signals import SignalRunner, Signaler, make_guard_sender  # noqa: E402
from scenario import ASK_PROMPT, PRESETS, ProfileStore, extract_from_text, sanitize, scenario_view  # noqa: E402
from telemetry import Telemetry  # noqa: E402
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/live.js": ("live.js", "text/javascript; charset=utf-8"),
    "/run.js": ("run.js", "text/javascript; charset=utf-8"),
    "/act.js": ("act.js", "text/javascript; charset=utf-8"),
    "/chat.js": ("chat.js", "text/javascript; charset=utf-8"),
    "/scenario.js": ("scenario.js", "text/javascript; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/signal.js": ("signal.js", "text/javascript; charset=utf-8"),
    "/rulebook.js": ("rulebook.js", "text/javascript; charset=utf-8"),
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
SEND_WINDOW_S = 60.0
CHAT_MAX_CHARS = 2000
CHAT_PER_MIN = 6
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


def make_guard_http(base: str, token: str, timeout: float = 25.0):
    """Return call(method, path, body|None) -> (status, parsed JSON) against the guard's HTTP routes."""
    def call(method: str, path: str, body: dict | None = None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            except json.JSONDecodeError:
                return exc.code, {"error": f"guard returned HTTP {exc.code}"}
    return call


def make_chat_call(url: str, key: str, timeout: float = 150.0):
    """call(message) -> (status, parsed JSON) against the AI backend's /api/chat."""
    def call(message: str):
        req = urllib.request.Request(url, data=json.dumps({"message": message}).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-API-Key": key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            except json.JSONDecodeError:
                return exc.code, {"error": f"chat backend returned HTTP {exc.code}"}
    return call


def make_chat_probe(url: str, timeout: float = 3.0):
    """probe() -> True if the AI backend answers at all (its OpenAPI page is public)."""
    base = url.rsplit("/api/", 1)[0]
    def probe() -> bool:
        try:
            urllib.request.urlopen(base + "/openapi.json", timeout=timeout)
            return True
        except urllib.error.HTTPError:
            return True          # it answered
        except (urllib.error.URLError, TimeoutError, OSError):
            return False
    return probe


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


def build_app(token: str, fetch, telemetry=None, guard_call=None, poll_seconds: float = 1.0,
              guard_http=None, clock=time.time, station_web: str = "", chat_call=None, chat_probe=None, emit=None, profile_store=None, signaler=None, rb_store=None):
    chat_hits: list[float] = []              # timestamps of recent chat requests (rate limit)
    store = profile_store if profile_store is not None else ProfileStore(None)
    rbs = rb_store if rb_store is not None else RulebookStore(None)

    def note(tool: str, status: str, detail: str = "", args: dict | None = None) -> None:
        """Report to the master audit; never allowed to break a request."""
        if emit is not None:
            try:
                emit(tool, status, detail, args)
            except Exception:
                pass
    sims: dict[str, tuple[float, str]] = {}   # invocation -> (when, MDP decision) from the last dry run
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

        if method not in ("GET", "HEAD") and not (method == "POST" and path in ("/api/call", "/api/send", "/api/chat", "/api/profile", "/api/rulebook")):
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

        if path in ("/api/call", "/api/send", "/api/chat") and method != "POST":
            return await Response("method not allowed", 405, headers={**SECURITY_HEADERS, "Allow": "POST"})(scope, receive, send)

        if path == "/api/live":
            if telemetry is None:
                return await JSONResponse({"error": "telemetry not enabled"}, 503, headers=SECURITY_HEADERS)(scope, receive, send)
            snap = telemetry.snapshot()
            snap["scenario"] = scenario_view(store, snap["readings"])
            snap["signal"] = signaler.status() if signaler is not None else None
            return await JSONResponse(snap, headers=SECURITY_HEADERS)(scope, receive, send)

        if path == "/api/rulebook":
            return await _handle_rulebook(scope, receive, send, headers, method, rbs, station_web, note)

        if path == "/api/profile":
            return await _handle_profile(scope, receive, send, headers, method, store, note)

        if path == "/api/tools":
            tools = [{"name": n, "help": t["help"], "args": [{"name": a, "kind": k} for a, k in t["args"]]}
                     for n, t in RUNNER_TOOLS.items()]
            return await JSONResponse({"tools": tools}, headers=SECURITY_HEADERS)(scope, receive, send)

        if path == "/api/call":
            def remember(tool, args, result):
                if tool == "simulate_invocation" and isinstance(result, dict):
                    sims[args["invocation"]] = (clock(), str(result.get("would", "")).lower())
                    note("simulate", str(result.get("would", "unknown")), args["invocation"], {"invocation": args["invocation"]})
            return await _handle_call(scope, receive, send, headers, guard_call, remember)

        if path == "/api/send":
            return await _handle_send(scope, receive, send, headers, guard_http, sims, clock, note,
                                      signaler.press_gate if signaler is not None else None)

        if path == "/api/chat/status":
            up = await _in_thread(chat_probe) if chat_probe else False
            return await JSONResponse({"enabled": chat_call is not None, "reachable": bool(up)},
                                      headers=SECURITY_HEADERS)(scope, receive, send)

        if path == "/api/chat":
            return await _handle_chat(scope, receive, send, headers, chat_call, guard_http, chat_hits, clock, note, store, rbs)

        if path == "/api/actions":
            if guard_http is None:
                return await JSONResponse({"error": "actions not enabled"}, 503, headers=SECURITY_HEADERS)(scope, receive, send)
            try:
                code, data = await _in_thread(guard_http, "GET", "/actuate/allowed", None)
            except (urllib.error.URLError, TimeoutError, OSError):
                return await JSONResponse({"error": "guard unreachable"}, 502, headers=SECURITY_HEADERS)(scope, receive, send)
            return await JSONResponse({**data, "send_window_s": SEND_WINDOW_S}, code, headers=SECURITY_HEADERS)(scope, receive, send)

        if path == "/api/approvals":
            try:
                data = await _in_thread(fetch, "/events?limit=500")
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
                return await JSONResponse({"error": "collector unreachable"}, 502, headers=SECURITY_HEADERS)(scope, receive, send)
            rows = [e for e in data.get("events", [])
                    if e.get("tool", "").startswith("mdp:approval") or "approval" in (e.get("detail") or "").lower()]
            return await JSONResponse({"station": station_web, "events": rows[-25:]}, headers=SECURITY_HEADERS)(scope, receive, send)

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
                        if not SOURCE_RE.fullmatch(source):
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


async def _handle_rulebook(scope, receive, send, headers, method, rbs, station_web, note):
    """GET: recent builds and the prompt to give an AI. POST: build from pasted AI output, or fetch a stored build.
    Nothing here sends a rulebook anywhere: a person submits the CSV on the station's Rulebook page."""
    h = SECURITY_HEADERS
    if method == "GET":
        page = station_web.rstrip("/") + "/rulebook" if station_web.startswith("https://") else ""
        return await JSONResponse({"recent": rbs.recent(), "ask_prompt": RB_PROMPT, "station_page": page}, headers=h)(scope, receive, send)
    if headers.get("x-requested-with") != "console" or "application/json" not in headers.get("content-type", ""):
        return await JSONResponse({"error": "forbidden"}, 403, headers=h)(scope, receive, send)
    chunks, more, size = [], True, 0
    while more:
        msg = await receive()
        chunk = msg.get("body", b"")
        size += len(chunk)
        if size > 40000:
            return await JSONResponse({"error": "body too large"}, 413, headers=h)(scope, receive, send)
        chunks.append(chunk)
        more = msg.get("more_body", False)
    try:
        body = json.loads(b"".join(chunks) or b"null")
    except json.JSONDecodeError:
        return await JSONResponse({"error": "invalid JSON"}, 400, headers=h)(scope, receive, send)
    action = body.get("action") if isinstance(body, dict) else None
    if action == "get" and set(body) == {"action", "id"} and isinstance(body["id"], str):
        item = rbs.get(body["id"])
        if item is None:
            return await JSONResponse({"error": "no such rulebook"}, 404, headers=h)(scope, receive, send)
        return await JSONResponse({**item, "problem": None}, headers=h)(scope, receive, send)
    if action == "build" and set(body) <= {"action", "text", "allow"} and isinstance(body.get("text"), str):
        allow = body.get("allow")
        if allow is not None and not (isinstance(allow, list) and len(allow) <= 20 and all(isinstance(a, str) and len(a) <= 200 for a in allow)):
            return await JSONResponse({"error": "allow must be a list of short text lines"}, 422, headers=h)(scope, receive, send)
        res = await asyncio.to_thread(make_rulebook, body["text"], allow)
        res["id"] = rbs.add(res, "pasted") if res["csv"] else None
        note("rulebook", "built" if res["ok"] else "invalid", f"{res['device_id'] or '?'} pasted", {"device": res["device_id"]})
        return await JSONResponse(res, headers=h)(scope, receive, send)
    return await JSONResponse({"error": 'send {"action":"build","text":"..."} or {"action":"get","id":"..."}'}, 422, headers=h)(scope, receive, send)


async def _handle_profile(scope, receive, send, headers, method, store, note):
    """GET: the active profile, presets and history. POST: a PERSON applies a profile, picks a preset or resets.
    The profile is sanitised here whatever the client sent, so it can only ever tighten the dashboard's highlighting."""
    h = SECURITY_HEADERS
    if method == "GET":
        return await JSONResponse({"active": store.active(), "is_default": store.is_default(), "history": store.history(), "ask_prompt": ASK_PROMPT,
                                   "presets": [{"id": k, "name": v["name"], "summary": v["summary"]} for k, v in PRESETS.items()]},
                                  headers=h)(scope, receive, send)
    if headers.get("x-requested-with") != "console" or "application/json" not in headers.get("content-type", ""):
        return await JSONResponse({"error": "forbidden"}, 403, headers=h)(scope, receive, send)
    chunks, more, size = [], True, 0
    while more:
        msg = await receive()
        chunk = msg.get("body", b"")
        size += len(chunk)
        if size > 16384:
            return await JSONResponse({"error": "body too large"}, 413, headers=h)(scope, receive, send)
        chunks.append(chunk)
        more = msg.get("more_body", False)
    try:
        body = json.loads(b"".join(chunks) or b"null")
    except json.JSONDecodeError:
        return await JSONResponse({"error": "invalid JSON"}, 400, headers=h)(scope, receive, send)
    action = body.get("action") if isinstance(body, dict) else None
    if action == "reset" and set(body) == {"action"}:
        store.reset()
        note("profile", "reset", "back to the default settings", {})
        return await JSONResponse({"active": store.active(), "notes": []}, headers=h)(scope, receive, send)
    if action == "parse" and set(body) == {"action", "text"} and isinstance(body["text"], str):
        raw, problem = extract_from_text(body["text"][:20000])      # read only: nothing is applied here
        if raw is None:
            return await JSONResponse({"profile": None, "problem": problem or "no safety-profile block found in the pasted text"}, headers=h)(scope, receive, send)
        clean, notes = sanitize(raw)
        store.remember(clean, "claude-paste")
        note("profile", "pasted", clean["name"], {"clamped": len(notes)})
        return await JSONResponse({"profile": {"profile": clean, "notes": notes}, "problem": None}, headers=h)(scope, receive, send)
    if action == "load" and set(body) == {"action", "id"} and isinstance(body["id"], str):
        saved = store.from_library(body["id"])
        if saved is None:
            return await JSONResponse({"error": "no such saved scenario"}, 404, headers=h)(scope, receive, send)
        clean, notes = store.apply(saved, "saved")
        note("profile", "applied", clean["name"], {"source": "saved scenario"})
        return await JSONResponse({"active": clean, "notes": notes}, headers=h)(scope, receive, send)
    if action == "preset" and set(body) == {"action", "id"} and body.get("id") in PRESETS:
        clean, notes = store.apply(PRESETS[body["id"]], "preset:" + body["id"])
        note("profile", "applied", clean["name"], {"source": "preset"})
        return await JSONResponse({"active": clean, "notes": notes}, headers=h)(scope, receive, send)
    if action == "apply" and set(body) == {"action", "profile"} and isinstance(body["profile"], dict):
        clean, notes = store.apply(body["profile"], "chat-or-manual")
        note("profile", "applied", clean["name"], {"source": "applied by a person", "clamped": len(notes)})
        return await JSONResponse({"active": clean, "notes": notes}, headers=h)(scope, receive, send)
    return await JSONResponse({"error": 'send {"action":"apply","profile":{...}}, {"action":"parse","text":"..."}, {"action":"load","id":"..."}, {"action":"preset","id":"..."} or {"action":"reset"}'},
                              422, headers=h)(scope, receive, send)


async def _handle_chat(scope, receive, send, headers, chat_call, guard_http, hits, clock, note=lambda *a, **k: None, store=None, rbs=None):
    """Forward a message to the AI backend. The reply is shown as TEXT; only PROPOSE lines that are on the
    guard's allowed list become proposals, and a human still has to dry-run and confirm each one."""
    h = SECURITY_HEADERS
    if headers.get("x-requested-with") != "console" or "application/json" not in headers.get("content-type", ""):
        return await JSONResponse({"error": "forbidden"}, 403, headers=h)(scope, receive, send)
    if chat_call is None:
        return await JSONResponse({"error": "chat is not enabled on this console"}, 503, headers=h)(scope, receive, send)
    chunks, more, size = [], True, 0
    while more:
        msg = await receive()
        chunk = msg.get("body", b"")
        size += len(chunk)
        if size > 8192:
            return await JSONResponse({"error": "body too large"}, 413, headers=h)(scope, receive, send)
        chunks.append(chunk)
        more = msg.get("more_body", False)
    try:
        body = json.loads(b"".join(chunks) or b"null")
    except json.JSONDecodeError:
        return await JSONResponse({"error": "invalid JSON"}, 400, headers=h)(scope, receive, send)
    text = body.get("message") if isinstance(body, dict) and set(body) == {"message"} else None
    if not isinstance(text, str) or not text.strip() or len(text) > CHAT_MAX_CHARS:
        return await JSONResponse({"error": f"send {{\"message\": text}} of 1 to {CHAT_MAX_CHARS} characters"}, 422, headers=h)(scope, receive, send)
    now = clock()
    hits[:] = [t for t in hits if now - t < 60]
    if len(hits) >= CHAT_PER_MIN:
        return await JSONResponse({"error": "too many messages, wait a moment"}, 429, headers=h)(scope, receive, send)
    hits.append(now)
    try:
        code, data = await asyncio.to_thread(chat_call, text)
    except (urllib.error.URLError, TimeoutError, OSError):
        return await JSONResponse({"error": "the chat backend is not reachable (is backend-qwen or backend-claude running?)"},
                                  502, headers=h)(scope, receive, send)
    if code != 200 or not isinstance(data, dict):
        why = data.get("error") or data.get("detail") if isinstance(data, dict) else None
        return await JSONResponse({"error": f"chat backend answered HTTP {code}" + (f": {str(why)[:160]}" if why else "")},
                                  502, headers=h)(scope, receive, send)
    reply = clean_reply(data.get("reply"))
    catalog = []   # allowed commands, to check the model's suggestions against
    if guard_http is not None:
        try:
            c, allowed = await asyncio.to_thread(guard_http, "GET", "/actuate/allowed", None)
            catalog = allowed.get("allowed", []) if c == 200 and isinstance(allowed, dict) else []
        except (urllib.error.URLError, TimeoutError, OSError):
            catalog = []
    tools = [{"name": str(t.get("name"))[:40], "success": bool(t.get("success"))}
             for t in (data.get("tool_calls") or [])[:10] if isinstance(t, dict)]
    proposals = proposals_from_text(reply, catalog)
    proposed, problem = None, None
    raw_profile, problem = extract_from_text(reply)
    if raw_profile is not None:
        clean, changes = sanitize(raw_profile)            # clamped here, and again when (if) a person applies it
        if store is not None:
            store.remember(clean, "ai-chat")                  # kept, so it can be reused later with no AI at all
        proposed = {"profile": clean, "notes": changes}
    built = None
    if rbs is not None and re.search(r"```\s*rulebook", reply, re.IGNORECASE):
        res = make_rulebook(reply)                         # built and checked here; a person still submits it on the station
        if res["csv"] or res["problem"]:
            rid = rbs.add(res, "ai-chat") if res["csv"] else None
            built = {"id": rid, "device_id": res["device_id"], "ok": res["ok"], "problem": res["problem"],
                     "bad": sum(c["level"] == "bad" for c in res["checks"]), "warn": sum(c["level"] == "warn" for c in res["checks"])}
            note("rulebook", "built" if res["ok"] else "invalid", f"{res['device_id'] or '?'} from chat", {"device": res["device_id"]})
    note("chat", "ok", f"{len(text)} chars asked, {len(reply)} chars back, {len(proposals)} suggestion(s)"
         + (", 1 profile proposed" if proposed else ""), {"proposals": [p["invocation"] for p in proposals]})
    return await JSONResponse({"reply": reply, "proposals": proposals, "profile": proposed, "profile_problem": problem, "rulebook": built,
                               "model": str(data.get("model", ""))[:60], "status": str(data.get("status", ""))[:20],
                               "tools": tools}, headers=h)(scope, receive, send)


async def _handle_send(scope, receive, send, headers, guard_http, sims, clock, note=lambda *a, **k: None, press_gate=None):
    h = SECURITY_HEADERS
    if headers.get("x-requested-with") != "console" or "application/json" not in headers.get("content-type", ""):
        return await JSONResponse({"error": "forbidden"}, 403, headers=h)(scope, receive, send)
    if guard_http is None:
        return await JSONResponse({"error": "sending is not enabled"}, 503, headers=h)(scope, receive, send)
    chunks, more, size = [], True, 0
    while more:
        msg = await receive()
        chunk = msg.get("body", b"")
        size += len(chunk)
        if size > 2048:
            return await JSONResponse({"error": "body too large"}, 413, headers=h)(scope, receive, send)
        chunks.append(chunk)
        more = msg.get("more_body", False)
    try:
        body = json.loads(b"".join(chunks) or b"null")
    except json.JSONDecodeError:
        return await JSONResponse({"error": "invalid JSON"}, 400, headers=h)(scope, receive, send)
    if not isinstance(body, dict) or set(body) - {"invocation", "confirm"}:
        return await JSONResponse({"error": "body must be {invocation, confirm}"}, 422, headers=h)(scope, receive, send)
    inv = body.get("invocation")
    if not isinstance(inv, str) or not INVOCATION_RE.fullmatch(inv):
        return await JSONResponse({"error": "invalid invocation"}, 422, headers=h)(scope, receive, send)
    if body.get("confirm") is not True:
        return await JSONResponse({"error": "explicit confirmation required"}, 422, headers=h)(scope, receive, send)
    if inv.startswith("press_cell.usb_serial.press_set"):
        # the press is only ever requested while the cell is in the safe state (the MDP still needs a station passkey)
        okp, whyp = press_gate(inv) if press_gate is not None else (False, "status signals are not running")
        if not okp:
            note("send", "blocked", f"{inv}: {whyp}", {"invocation": inv})
            return await JSONResponse({"error": whyp, "code": "not_safe"}, 409, headers=h)(scope, receive, send)
    seen = sims.get(inv)
    if seen is None or clock() - seen[0] > SEND_WINDOW_S:
        note("send", "blocked", f"{inv}: no recent dry run", {"invocation": inv})
        return await JSONResponse({"error": f"dry-run this exact command first (within {int(SEND_WINDOW_S)} s)",
                                   "code": "dry_run_required"}, 409, headers=h)(scope, receive, send)
    # the press request legitimately dry-runs as HOLD (it waits for a person's passkey on the station); nothing else may
    if seen[1] != "send" and not (seen[1] == "hold" and inv.startswith("press_cell.usb_serial.press_set")):
        note("send", "blocked", f"{inv}: dry run said {seen[1] or 'nothing'}", {"invocation": inv})
        return await JSONResponse({"error": f"the dry run said {seen[1].upper() or 'nothing'}, not SEND",
                                   "code": "dry_run_not_send"}, 409, headers=h)(scope, receive, send)
    sims.pop(inv, None)   # one dry run covers one send
    try:
        code, data = await asyncio.to_thread(guard_http, "POST", "/actuate", {"invocation": inv})
    except (urllib.error.URLError, TimeoutError, OSError):
        return await JSONResponse({"error": "guard unreachable"}, 502, headers=h)(scope, receive, send)
    if isinstance(data, dict):
        note("send", str(data.get("outcome") or data.get("status") or ("refused" if code != 200 else "unknown")),
             str(data.get("reason") or data.get("error") or ""), {"invocation": inv, "correlation_id": data.get("correlation_id")})
    return await JSONResponse(data, code, headers=h)(scope, receive, send)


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
        if not isinstance(v, str) or not ARG_CHECK[kind].fullmatch(v):
            return f"invalid {name}"
        clean[name] = v
    return tool, clean


async def _handle_call(scope, receive, send, headers, guard_call, on_result=None):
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
    if on_result:
        on_result(tool, args, result)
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
        guard_http = make_guard_http(os.getenv("GUARD_HTTP_URL", "http://guard:9000"), tfile.read_text().strip())
    else:
        guard_http = None
    chat_call = chat_probe = None
    if os.getenv("CHAT_KEY_FILE") and os.getenv("CHAT_URL"):
        chat_key = Path(os.environ["CHAT_KEY_FILE"]).read_text().strip()
        chat_call, chat_probe = make_chat_call(os.environ["CHAT_URL"], chat_key), make_chat_probe(os.environ["CHAT_URL"])
    emit = None
    if os.getenv("COLLECTOR_TOKEN_FILE") and Path(os.environ["COLLECTOR_TOKEN_FILE"]).exists():
        from shipper import Shipper, make_event
        shipper = Shipper(os.getenv("COLLECTOR_URL", "http://collector:9200"),
                          Path(os.environ["COLLECTOR_TOKEN_FILE"]).read_text().strip(),
                          os.getenv("SPOOL_PATH", "/spool/spool.jsonl"))
        emit = lambda tool, status, detail, args: shipper.submit(make_event("console", tool, "admin", status, detail, args))  # noqa: E731
    store = ProfileStore(os.getenv("PROFILE_PATH", "/data/profile.json"))
    rb_store = RulebookStore(os.getenv("RULEBOOK_PATH", "/data/rulebooks.json"))
    signaler = None
    if telemetry is not None and os.getenv("SIGNAL_TOKEN_FILE") and Path(os.environ["SIGNAL_TOKEN_FILE"]).exists():
        from scenario import evaluate
        signaler = Signaler()
        sig_http = make_guard_http(os.getenv("GUARD_HTTP_URL", "http://guard:9000"), Path(os.environ["SIGNAL_TOKEN_FILE"]).read_text().strip(), timeout=20.0)
        note_ev = emit if emit else (lambda *a, **k: None)
        runner = SignalRunner(signaler, lambda: evaluate(store.active(), telemetry.snapshot()["readings"])["overall"],
                              make_guard_sender(sig_http), note_ev, os.getenv("SIGNALS_CONFIG"))
        runner.start()
    app = build_app(tok, fetch, telemetry, guard_call, guard_http=guard_http,
                    station_web=os.getenv("STATION_WEB", ""), chat_call=chat_call, chat_probe=chat_probe, emit=emit,
                    profile_store=store, signaler=signaler, rb_store=rb_store)
    uvicorn.run(app, host=os.getenv("VIEWER_HOST", "0.0.0.0"), port=int(os.getenv("VIEWER_PORT", "9300")), log_level="warning")
