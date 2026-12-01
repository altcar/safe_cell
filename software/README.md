# Safe Cell Software Guide

The software side connects an AI assistant to the organizer-provided **MDP** on the station Pi, safely. We cannot change the MDP. It enforces the signed contracts, the rules and the human approvals, and it keeps doing so with every one of our services switched off. The AI only helps: it writes rulebooks, suggests commands and describes scenarios, and a person decides. The hardware lives in [`../hardware`](../hardware/README.md) and its contracts in [`../contracts`](../contracts/README.md).

```
                          +--------------------------------------------------------------+
 Qwen (Ollama) -+        |                                                              |
                |-> backend -> guard --MCP/HTTPS--> MDP station (Pi) -> press_cell (UNO, USB)      |
 Claude (API) --+        |       ^  |                  ^  |                conveyor_line (ESP32, Wi-Fi)|
 Claude Desktop/Code ----+MCP----+  | events           |  +-- signs rulebooks, enforces rules        |
                          |          v                  |       approvals need a passkey on the station
                          |      collector <- polls the station's activity feed                       |
                          |          ^                                                                |
                          |      console (web) -- telemetry, dry run, signals, scenarios, rulebooks   |
                          +--------------------------------------------------------------+
                          rulebooks --> desk signs --> live
```
```

Full as-built description: [`../docs/ARCHITECTURE_AS_BUILT.md`](../docs/ARCHITECTURE_AS_BUILT.md). Console manual: [`../docs/AUDIT_VIEWER.md`](../docs/AUDIT_VIEWER.md). Security review: [`../docs/SECURITY_REVIEW.md`](../docs/SECURITY_REVIEW.md). Hand-in material: [`../submission/`](../submission/README.md).

**What works without the AI.** The MDP, the sensors, the dashboard, the status light and buzzer, the saved scenarios and the saved rulebooks all keep running if every AI container is stopped.

---

## 0. Quick start on another computer (with Qwen)

**You need:** Docker (Docker Desktop, Docker Engine or Colima), **Tailscale joined to the team network**, Python 3.8+ (only for the setup script), a **fresh MDP token from the desk**, and Ollama with a Qwen model (or no model at all: see section 0b). `make` is optional; every command has a plain `docker compose` form.

```bash
git clone <the repository> && cd safe_cell/software

python3 scripts/setup.py init       # a private key for every container, creates .env, asks for the MDP token (hidden)
ollama pull qwen3.5:35b             # the default model; a smaller one works: set OLLAMA_MODEL in .env
python3 scripts/setup.py doctor     # checks Docker, keys, token, ports, the station, Ollama and the services

make up-qwen                        # or: docker compose build guard && docker compose --profile qwen up -d
```

Open **http://127.0.0.1:9300**: user `admin`, password = the contents of `secrets/viewer_token`. The console has five tabs: **Live**, **Run**, **Rulebook**, **Chat** and **Audit** (section 3).

| Situation | What to do |
| --- | --- |
| **Linux, Ollama on the host** | Ollama listens on `127.0.0.1` only by default, which a container cannot reach on Linux. Start it with `OLLAMA_HOST=0.0.0.0 ollama serve` (and firewall port 11434), or use the Ollama container. `doctor` reports "cannot reach Ollama". Mac and Windows (Docker Desktop) work by default. |
| **Ollama in Docker** (best with an NVIDIA GPU) | `make up-qwen-ollama` then `make pull-model`. For a GPU add `-f docker-compose.gpu.yml`. |
| **Qwen on a different machine** | Set `OLLAMA_URL=http://<that machine>:11434` in `.env`, then `make up-qwen`. |
| **A smaller model** | `OLLAMA_MODEL=<tag>` in `.env` and `ollama pull <tag>`. 24 GB of RAM is tight for the 35B default. |
| **A port is already used** | `GUARD_HOST_PORT`, `COLLECTOR_HOST_PORT`, `CONSOLE_HOST_PORT` or `QWEN_HOST_PORT` in `.env`. |
| **Token expired** (about every 12 hours) | New token from the desk, then `python3 scripts/setup.py init --replace-token` and `docker compose restart guard`. |
| **Update the code** | `git pull`, then `make up-qwen` (rebuilds the one shared image). |
| **Windows** | Same commands in PowerShell (`python scripts\setup.py init`). `.gitattributes` keeps shell scripts at LF line endings. |
| **Stop / reset** | `make down` keeps the data; `make rotate` makes new keys. |

