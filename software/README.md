# Safe Cell Software Guide

The software side connects an AI assistant to the organizer-provided **MDP** on the station Pi. We cannot change the MDP. It enforces the rulebook and the safety interlock, and the AI helps author the rulebook. The hardware that feeds it lives in [`../hardware`](../hardware/README.md), and its device contracts are in [`../contracts`](../contracts/README.md).

```
AI (Qwen via Ollama, or Claude) ──► backend ──MCP/HTTPS──► MDP station ──► cell_uno / cell_ble / cell_wifi
                                       │
Claude Code / any MCP client ──► mcp_server ──┘      rulebooks ──► desk signs ──► live
```

---

## 1. Layout

| Path | What it is |
| --- | --- |
| `mdp_client/` | Stdlib-only MCP client for the station, plus a CLI status check. Used by `mcp_server`. |
| `backend/service.py` | **Qwen version.** FastAPI service and terminal chat, using local Ollama. |
| `backend/service_claude.py` | **Claude version.** Reuses `service.py` for the MDP connection, allowlist and read-only routes. Only the model loop and `/api/chat` and `/api/health` differ. |
| `backend/rulebook_tools.py` | Local rulebook tools: generate, validate, draft, and human-only submit. |
| `backend/requirements.txt` | Python dependencies (Python 3.11+, `mcp` 2.x). |
| `mcp_server/server.py` | Our own MCP server (stdio) so you can prompt Claude Code to scan, connect and build rulebooks. |
| `secrets/` | Gitignored. Holds `mdp_token`. |

---

## 2. The MDP station

| Item | Value |
| --- | --- |
| Web console | `https://mdp-station-1.tail1f333f.ts.net` (devices, rulebook, contracts, grants, authority) |
| MCP endpoint | `https://mdp-station-1.tail1f333f.ts.net:8443/mcp` (streamable HTTP, `Authorization: Bearer <JWT>`) |
| Network | You must be on the team tailnet. |
| Token scopes | `read read:telemetry connect actuate`. **No `write:rules`**, so the AI cannot register rules yet. |
| Token lifetime | About 12 hours. Nothing refreshes it. Get a new one when it expires. |

Invocation format: `<device_id>.<adapter>.<interface>[:args]`, e.g. `cell_uno.usb_serial.buzzer_beep:500`.

---

## 3. Setup

### Token and env

```bash
mkdir -p software/secrets
# put the bearer token in this file (one line, no quotes):
$EDITOR software/secrets/mdp_token
```

Create `software/backend/.env` (gitignored; never commit it):

| Key | Purpose |
| --- | --- |
| `MDP_URL` | MCP endpoint (default above) |
| `MDP_TOKEN` | Same bearer token |
| `OLLAMA_URL`, `OLLAMA_MODEL` | Qwen version (default `http://localhost:11434`, `qwen3.5:35b`) |
| `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | Claude version (default model `claude-sonnet-5-5`). Keys come from console.anthropic.com. |
| `AI_HOST`, `AI_PORT` | API bind address (default `127.0.0.1:8000`) |
| `AI_API_KEY` | Required for `--server`. Sent as the `X-API-Key` header. |

### Python

```bash
cd software/backend
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

> `service.py` needs Python 3.11 or newer. The macOS system Python (3.9) will not work.

---

## 4. Common commands

### Check the connection (stdlib only, run from `software/`)

```bash
cd software
python3 -m mdp_client status                      # token expiry, adapters, devices, distance_cm
python3 -m mdp_client tools                       # list the station's tools
python3 -m mdp_client call list_connected_devices
python3 -m mdp_client call pull_telemetry '{"device_id":"cell_uno","telemetry":"distance_cm"}'
```

> Do not use `python -I`. It ignores the current directory and the module is not found.

### Run the AI backends (from `software/backend`, venv active)

