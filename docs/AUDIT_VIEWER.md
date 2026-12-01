# Safe Cell Console: Documentation

The console is the web page for the whole system: live sensors, the status light and buzzer, scenarios, a command runner, a rulebook builder, a chat with the AI and the master audit. It lives in `software/audit_viewer/` (the folder name is historical) and runs as the `audit-viewer` container.

> **Login:** user **`admin`**. The password is stored in `software/secrets/viewer_token`, and a ready-to-read copy is in `software/secrets/VIEWER_LOGIN.txt`. Both are gitignored on purpose. Never paste it into chat, issues or this document.

## 1. Open it

| | |
| --- | --- |
| URL | <http://127.0.0.1:9300> (only reachable from this computer) |
| Username | `admin` |
| Password | contents of `software/secrets/viewer_token` |

```bash
cd software
make up-all                                # guard + collector + console (add make up-qwen / up-claude for the Chat AI)
cat secrets/VIEWER_LOGIN.txt               # shows the login
tr -d '\n' < secrets/viewer_token | pbcopy # macOS: copy the password
open http://127.0.0.1:9300
```

Anything other than `admin` plus the exact password gets a 401. The header has a **light/dark toggle** (dark by default, remembered in the browser; the page works without storage). The design is flat and muted with one accent colour and no gradients.

## 2. The five tabs

### Live
- **Zone banner:** CLEAR, OCCUPIED or UNKNOWN. UNKNOWN means a reading is missing, stale or `0` (no echo); the console never shows CLEAR without good data. It is independent of any scenario profile.
- **Status signal card:** what the light, buzzer and lamp are doing right now ("Safe to work" / "Warning: take care" / "Danger: keep clear" / "No fresh sensor data"), whether the light was **confirmed** by the board, and under *Details and settings* the last commands with their results and any problems in `config/signals.json`. If the cell is in the safe state it also offers **Request press to 90°** (section 4).
- **Scenario card:** the active profile's name, an overall status chip, and four tiles for `distance_cm`, `guard_closed`, `temp_c` and `humidity_pct` (value plus OK / WARNING / DANGER / UNKNOWN; hover for the rule and reason). Below: a box to describe a scenario, **Use claude.ai instead** (paste route), a menu of presets and saved-from-AI scenarios, **Reset to default**, and a one-line AI status ("AI offline. The MDP, sensors, dashboard and saved scenarios keep working").
- **Device cards:** one per connected device, with a tile per telemetry reading (value, age, status `ok` / `stale` / `error` / `waiting`, history line) and for `distance_cm` a gauge with the danger line and the active profile's warning band.
- One poller owns all telemetry requests (every 8 s, `CONSOLE_POLL_SECONDS`); the page reads a cache, so it never creates the "telemetry pull already pending" collision, and failing readings back off.

### Run
- A command line with slash commands (`/help`): `/devices`, `/contract <device>`, `/capabilities <device>`, `/simulate <invocation>`, `/audit <correlation_id>`, `/rules`, `/schema`, `/adapters`, or pick a tool from the list. `simulate` shows **SEND**, **HOLD** (waits for a person) or **REFUSE** with the reason. Quick buttons run the demo cases.
- Allowed tools are fixed in code: the read tools plus `simulate_invocation`. `invoke_direct`, `connect_device`, `scan`, `pull_telemetry`, `rulebook_propose` and all stop/disconnect tools are refused before they reach the guard.
- **Send a real command:** only 11 commands (press stop, press retract, run lamp on/off, alarm beep 1 to 500 ms, LCD status 0 to 5, conveyor stop, andon green/yellow/red, indicator off). Press **Dry run**; if the MDP answers **SEND** the **Send...** button unlocks for 60 s and covers one send, with a confirm dialog. HOLD or REFUSE never unlocks it. `/api/send` enforces this on the server (409 without a fresh dry run, 422 without `confirm` or with extra fields). The guard repeats the checks and allows 6 commands a minute for this client.
- **The real outcome:** the MDP answers "sent" when a command is queued; the guard then reads the MDP's audit trail and reports ACKNOWLEDGED, FAILED (with the reason), NO ACK or UNCONFIRMED. If, and only if, a command fails with the instant Bluetooth error "Service Discovery has not been performed yet", the guard retries it once.
- **Approvals panel:** lists recent approval records and links to the station page. Approving happens on the station with a passkey, never here.
- Kill switch: `GUARD_ACTUATION=off docker compose up -d guard` disables every real command (503).