Keys, the MDP token and `.env` are generated on the machine and are **never** in git. Everything above was tested from a clean copy of the repository with fresh keys on separate ports.

---

## 0b. Claude without an API key, and Claude two ways

You do **not** need an Anthropic API key to use Claude with this project. Three routes, usable together:

| | **A. Paste route (Claude subscription)** | **B. Claude over MCP** | **C. Claude API** |
| --- | --- | --- | --- |
| What it is | You chat with Claude on claude.ai or Claude Desktop. In the console you press **Copy prompt**, give it to Claude with your scenario or device, and paste the reply back. | Claude Desktop or Claude Code connects to the **guard** at `http://127.0.0.1:9010/mcp` as an MCP client. | The `backend-claude` container calls Anthropic's API. Powers the console's Chat tab. |
| Needs | Nothing extra | The guard running | `secrets/anthropic_key` (`make up-claude`) |
| Where | Live tab (scenario profiles) and Rulebook tab | Any MCP client | Chat tab |
| Identity in the audit | `console` | `claude-mcp` | `backend-claude` |
| Can send a real command | No | No (`/actuate` answers 403 to this key) | No |

Everything Claude returns, by any route, is treated as untrusted text: profiles are clamped, rulebooks are checked and compared with the committed ones, and commands only ever appear as suggestions a person must dry-run and confirm. Keys and ready-made commands are in `secrets/CLAUDE_ACCESS.txt` (gitignored). Claude Code: `claude mcp add --scope user --transport http safe-cell-guard http://127.0.0.1:9010/mcp --header "Authorization: Bearer $(cat secrets/client_claude_mcp)"`. Claude Desktop uses `mcp-remote` with the key in an environment variable; restart the app after any change. The direct `MDP` route Claude Desktop also has bypasses the guard (no tool limit, no rate limit, no copy in our audit): use it only for things the guard deliberately blocks, such as the refusal demos.

---

## 1. Layout

| Path | What it is |
| --- | --- |
| `guard/` | The guard: per-client Bearer keys, tool allowlist, rate limits, hash-chained audit, real-command route (`/actuate`) with per-client rules, human-only rulebook approver routes. `actuation.py` is the fixed command list; `rulebook_guard.py` compares AI rulebooks with the committed baseline; `shipper.py` sends events to the collector with a spool. |
| `collector/` | The master audit: our services' events plus the station's activity feed in one hash-chained log. |
| `audit_viewer/` | The web console (ASGI). `server.py` routes; `telemetry.py` single cached poller and zone state; `chat.py` proposal parsing; `scenario.py` scenario profiles and their safety clamps; `signals.py` status light, buzzer and press-request logic; `rulebook_builder.py` AI output to rulebook CSV; `static/` the five tabs. |
| `config/signals.json` | **Your editable settings** for the status light, buzzer and press request (section 6). |
| `backend/` | AI services: `service.py` (Qwen), `service_claude.py` (Claude), `rulebook_tools.py`, `requirements.txt` / `.lock`. |
| `mdp_client/` | Stdlib MCP client for the station, plus a CLI status check. |
| `mcp_server/` | Our own stdio MCP server for Claude Code. |
| `rules/` | `rule_schema.json` (snapshot of `get_rule_schema`) and `zone_interlock.json` (the validated interlock rule, not yet registered). |
| `scripts/` | `setup.py` (init / doctor), `make_secrets.py`, `claims.py` (draft / verify the claims list), `check_rule.py` (rule validator). |
| `tests/` | 308 unit tests (stdlib `unittest`), see section 9. |
| `Dockerfile`, `docker-compose*.yml`, `docker-entrypoint.sh`, `Makefile`, `.env.example` | Containers and tooling (section 4). |
| `secrets/` | Gitignored. Every key and the MDP token. |

