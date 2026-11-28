"""NearHuman Factory Floor AI: Claude version.

Same MDP connection, tool allowlist and read-only API as service.py (the Qwen
version). Only the model loop and the /api/chat + /api/health routes differ.

Extra env vars (software/backend/.env or the shell):
  ANTHROPIC_API_KEY   required
  CLAUDE_MODEL        default claude-sonnet-5-5

Run:  python service_claude.py            (terminal chat)
      python service_claude.py --server   (HTTP API, same routes as service.py)
"""

import asyncio
import json
import os
import sys

import uvicorn
from anthropic import AsyncAnthropic
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

import service as base  # MCP session, allowlist, execute_tool, read-only routes
from service import (
    ChatRequest,
    discover_tools,
    execute_tool,
    log,
    log_error,
    log_json,
    mdp_session,
    verify_api_key,
)

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MAX_OUTPUT_TOKENS = 2048

claude = AsyncAnthropic(api_key=ANTHROPIC_API_KEY or None)


def _to_claude_tools(tools):
    """Convert the Ollama/OpenAI-style tool list from discover_tools()."""
    return [
        {
            "name": t["function"]["name"],
            "description": t["function"]["description"],
            "input_schema": t["function"]["parameters"] or {"type": "object", "properties": {}},
        }
        for t in tools
    ]


async def chat_with_claude(prompt, history=None):
    report = {
        "status": "error",
        "model": CLAUDE_MODEL,
        "mcp_connected": False,
        "mcp_used": False,
        "mcp_session_open": False,
        "mcp_server": None,
        "tool_calls": [],
        "reply": "",
        "error": None,
    }

    try:
        async with mdp_session() as (session, info):
            report["mcp_connected"] = True
            report["mcp_session_open"] = True
            report["mcp_server"] = {
                "name": info.server_info.name,
                "version": info.server_info.version,
            }

            tools = await discover_tools(session)
            available = {t["function"]["name"] for t in tools}
            claude_tools = _to_claude_tools(tools)

            messages = list(history[-base.MAX_HISTORY:]) if history else []
            messages.append({"role": "user", "content": prompt})

            total_calls = 0

            for round_id in range(base.MAX_AGENT_ROUNDS):
                log("CLAUDE", f"Processing round {round_id + 1}...", "blue")

                response = await claude.messages.create(
                    model=CLAUDE_MODEL,
                    max_tokens=MAX_OUTPUT_TOKENS,
                    system=base.SYSTEM_PROMPT.replace(
                        "You are running locally through Ollama.", ""
                    ),
                    tools=claude_tools,
                    messages=messages,
                )

                uses = [b for b in response.content if b.type == "tool_use"]

                if not uses:
                    report["reply"] = (
                        "".join(b.text for b in response.content if b.type == "text")
                        or "No text response."
                    )
                    report["status"] = "ok"
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": [b.model_dump(exclude_none=True) for b in response.content],
                    }
                )

                results = []
                for use in uses:
                    name, arguments = use.name, dict(use.input or {})
                    total_calls += 1

                    if total_calls > base.MAX_TOOL_CALLS:
                        record = {
                            "name": name, "arguments": arguments, "executed": False,
                            "response_received": False, "success": False,
                            "error": "Tool call limit reached",
                        }
                        log("MCP BLOCKED", "Tool call limit reached", "red")
                    elif name not in available:
                        record = {
                            "name": name, "arguments": arguments, "executed": False,
                            "response_received": False, "success": False,
                            "error": "Tool unavailable or not permitted",
                        }
                        log("MCP BLOCKED", name, "red")
                    else:
                        record = await execute_tool(session, name, arguments)

                    report["tool_calls"].append(record)
                    if record["response_received"]:
                        report["mcp_used"] = True

                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": use.id,
                            "content": json.dumps(record, ensure_ascii=False, default=str),
                            "is_error": not record["success"],
                        }
                    )

                messages.append({"role": "user", "content": results})

            else:
                report["status"] = "partial"
                report["reply"] = "Maximum agent rounds reached. Review the MCP tool results."

    except Exception as error:
        report["status"] = "error"
        report["error"] = type(error).__name__
        report["reply"] = "AI or MCP service request failed. Check the terminal error log."
        log_error(error)

    finally:
        report["mcp_session_open"] = False

    calls = report["tool_calls"]
    report["tool_count"] = sum(c["executed"] for c in calls)
    report["successful_tools"] = sum(c["success"] for c in calls)
    report["failed_tools"] = sum(c["executed"] and not c["success"] for c in calls)
    report["blocked_tools"] = sum(not c["executed"] for c in calls)
    report["mcp_status"] = "CONNECTED" if report["mcp_connected"] else "DISCONNECTED"

    if report["status"] == "ok" and (report["failed_tools"] or report["blocked_tools"]):
        report["status"] = "partial"

    log(
        "SUMMARY",
        f"MCP: {report['mcp_status']} | Used: {report['mcp_used']} | "
        f"Tools: {report['tool_count']} | Success: {report['successful_tools']} | "
        f"Failed: {report['failed_tools']} | Blocked: {report['blocked_tools']}",
        "green" if report["status"] == "ok" else "yellow",
    )
    return report