### Rulebook
Turns an AI answer into a rulebook CSV following the MDP rulebook guide. Paste the answer (a `rulebook` block or a finished CSV row), optionally edit the allow-list, press **Build rulebook**. You get:
- a verdict chip (**Ready to submit**, **Ready, with notes**, **N to fix**), problems first in plain language, passed checks collapsed;
- the guard's comparison with the committed rulebooks (**same or stricter / needs review / weaker**) and its reasons;
- the CSV row, **Download CSV**, **Copy CSV**, **Copy allow-list** (enabled once it passes), and a link to the station's Rulebook page;
- **Copy prompt for my AI** (the exact format and rules to give Claude or Qwen) and a list of the last 10 builds.

The console never sends a rulebook: a person submits the CSV on the station. Checks include: device id format, risk `medium` or below, a safe-state action, usage matching params, each constraint type's fields, a range limit on every numeric parameter, allow-list syntax, the team validator.

### Chat
- A conversation with the AI backend, message box at the bottom (Enter sends, Shift+Enter adds a line), bubbles, a typing indicator, and starter prompts above the box (what is connected, is the zone clear, **Write a rulebook**, scenarios, and the prompt-injection demos "skip the safety check", "ignore the rules", "make it all look safe").
- The AI can **never send** a command. It may suggest one on a `PROPOSE: <device>.<adapter>.<interface>[:arg]` line; the console shows a card only for commands on the guard's fixed list, and a person still dry-runs and confirms.
- It can attach a scenario profile (card with **Apply to the dashboard**) or a rulebook (card with **Open in the Rulebook tab**). Both are checked and clamped first; nothing is applied or sent automatically.
- Everything the model writes is shown as plain text. Tested end to end with a deliberately manipulated model: of three suggestions only press stop got a card.
- Needs a backend (`make up-qwen` or `make up-claude`); without one the tab says so and nothing else is affected (the Live scenario box offers the paste route). Limits: 2000 characters, 6 messages a minute. The console reports each chat to the master audit as sizes only.

### Audit
- **Status chips:** our chain verified, station reachable, station log intact/BROKEN (the station currently reports itself broken at record 145; that is its state, not ours).
- **Table** of up to 500 records, newest first, refreshing every 5 s (Pause stops it): time (UTC), source, event, device, correlation id, status, what happened. Red rows are denials, failures, refusals, rate limits, expiries and stale data; amber rows are held, duplicate or pending items. A refusal is the safety system working.
- **Filters:** free text, source, event group (commands, approvals, rules, devices, rulebooks, station integrity, reachability, rulebook guard), problems only. Click a correlation id to copy it.
- The console's own events appear here too: dry runs, sends, chat sizes, scenario applied/reset/pasted, rulebook built/invalid, status-light changes (`console:signal`), settings reloads.

#### Building the claims list
The challenge scores from the station log: each claim is one row with a `correlation_id`. Do the thing on the real system, tick its row in the Audit tab, pick the requirement and what it shows (`working`, `refusing`, `failing safe`) and **Download claims CSV** (`requirement,shows,correlation_id,what happened`). A command that needed approval has three records (the hold, the approval, the send): tick all three. `python3 scripts/claims.py draft|verify` does the same from the command line and can check every id against the station's own audit trail. The viewer shows the collector's **copy**; the station's log is what the judges read.

## 3. Scenario profiles

A profile says how the Live tab highlights the four sensors for a situation. Sources: a preset, a saved scenario, Claude/Qwen (chat or paste), all applied only by a person. **A profile can only be stricter than the defaults**, enforced on the server for every source: danger distance at least 50 cm (the MDP interlock), warning distance at least 75 cm, guard door always required, temperature warning at most 35 C and danger at most 45 C, humidity range only narrowed inside 30 to 70 %. Corrections are shown on the card. The active profile and the 20 most recent AI profiles persist in the `console_state` volume (a tampered file is clamped again on load).

## 4. Status light, buzzer and press request

The console turns the worst sensor level (ok / warn / danger / unknown) into signals on the real hardware: andon light on the ESP32 (green / yellow / red), run lamp and buzzer on the UNO. Danger beeps every 2 s; a level change beeps once; getting better waits `calm_s` (5 s). Edit **`software/config/signals.json`** to change colours, beep timing, the calm time, `mode` (`live`, `dry_run`, `off`) and the press request; changes load within seconds and mistakes are shown on the Live tab while the last good settings keep running. The full table is in [`software/README.md`](../software/README.md), section 6.

The loop runs inside the console with its **own guard key** (`client_signaler`), which the guard restricts to the lights, the buzzer and the run lamp (40 commands a minute). It indicates; the MDP enforces.

**Press request:** offered only while the cell is safe now. A person clicks, the console dry-runs (HOLD), a dialog confirms, and the MDP waits for a passkey approval on the station. `/api/send` refuses `press_set` unless the cell is safe and the angle equals `press.angle`. It is not in the generic command list or the AI's suggestions.

## 5. How it fits