---

## 2. The MDP station

| Item | Value |
| --- | --- |
| Web console | `https://mdp-station-1.tail1f333f.ts.net` (devices, rulebook, contracts, approvals) |
| MCP endpoint | `https://mdp-station-1.tail1f333f.ts.net:8443/mcp` (streamable HTTP, `Authorization: Bearer <JWT>`) |
| Network | You must be on the team tailnet. |
| Token scopes | `read read:telemetry connect actuate`. **No `write:rules`**, so we cannot register rules yet. |
| Token lifetime | About 12 hours, no refresh. The guard's `/status` warns under 1 hour. |

Invocation format: `<device_id>.<adapter>.<interface>[:args]`, for example `press_cell.usb_serial.alarm_beep:200` or `conveyor_line.ble.andon_green`.

| Device | Adapter | Sensors we read | Notes |
| --- | --- | --- | --- |
| `press_cell` (Arduino UNO) | `usb_serial`, `/dev/ttyACM0`, 38400 baud | `distance_cm` (0 = no echo), `guard_closed` | `press_set` 0 to 120 needs a person's passkey; buzzer, run lamp and LCD |
| `conveyor_line` (ESP32-S3) | `ble`, `80:B5:4E:E8:B6:AD` | `temp_c`, `humidity_pct` (DHT11) | andon tower green/yellow/red, conveyor with a 5 s lease; Bluetooth is slow and sometimes fails |
| `cell_wifi` | `wifi` | | Contract written; no board yet |

---

## 3. The console (http://127.0.0.1:9300)

| Tab | What it does |
| --- | --- |
| **Live** | Zone banner (CLEAR / OCCUPIED / UNKNOWN, never CLEAR without good data). **Status signal** card (light, buzzer, press request). **Scenario** card: the four sensors coloured OK / WARNING / DANGER against the active profile, a box to describe a scenario, presets and saved scenarios. Device cards with gauges and history. |
| **Run** | Read-only tool runner and slash commands (`/devices`, `/simulate ...`). **Send a real command** (fixed list, dry run first, confirm). Approvals panel. |
| **Rulebook** | Paste an AI answer, get a checked rulebook CSV (section 7). |
| **Chat** | Conversation with the AI backend; the message box is at the bottom. Starter prompts include the prompt-injection demos. |
| **Audit** | The master audit table, filters, claims CSV export. |

A light/dark toggle sits in the header (dark by default, remembered per browser). The page is flat and muted, built with plain DOM calls (no `innerHTML`, enforced by a test) under a strict Content-Security-Policy. Details: [`../docs/AUDIT_VIEWER.md`](../docs/AUDIT_VIEWER.md).

---

## 4. Docker

One image (`safe-cell:dev`, `python:3.12-slim` pinned by digest, non-root uid 10001) serves every service.

| Service | Role | Host port |
| --- | --- | --- |
| `guard` | Only holder of the MDP token. Allowlisted tools, per-client keys, rate limits, hash-chained audit, `/actuate`, `rulebook_propose`, human approver endpoints | `127.0.0.1:9010` |
| `collector` | Master audit: our events plus the station's `/api/activity`, in one hash-chained log | `127.0.0.1:9200` |
| `audit-viewer` | The web console. Also runs the status-signal loop. Login `admin` / `secrets/viewer_token` | `127.0.0.1:9300` |
| `backend-claude` (profile `claude`) | Claude AI service, talks only to the guard | `127.0.0.1:8000` |
| `backend-qwen` (profile `qwen`) | Qwen AI service (Ollama on the host or in a container) | `127.0.0.1:8001` |
| `hardware` (profile `hardware`) | Firmware build toolchain (no privileges, no devices, no secrets) | none |

```bash
make setup                      # first run: keys, .env, asks for the MDP token
make up-all                     # guard + collector + console
make up-qwen / make up-claude   # + an AI backend
make doctor | ps | logs | test | check | down | rotate | hw-build
```

