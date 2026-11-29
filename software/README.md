# Safe Cell Software Guide

The software side connects an AI assistant to the organizer-provided **MDP** on the station Pi. We cannot change the MDP. It enforces the rulebook and the safety interlock, and the AI helps author the rulebook. The hardware that feeds it lives in [`../hardware`](../hardware/README.md), and its device contracts are in [`../contracts`](../contracts/README.md).

```
AI (Qwen via Ollama, or Claude) ──► backend ──MCP/HTTPS──► MDP station ──► cell_uno / cell_ble / cell_wifi
                                       │
Claude Code / any MCP client ──► mcp_server ──┘      rulebooks ──► desk signs ──► live
```

---

## 0. Quick start on another computer (with Qwen)

For a machine that will run the whole stack and host the Qwen model (for example the showcase machine).

**You need:** Docker (Docker Desktop, or Docker Engine, or Colima), **Tailscale joined to the team network** (the containers reach the MDP station through the computer's own network), Python 3.8+ (only for the setup script), a **fresh MDP token from the desk**, and Ollama with a Qwen model. `make` is optional: every command has a plain `docker compose` form.

```bash
git clone <the repository> && cd safe_cell/software

python3 scripts/setup.py init       # makes a private key for every container, creates .env, asks for the MDP token (hidden)
ollama pull qwen3.5:35b             # the default model; a smaller one works: set OLLAMA_MODEL in .env (see below)
python3 scripts/setup.py doctor     # checks Docker, keys, token, ports, the station, Ollama and the services

make up-qwen                        # or: docker compose build guard && docker compose --profile qwen up -d
```

Then open **http://127.0.0.1:9300**: user `admin`, password = the contents of `secrets/viewer_token` (`cat secrets/viewer_token`, on Windows `type secrets\viewer_token`). The **Chat** tab talks to Qwen; **Live**, **Run** and **Audit** work without it.

| Situation | What to do |
| --- | --- |
| **Linux, Ollama installed on the host** | Ollama listens on `127.0.0.1` only by default, which a container cannot reach on Linux. Start it with `OLLAMA_HOST=0.0.0.0 ollama serve` (and firewall port 11434 from other machines), or use the Ollama container below. `doctor` reports this as "cannot reach Ollama". On Mac and Windows (Docker Desktop) the default works. |
| **Ollama in Docker instead** (best with an NVIDIA GPU on Linux; slow on a Mac because Docker cannot use its GPU) | `make up-qwen-ollama` then `make pull-model`. For a GPU add `-f docker-compose.gpu.yml` to the compose command. |
| **Qwen on a different machine** | Set `OLLAMA_URL=http://<that machine>:11434` in `.env`, then `make up-qwen`. Nothing else changes. |
| **A smaller model** | Set `OLLAMA_MODEL=<tag>` in `.env` (for example a smaller Qwen) and `ollama pull <tag>`. 24 GB of RAM is tight for the 35B default. |
| **A port is already used** | Set `GUARD_HOST_PORT`, `COLLECTOR_HOST_PORT`, `CONSOLE_HOST_PORT` or `QWEN_HOST_PORT` in `.env`. |
| **Token expired** (about every 12 hours) | Get a new one from the desk, then `python3 scripts/setup.py init --replace-token` and `docker compose restart guard`. |
| **Update the code** | `git pull`, then `make up-qwen` (it rebuilds the one shared image). |
| **Windows** | Run the same commands in PowerShell (`python scripts\setup.py init`). `.gitattributes` keeps the Linux shell scripts at LF line endings; use `docker compose` where there is no `make`. |
| **Stop / reset** | `make down` stops everything and keeps the data; `make rotate` makes new keys. |

Keys, the MDP token and `.env` are generated on the machine and are **never** in git. Everything on this page was tested from a clean copy of the repository (only the files git would contain) with fresh keys, on separate ports, including the chat path and the audit shipping.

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

---

## 8. Docker

Runs on any Docker engine (Colima or Docker Desktop). One image (`safe-cell:dev`, `python:3.12-slim` pinned by digest, non-root uid 10001) serves every service.

| Service | Role | Host port |
| --- | --- | --- |
| `guard` | Only holder of the MDP token. Allowlisted tools, per-client keys, rate limit, hash-chained audit, `rulebook_propose`, human approver endpoints | `127.0.0.1:9010` |
| `collector` | Master audit: our services' events plus the station's `/api/activity`, in one hash-chained log | `127.0.0.1:9200` |
| `audit-viewer` (the web console) | Tabs: **Live** telemetry from one cached poller with a CLEAR/OCCUPIED/UNKNOWN zone banner, **Run** an MCP-style read-only and dry-run tool runner, **Audit** with claims CSV export. Can send only a fixed list of safe-state and low-risk commands, after a dry run and a confirm; cannot approve anything. Browser login: user `admin`, password = `secrets/viewer_token` | `127.0.0.1:9300` |
| `backend-claude` (profile `claude`) | Claude AI service, talks only to the guard | `127.0.0.1:8000` |
| `backend-qwen` (profile `qwen`) | Qwen AI service (Ollama on the host), talks only to the guard | `127.0.0.1:8001` |

```bash
cd software
make secrets            # one random key per role into secrets/ (never overwrites; prints names only)
echo -n '<desk token>' > secrets/mdp_token      # the MDP token comes from the desk
make up                 # guard + collector (add audit-viewer with: docker compose up -d audit-viewer)
make up-claude          # + Claude backend (put your key in secrets/anthropic_key first)
make up-qwen            # + Qwen backend (Ollama running on the host)
make ps / make logs / make down / make test
```

- **Keys.** Every container sees only its own Docker secrets (`/run/secrets/*`, loaded into env at start by `docker-entrypoint.sh`). `make rotate` replaces all generated keys. The MDP token expires in about 12 hours: replace `secrets/mdp_token` and `docker compose restart guard`. The guard warns at `/status` when under 1 hour is left.
- **Hardening.** Non-root, read-only root filesystem, all Linux capabilities dropped, `no-new-privileges`, memory and process limits. `ai_net` and `audit_net` are internal networks with no internet; only `egress` reaches the station.
- **Reading the audit.** `curl -H "Authorization: Bearer $(cat secrets/viewer_token)" http://127.0.0.1:9200/events?limit=50`, and `/verify` checks the chain.
- **Approving a held rulebook.** `curl -H "Authorization: Bearer $(cat secrets/approver_token)" http://127.0.0.1:9010/rulebook/pending`, then `POST /rulebook/approve` with `{"id": "<id>"}`. `RULEBOOK_SUBMIT_MODE=auto` lets approved proposals submit without a human.
- **Failure behaviour.** Stopping the collector leaves the guard serving; a crashed container restarts itself (`docker kill` counts as a manual stop and does not restart).
- Port 9000 on this Mac is already used by another project, hence 9010.

### What else is in the stack now

| Piece | What it does |
| --- | --- |
| **Master audit** | The guard mirrors every audit record, and the console reports its dry runs, sends and chat (sizes only, never the text), to the collector. Each sender has its own key. Events are spooled to a local file first, so nothing is lost while the collector is down (verified: stop the collector, produce events, start it again, all arrive). The console's routine reads are not shipped, so they do not bury the events that matter. |
| **Chat panel** | The console's Chat tab talks to our backend container (`CHAT_URL`, default `backend-qwen`). Qwen itself lives wherever that backend's `OLLAMA_URL` points: this host, the showcase machine, anywhere the backend can reach. The AI can only suggest a command (`PROPOSE: <invocation>`); each suggestion is checked against the guard's fixed list, and a person still has to dry-run and confirm. |
| **Hardware toolchain** | `docker compose --profile hardware run --rm hardware make build-all` compiles every firmware using the hardware team's own `hardware/Dockerfile`, with no privileges, no capabilities, no devices and no secrets (it only sees `hardware/` and `contracts/`). Flashing from a Linux host: add `-f docker-compose.hardware-flash.yml` (passes through only the serial port you name). On macOS use `avrdude` (`hardware/README.md`, section 5). |

Useful commands: `make up-all` (guard, collector, console), `make up-qwen` / `make up-claude` (AI backend), `make hw-build`, `make check` (compile, validate compose, run all tests), `make down`. Non-secret settings: copy `.env.example` to `software/.env`.

**Pointing the chat at Qwen on another machine (showcase):** run Ollama there, set `OLLAMA_URL=http://<that machine>:11434` and `OLLAMA_MODEL=<tag>` in `software/.env`, then `make up-qwen`. Nothing in the console changes.

**Notes on `hardware/docker-compose.yml` (the hardware team's file, left as is):** it is fine for flashing on a Linux laptop, but it mounts the whole repo (including `software/secrets/`) into a privileged root container with `/dev` and host networking. The `hardware` profile above is the safer way to build; use theirs only when you need to flash, and ideally mount only `hardware/` and `contracts/`. Their Dockerfile also downloads `arduino-cli` from the `master` install script and does not pin the base image, so rebuilds are not reproducible; consider pinning both.