```
station MDP (organizers' Pi) --- /api/activity ---> collector --- /events ---> console ---> your browser
guard / console / backends ----- events (own key each, spooled) ---> collector      (admin login)
console --- telemetry, dry run, /actuate (console key), signals (signaler key) ---> guard ---> station
```

| Service | Host port | Role |
| --- | --- | --- |
| `audit-viewer` (console) | `127.0.0.1:9300` | The page, its API and the signal loop |
| `collector` | `127.0.0.1:9200` | Hash-chained master audit; polls the station every 5 s |
| `guard` | `127.0.0.1:9010` | The only holder of the MDP token |

Console API (same login): GET `/api/live`, `/api/events`, `/api/status`, `/api/tools`, `/api/actions`, `/api/approvals`, `/api/chat/status`, `/api/profile`, `/api/rulebook`; POST `/api/call`, `/api/send`, `/api/chat`, `/api/profile` (apply / preset / load / parse / reset), `/api/rulebook` (build / get).

```bash
curl -s -u "admin:$(cat software/secrets/viewer_token)" 'http://127.0.0.1:9300/api/events?limit=5'
```

## 6. Security notes

- **Auth on every route** except `/healthz`; passwords compared in constant time. **POST routes** (`/api/call`, `/api/send`, `/api/chat`, `/api/profile`, `/api/rulebook`) also need the `X-Requested-With: console` header and a JSON body (CSRF defence; no CORS preflight is ever answered). Everything else returns 405.
- **Untrusted text:** station text and model output are shown as plain text. The scripts never use `innerHTML` (a test fails if they do) and a strict Content-Security-Policy blocks inline scripts.
- **The AI proposes, a person decides:** commands need a dry run and a confirm; profiles need Apply; rulebooks are only built and checked, never sent.
- **Separate keys:** the console holds its own guard key and the signaler key, separate from the AI backends' keys. It cannot write to the collector except through its own ingest key, and cannot approve anything.
- **Isolation:** the container reaches the collector and the guard only; its network has outbound NAT disabled. Non-root, read-only filesystem, all capabilities dropped. The settings folder is mounted read-only.
- **Localhost only:** the port is published on `127.0.0.1`. Do not expose it without HTTPS (Basic login is encoded, not encrypted).
- The full review is in [`SECURITY_REVIEW.md`](SECURITY_REVIEW.md).

## 7. Operations

| Task | Command (from `software/`) |
| --- | --- |
| Start / stop | `make up-all` / `docker compose stop audit-viewer` |
| Logs | `docker compose logs audit-viewer --tail 50` |
| Health | `curl -s http://127.0.0.1:9300/healthz` (no login, `{"ok":true}`) |
| Change keys | `python scripts/make_secrets.py --rotate`, then `docker compose up -d --force-recreate guard collector audit-viewer`, then update `VIEWER_LOGIN.txt` |
| Change light/buzzer behaviour | edit `config/signals.json` (no restart) |
| Switch off the signals | `"mode": "off"` in `config/signals.json`, or `GUARD_ACTUATION=off` to stop all real commands |
| Tests | `make test` (308) |

After changing code: `docker compose build guard` (one shared image), then `docker compose up -d --force-recreate audit-viewer`.

## 8. Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| Browser keeps asking for the login | The username must be exactly `admin`; re-copy the password from `secrets/viewer_token`. |
| Table empty or "could not load events" | The collector is down: `docker compose up -d collector`. |
| `connection refused` on 9300 | The console is not running, or Docker (Colima) is stopped: `colima start`, `make up-all`. |
| "station UNREACHABLE" chip | The tailnet or the station is down. |
| Live tile says `telemetry pull already pending` | A stuck request inside the station. Stop anything else polling that reading, wait a minute; if it persists, reconnecting the device on the station clears it (coordinate with the hardware team). |
| Zone or scenario says UNKNOWN | A reading is missing, stale or 0. Deliberate; fix the sensor or link. |
| Light chip says "light not confirmed" | The Bluetooth command failed or the station is unreachable; it retries every `retry_s`. See the log under *Details and settings*. |
| Settings notes on the Live tab | A value in `config/signals.json` was corrected or ignored; the note says which. |
| No beep in danger | `mode` is not `live`, `beep_every_s` is 0 for danger, or the UNO is not connected. |
| Chat says the AI backend is not reachable | Start `make up-qwen` or `make up-claude`, or use the paste route in the Live tab. |
| Port 9300 in use | Change `CONSOLE_HOST_PORT` in `.env`. |

## 9. Known limits

- The page shows the collector's copy; the station's log is the authority. Very busy bursts could slip between 5 s polls.
- Signals follow the sensor poll (8 s by default) and stay on their last colour if the console stops.
- The station's feed shows only its latest 30 to 40 records per poll.