# ==========================================
# HTTP API: reuse service.py's read-only routes, replace chat + health
# ==========================================

app = FastAPI(
    title="NearHuman Factory Floor AI (Claude)",
    description="Claude + NearHuman MDP integration",
    version=base.VERSION,
)

_REPLACED = {"/api/health", "/api/chat"}
for _route in base.app.routes:
    if getattr(_route, "path", "").startswith("/api/") and _route.path not in _REPLACED:
        app.router.routes.append(_route)


@app.get("/api/health", dependencies=[Depends(verify_api_key)])
async def health():
    status = {
        "backend": "online",
        "version": base.VERSION,
        "model": CLAUDE_MODEL,
        "claude_key": "configured" if ANTHROPIC_API_KEY else "missing",
        "mcp": "offline",
    }
    try:
        async with mdp_session() as (_, info):
            status["mcp"] = "online"
            status["mcp_server"] = info.server_info.name
            status["mcp_version"] = info.server_info.version
    except Exception as error:
        log_error(error)
    status["status"] = "ok" if status["mcp"] == "online" and ANTHROPIC_API_KEY else "degraded"
    return status


@app.post("/api/chat", dependencies=[Depends(verify_api_key)])
async def chat(request: ChatRequest):
    result = await chat_with_claude(request.message)
    return JSONResponse(
        status_code=200 if result["status"] in {"ok", "partial"} else 502,
        content=result,
    )


# ==========================================
# Terminal chat
# ==========================================

async def terminal_chat():
    print("=" * 55)
    print(f"NearHuman Factory Floor AI (Claude) V{base.VERSION}")
    print("=" * 55)
    log("AI", f"Model: {CLAUDE_MODEL}")
    if not ANTHROPIC_API_KEY:
        log("CLAUDE", "ANTHROPIC_API_KEY is not set", "red")
        return

    history = []
    print("\nType a question. /clear resets history, exit quits.")
    while True:
        try:
            prompt = (await asyncio.to_thread(input, "\nYou: ")).strip()
        except EOFError:
            break
        if not prompt:
            continue
        if prompt.lower() in {"exit", "quit"}:
            break
        if prompt.lower() in {"/clear", "clear"}:
            history.clear()
            log("CHAT", "History cleared", "green")
            continue

        if prompt == "/drafts":
            print(json.dumps(base.rulebook_tools.list_drafts(), indent=2))
            continue

        if prompt.startswith("/submit"):
            parts = prompt.split()
            if len(parts) != 2:
                print("Usage: /submit <draft_id>")
                continue
            answer = await asyncio.to_thread(
                input, f"Send draft {parts[1]} to the MDP desk? Type 'yes' to confirm: "
            )
            if answer.strip().lower() == "yes":
                result = await asyncio.to_thread(base.rulebook_tools.submit_draft, parts[1])
                print(json.dumps(result, indent=2))
            else:
                print("Cancelled.")
            continue

        report = await chat_with_claude(prompt, history)
        print("\nClaude:\n" + report["reply"])
        print("\n" + "-" * 55)
        print(f"MCP: {report['mcp_status']} | used: {'YES' if report['mcp_used'] else 'NO'} | "
              f"calls: {report['tool_count']} ok: {report['successful_tools']} "
              f"failed: {report['failed_tools']} blocked: {report['blocked_tools']}")
        print("-" * 55)

        if report["status"] in {"ok", "partial"}:
            history.extend(
                [
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": report["reply"]},
                ]
            )
            history = history[-base.MAX_HISTORY:]

    log("SYSTEM", "NearHuman AI (Claude) stopped", "green")


if __name__ == "__main__":
    try:
        if "--server" in sys.argv:
            if not base.AI_API_KEY:
                raise RuntimeError("AI_API_KEY must be configured")
            if not ANTHROPIC_API_KEY:
                raise RuntimeError("ANTHROPIC_API_KEY must be configured")
            log("API", f"http://{base.AI_HOST}:{base.AI_PORT}", "green")
            uvicorn.run(app, host=base.AI_HOST, port=base.AI_PORT)
        else:
            asyncio.run(terminal_chat())
    except KeyboardInterrupt:
        print("\nNearHuman AI (Claude) stopped.")
    except Exception as error:
        log_error(error)