| Command | Description |
| --- | --- |
| `python service.py` | Qwen terminal chat |
| `python service.py --server` | Qwen HTTP API (needs `AI_API_KEY`) |
| `python service_claude.py` | Claude terminal chat (needs `ANTHROPIC_API_KEY`) |
| `python service_claude.py --server` | Claude HTTP API |

Terminal commands: `/status`, `/devices`, `/tools`, `/clear`, `/drafts`, `/submit <draft_id>`, `exit`. API docs are served at `http://localhost:8000/docs`.

### Use the MCP server from Claude Code

```bash
claude mcp add safe-cell -- \
  $(pwd)/software/backend/.venv/bin/python $(pwd)/software/mcp_server/server.py
```

It reads the token from `software/secrets/mdp_token`, so no secret goes into the Claude Code config.

---

## 5. What the AI can and cannot do

| | Allowed | Blocked |
| --- | --- | --- |
| MDP tools | `list_adapters`, `list_connected_devices`, `get_device_contract`, `list_device_interfaces`, `list_device_capabilities`, `list_input_rules`, `get_rule_schema`, `get_audit_trail`, `pull_telemetry`, `scan`, `connect_device` | `invoke_direct`, `invoke_rule_by_id`, `stop_running_rule`, `cancel_invocation`, `disconnect_device`, `health` |
| Rulebooks | `rulebook_generate`, `rulebook_validate`, `rulebook_draft` | Submitting to the desk |

The allowlist is enforced in code, not only in the prompt. The AI cannot start or stop machinery, and it cannot send a rulebook to the desk.

Draft checks beyond the generator's validator: `sequence`, `issuer` and `signature` must be empty (the desk signs them), actions with `high` or `critical` risk are rejected, and allow-list lines must look like `usb_serial=…`, `ble=…` or `wifi=…`. Drafts live in memory and are lost when the backend restarts.

### API routes (all need the `X-API-Key` header)

| Route | Description |
| --- | --- |
| `GET /api/health` | Backend, model and MCP status |
| `POST /api/chat` | `{"message": "..."}` to the AI |
| `GET /api/devices`, `/api/adapters`, `/api/rules`, `/api/rule-schema`, `/api/tools` | Read-only MDP views |
| `POST /api/scan`, `/api/telemetry`, `/api/audit` | `{"arguments": {...}}` |
| `GET /api/rulebook/drafts` | List drafts |
| `POST /api/rulebook/submit` | `{"draft_id": "...", "confirm": true}`. Human use only. |

---

## 6. Rulebook flow

1. The AI (or you) runs `rulebook_generate`, which builds the three CSVs from [`hardware/tools/gen_rulebook.py`](../hardware/tools/gen_rulebook.py).
2. `rulebook_draft` validates and stores a draft, and returns a draft id.
3. A **human** reviews it, then runs `/submit <id>` or `POST /api/rulebook/submit` with `confirm: true`. This sends it to the desk and creates a queue entry on the station.
4. The desk signs it (about a minute, if someone is watching). The status shows on the station's `/rulebook` page.
5. Plug in the board and use `connect_device` with the allow-listed address.

---

## 7. Known limits and open items

- **No rule registration.** The interlock `distance_cm > 50` is an MDP *rule* (telemetry trigger, `stop_when`, `on_stop`), not a CSV constraint. Our token lacks `write:rules` and the station has no register-rule tool. Ask the organizers how rules get registered.
- **Token expiry.** About 12 hours, with no refresh.
- **`distance_cm` reads 0** on a missed echo, and `cell_uno` telemetry has timed out at times. Check the HC-SR04 wiring (TRIG pin 11, ECHO pin 12) and the USB connection.
- **`health` tool is broken** on the station (server-side error). Do not rely on it.
- **Supervisor-passkey start route** is not designed yet. `invoke_direct` is blocked for the AI.
- **Not yet built:** Dockerfile and compose, audit logger, guard proxy, mock MDP, dashboard.
- The backend chat loops have not been run against a real model yet.
- This is a hackathon prototype, not a certified industrial safety controller.