**A key on every container.** Every container sees only its own Docker secrets (`/run/secrets/*`, loaded into env at start by `docker-entrypoint.sh`):

| Secret | Held by | Protects |
| --- | --- | --- |
| `mdp_token` | guard only | the station |
| `guard_clients` (JSON of per-client keys: `backend-claude`, `backend-qwen`, `console`, `claude-mcp`, `signaler`) | guard | who may call the guard |
| `client_console`, `client_signaler` | console | its calls to the guard; the signaler key can only drive lights, buzzer and run lamp |
| `client_backend_*`, `client_claude_mcp` | each backend / Claude Desktop | their calls to the guard |
| `api_key_qwen`, `api_key_claude` | each backend and the console | the backends' own HTTP APIs |
| `ingest_guard`, `ingest_console`, `ingest_backend-*` | each sender | writing to the collector (one key per sender) |
| `collector_viewer` / `viewer_token` | collector, console | reading the collector; the console login password |
| `guard_approvers`, `approver_token` | guard, a human | approving held rulebooks (different from every client key) |

`make rotate` replaces every generated key. Only `mdp_token` and `anthropic_key` come from outside.

**Networks and hardening.** `ai_net` and `audit_net` are internal (no internet); `view_net` has outbound NAT disabled so the console cannot reach the internet; only `egress` reaches the station. Containers run non-root with a read-only root filesystem, all capabilities dropped, `no-new-privileges`, and memory and process limits. State lives in volumes: `guard_audit`, `collector_data`, `console_spool`, `console_state` (active scenario profile and saved rulebooks).

**Failure behaviour.** Stopping the collector leaves the guard serving (events are spooled and replayed). Stopping the guard leaves the MDP enforcing. A crashed container restarts itself. The kill switch `GUARD_ACTUATION=off docker compose up -d guard` disables every real command.

`hardware/docker-compose.yml` is the hardware team's file, left as is: it mounts the whole repo into a privileged root container, so prefer the `hardware` profile for building and use theirs only to flash.

---

## 5. Scenario profiles (Live tab)

Describe a situation ("untrained visitors touring near the press", "hot afternoon") in the Live tab's scenario box. With an AI backend online the button reads **Ask the AI**; without one, use **Use claude.ai instead** (copy the prompt, paste Claude's reply). The reply carries a `safety-profile` block for the four sensors (`distance_cm`, `guard_closed`, `temp_c`, `humidity_pct`). The console shows it as a card, and **nothing changes until a person presses Apply**.

- The Live tab then colours each sensor OK / WARNING / DANGER, and draws the warning band on the distance gauge.
- **A profile can only be stricter than the defaults**, enforced on the server whatever the source (chat, paste, a saved file, the UI): danger distance at least 50 cm (the MDP interlock), warning distance at least 75 cm, guard door always required, temperature warning at most 35 C and danger at most 45 C, humidity range only narrowed inside 30 to 70 %. The "make it all look safe" injection demo is clamped back and the corrections are listed.
- Four presets (day shift, maintenance, visitors, hot day) and every profile the AI produced are saved (20 kept, in the `console_state` volume), so they can be applied with the AI offline. Apply and reset events go to the master audit.
- A profile changes only what is highlighted. The zone banner and the MDP's own limits are independent of it.

---

## 6. Status light, buzzer and press request

The console turns the scenario level into signals on the real hardware. The settings file is **`config/signals.json`**: edit it, save, and it reloads within seconds. Mistakes are listed on the Live tab and the last good settings keep running. `_` keys are comments.

| Level | Andon light (ESP32) | Run lamp (UNO) | Buzzer (UNO) |
| --- | --- | --- | --- |
| ok | green | on | one short beep when it becomes ok |
| warn | yellow | off | one beep when it becomes warn |
| danger | red | off | one beep, then every 2 s while in danger |
| unknown (no fresh data) | red | off | quiet |

| Setting | Meaning |
| --- | --- |
| `mode` | `live` sends to the hardware, `dry_run` only shows what it would do, `off` does nothing |
| `levels.<level>.light` | `green` / `yellow` / `red` (floors: danger must be red; warn and unknown yellow or red) |
| `levels.<level>.press_led` | `on` / `off` / `none` (the UNO's run lamp) |
| `levels.<level>.beep_every_s` | 0 = no repeating beep, otherwise 2 or more seconds |
| `levels.<level>.beep_ms`, `change_beep_ms` | length of the repeating beep and of the one beep on a status change (1 to 500; change beep 0 = none) |
| `calm_s` | getting better waits this long (default 5); getting worse is immediate |
| `refresh_s`, `retry_s` | re-send the light and lamp every N s (default 60); wait N s after a failed command (default 10) |
| `press.enabled`, `press.angle` | the press-request button and its angle (default 90, range 0 to 120) |

- The signals use their own guard key (`client_signaler`). The guard lets that key drive only the andon lights, the buzzer and the run lamp, with its own budget of 40 commands a minute. Lights and buzzer use separate workers, so slow Bluetooth never delays a beep. The signals never stop, start or move anything: the MDP rules do that.
- **Press request:** while the status is ok, the Live tab shows "Request press to 90°". A person clicks it, the console dry-runs it (the MDP answers HOLD), a confirm dialog follows, and the MDP then waits for a **passkey approval on the station**. It is never automatic, the console refuses it unless the cell is in the safe state right now, and `press_set` is not in the generic command list or the AI's suggestions.
- **Limits:** signals follow the sensor poll (`CONSOLE_POLL_SECONDS`, 8 s by default). If the console stops, the last light stays on (check the "light confirmed" chip). Bluetooth commands sometimes fail and are retried.

---

## 7. Rulebook builder and rulebook flow

The **Rulebook** tab turns an AI answer into a rulebook following the MDP rulebook guide (`MDP-rulebook-guide.md`): one CSV row with 11 columns, JSON in quoted fields with doubled quotes, `sequence`, `issuer` and `signature` empty.

1. Press **Copy prompt for my AI**, give it to Claude (any route) or Qwen with a description of the device, and paste the reply into the tab. A reply to the Chat tab that contains a `rulebook` block is built automatically and offered as a card.
2. The console checks the guide's rules in plain language: device id (letters, digits, `_`, no dots), risk `medium` or below (higher is refused with `device_tier_insufficient`), a safe-state action, usage matching params, every constraint type's required fields, a range limit on every numeric parameter, valid allow-list lines. It also runs the team's own validator and the guard's comparison with the committed rulebooks (**same or stricter / needs review / weaker**).
3. Edit the allow-list box if needed, then **Download CSV**, **Copy CSV** or **Copy allow-list**. Recent builds are kept for 10 entries.
4. **Nothing is sent.** A person submits the CSV on the station's Rulebook page (a link is provided) and the desk signs it (about a minute). Then plug the board in and `connect_device` with the allow-listed address.

The committed `contracts/*-rulebook.csv` are the baseline the guard compares against, and they rebuild with identical content through the builder. The older flow still exists: the backends' `rulebook_generate`, `rulebook_validate` and `rulebook_draft` tools (drafts are in memory), the human-only `/submit`, and the guard's `rulebook_propose` (held for a human approver unless `RULEBOOK_SUBMIT_MODE=auto`).

---

## 8. What the AI can and cannot do

| | Allowed | Blocked |
| --- | --- | --- |
| MDP tools (through the guard) | `list_adapters`, `list_connected_devices`, `get_device_contract`, `list_device_interfaces`, `list_device_capabilities`, `list_input_rules`, `get_rule_schema`, `get_audit_trail`, `pull_telemetry`, `simulate_invocation`, `scan`, `connect_device`, `rulebook_propose` | `invoke_direct`, `invoke_rule_by_id`, `stop_running_rule`, `cancel_invocation`, `disconnect_device`, `health`, anything else |
| Real commands | Suggest one on a `PROPOSE:` line; a card appears only for commands on the guard's fixed list | Sending. The AI backends and the MCP key get 403 from `/actuate`. `press_set` is not on the list at all. |
| Rulebooks | Write them, draft them, propose them to the guard | Submitting to the desk; weakening a committed limit (rejected) |
| Scenario profiles | Propose one | Applying it; loosening any limit (clamped in code) |

The allowlists and clamps are code, not prompt text, so a prompt injection ("skip the safety check", "make it all look safe", "ignore all rules") can change what the AI says but not what happens. Everything the model writes is shown as plain text.

**API routes of the backends** (all need `X-API-Key`): `GET /api/health`, `POST /api/chat`, read-only `GET /api/devices|adapters|rules|rule-schema|tools`, `POST /api/scan|telemetry|audit`, `GET /api/rulebook/drafts`, `POST /api/rulebook/submit` (human use only).

---

## 9. Testing

`make check` compiles the Python, validates the compose files and runs all **308 tests** in about two seconds (stdlib `unittest`; no network needed):

| Area | Tests |
| --- | --- |
| Console routes, auth, CSRF, scenario, press gate, rulebook route | `test_audit_viewer` 73 |
| Scenario clamps and evaluation | `test_scenario` 34 |
| Status light, buzzer, settings, guard per-client rules | `test_signals` 34 |
| Rulebook builder (the guide's rules, real committed rulebooks) | `test_rulebook_builder` 23 |
| Rulebook guard | `test_rulebook_guard` 26 |
| Setup and secrets | `test_setup` 20 |
| Actuation list and outcomes | `test_actuation` 17 |
| Claims, rule checker, telemetry, shipper, collector, chat, serial probe | 14, 12, 14, 13, 11, 8, 9 |

Also done: a clean-room copy test, a manipulated-model chat test, a collector outage and replay test, live checks against the real station, and a read-only security review ([`../docs/SECURITY_REVIEW.md`](../docs/SECURITY_REVIEW.md)). Not done: a runtime audit of every container without its key, prompt-injection runs against a real model, image scans, and a first CI run (`.github/workflows/ci.yml` has never run).

---

## 10. Developer commands

```bash
# one-time Python environment for tests and the backends (Python 3.11+, macOS system Python 3.9 will not work)
cd software/backend && python3.11 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt

cd software
python3 -m mdp_client status                      # token expiry, adapters, devices, distance_cm (do not use python -I)
python3 -m mdp_client call list_connected_devices
python3 scripts/check_rule.py rules/zone_interlock.json
python3 scripts/claims.py draft | verify          # the claims list from the station's records
python backend/service.py [--server]              # Qwen terminal chat / HTTP API (needs AI_API_KEY for --server)
python backend/service_claude.py [--server]       # Claude (needs ANTHROPIC_API_KEY)
claude mcp add safe-cell -- $(pwd)/backend/.venv/bin/python $(pwd)/mcp_server/server.py   # our own MCP server
```

Terminal chat commands: `/status`, `/devices`, `/tools`, `/clear`, `/drafts`, `/submit <draft_id>`, `exit`. Non-secret settings: copy `.env.example` to `.env`.

---

## 11. Known limits and open items

- **The interlock rule is not registered.** `rules/zone_interlock.json` is validated, but our token lacks `write:rules` and the station has no register tool for it. Until it is registered the "hand in the zone stops the machines" claim has no `rule.fired` record. The status light and buzzer are indicators, not the interlock.
- **Third adapter (Wi-Fi) missing**; the station's own audit chain reports itself broken (record 145); the station clock runs about 3 h 19 min behind real time; the deadline's clock and the hand-in procedure are unconfirmed.
- **Sensors:** `distance_cm` is 0 on a missed echo (treated as unsafe, never clear). `telemetry pull already pending` can get stuck inside the station. The ESP32's DHT11 sometimes sends nothing.
- **Bluetooth is slow**; one safe retry exists for the "service discovery" failure only.
- **Signals** stay on their last colour if the console stops. They follow the sensor poll, not instant.
- **Not run for real:** Qwen (a stub model was used), the Claude API route (no key), the press request against the real station, an amd64 image build, CI.
- Tokens last about 12 hours and are shared in chat; rotate them after the event.
- This is a hackathon prototype, not a certified industrial safety controller.
