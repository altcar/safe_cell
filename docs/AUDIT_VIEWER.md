# Safe Cell Console (audit viewer): Documentation

A web console with three tabs: **Live** telemetry, **Run** (an MCP-style read-only and dry-run tool runner) and **Audit** (the master audit with claims export). It can read and dry-run only: it cannot send a command to any device.

The **Audit** tab is a read-only page over the Safe Cell **master audit**. It shows what the MDP station recorded (commands, refusals, approvals, devices, rulebooks) next to what our own services recorded, and it exports the **claims list** the challenge asks for.

> **Login:** user **`admin`**. The password is stored in `software/secrets/viewer_token`, and a ready-to-read copy of the login is in `software/secrets/VIEWER_LOGIN.txt`. Both are gitignored on purpose: a password in a committed file would be published to GitHub. Never paste it into chat, issues or this document.

## 1. Open it

| | |
| --- | --- |
| URL | <http://127.0.0.1:9300> (only reachable from this computer) |
| Username | `admin` |
| Password | contents of `software/secrets/viewer_token` (see `VIEWER_LOGIN.txt`) |

```bash
cd software
docker compose up -d audit-viewer          # starts the viewer and the collector it needs
cat secrets/VIEWER_LOGIN.txt               # shows the login
tr -d '\n' < secrets/viewer_token | pbcopy # macOS: copy the password to the clipboard
open http://127.0.0.1:9300
```

The browser shows a login box. Anything other than `admin` plus the exact password gets a 401.

## 2. The three tabs

### Live
- A zone banner: **CLEAR**, **OCCUPIED** or **UNKNOWN**. It is display only; the MDP does the enforcing. UNKNOWN means a reading is missing, stale or `0` (no echo): the console never shows CLEAR without good data.
- One card per connected device, with a tile per telemetry reading from its signed contract: value, age, status (`ok` / `stale` / `error` / `waiting`), a short history line, and for `distance_cm` a gauge with the 50 cm interlock mark.
- One poller owns all telemetry requests (every 8 s by default; set `CONSOLE_POLL_SECONDS`). The page only reads the cache, so it never creates the "telemetry pull already pending" collision. A failing reading backs off (up to 60 s) instead of hammering the broker.
- If a tile shows `error: telemetry pull already pending ...`, the broker holds a stuck request for that reading. That is a station-side state, not the page; see Troubleshooting.

### Run (MCP-style tool runner)
- A command line with slash commands (`/help` lists them): `/devices`, `/contract <device>`, `/capabilities <device>`, `/simulate <invocation>`, `/audit <correlation_id>`, `/rules`, `/schema`, `/adapters`. Or pick a tool from the list and fill in its fields.
- `simulate` asks the MDP what it would do and shows **SEND**, **HOLD** (waits for a person) or **REFUSE** with the reason and "nothing sent". The quick buttons run the demo cases: press 150 degrees (refused), press 90 degrees (held for approval), press stop (safe state), alarm 1500 ms (too long), conveyor stop.
- Allowed tools are fixed in code: the read tools above plus `simulate_invocation`. `invoke_direct`, `connect_device`, `scan`, `pull_telemetry`, `rulebook_propose` and all stop/disconnect tools are refused before they reach the guard. The POST route also requires an `X-Requested-With: console` header and a JSON body (CSRF defence).

### Audit
The table, filters and claims export described below.

## 2b. What the Audit tab shows

- **Status chips** (top): *our chain verified* (our hash-chained log is intact), *station reachable*, and *station log intact/BROKEN*. The last one reflects the station's own integrity report, which currently says broken (record 145). That is the station's state, not ours.
- **Table** of up to 500 records, newest first, refreshing every 5 seconds (Pause stops it). Columns: time (UTC), source, event, device, correlation id, status, what happened.
- **Colours:** red rows are denials, failures, refusals, rate limits, expiries and stale data. Amber rows are held, duplicate or pending items. These are not always faults: a refusal is the safety system working, which is exactly what you want to show.
- **Filters:** free-text search (event, device, correlation id, text), source, event group (commands, approvals, rules, devices, rulebooks, station integrity, reachability, rulebook guard), and "problems and refusals only".
- **Click a correlation id** to copy it.

## 3. Building the claims list

The challenge scores from the station log: "if it is not in your log, it did not happen". Each claim is one row with a `correlation_id`.

1. Do the thing on the real system (for example, ask for a 150 degree press angle and get refused).
2. In the viewer, find the record (search the device or `denied`) and **tick its row**.
3. Pick the **requirement** (Core 1 to 4, or an optional feature) and what it **shows** (`working`, `refusing`, `failing safe`).
4. Click **Download claims CSV**. You get `claims.csv` with the columns `requirement,shows,correlation_id,what happened`, the format the docs use.
5. A command that needs approval has three records (the hold, the approval, the send). Tick all three and cite them.

"Download view as CSV" exports whatever the filters currently show, with more columns, for your own notes.

Remember the viewer shows our collector's **copy**. The station's own log is what the judges read, so check that the correlation ids also appear on the station's Activity page.

## 4. How it fits

```
station MDP (organizers' Pi) --- /api/activity ---> collector --- /events ---> audit-viewer ---> your browser
guard / backends  -------- events (when wired) ---> collector                     (admin login)
```

| Service | Host port | Role |
| --- | --- | --- |
| `audit-viewer` | `127.0.0.1:9300` | The page, plus two read-only proxy calls |
| `collector` | `127.0.0.1:9200` | One hash-chained log merging station and our events; polls the station every 5 s |
| `guard` | `127.0.0.1:9010` | The only holder of the MDP token; allowlisted tools |

API behind the page (same login, GET only): `/api/events?limit=N&source=NAME` and `/api/status`.

```bash
curl -s -u "admin:$(cat software/secrets/viewer_token)" 'http://127.0.0.1:9300/api/events?limit=5'
```

## 5. Security notes

- **Read and dry-run only:** the single POST route is `/api/call`, limited to the allowlisted read tools and `simulate_invocation`; all other POST, PUT and DELETE requests return 405. The console cannot write to the collector or send any command to a device. It holds its own guard key (`client_console`), separate from the AI backends' keys.
- **Untrusted text:** station summaries are shown as plain text. The script never uses `innerHTML`; a unit test fails if it ever does. A strict Content-Security-Policy blocks inline scripts.
- **Isolation:** the container reaches the collector only. Its network has outbound NAT disabled, so it cannot reach the internet. It runs as a non-root user with a read-only filesystem and every Linux capability dropped.
- **Secrets:** the password is a Docker secret read at start. It is not in the image, not in `docker inspect`, and not in any tracked file. The viewer holds its own copy to call the collector, nothing else.
- **Localhost only:** the port is published on `127.0.0.1`. Do not expose it to a network without HTTPS, because Basic login sends the password in an encoded, not encrypted, header.

## 6. Operations

| Task | Command (from `software/`) |
| --- | --- |
| Start | `docker compose up -d audit-viewer` |
| Stop | `docker compose stop audit-viewer` |
| Logs | `docker compose logs audit-viewer --tail 50` |
| Health | `curl -s http://127.0.0.1:9300/healthz` (no login, returns `{"ok":true}`) |
| Change the password | `python scripts/make_secrets.py --rotate`, then `docker compose up -d --force-recreate collector audit-viewer guard`, then update `VIEWER_LOGIN.txt` |
| Run the tests | `make test` |

## 7. Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| Browser keeps asking for the login | Wrong username or password. The username must be exactly `admin`. Re-copy the password from `secrets/viewer_token`. |
| Page loads but the table is empty or says "could not load events" | The collector is down. `docker compose ps`, then `docker compose up -d collector`. |
| `connection refused` on 9300 | The viewer is not running, or Docker (Colima) is stopped. `colima start`, then `docker compose up -d audit-viewer`. |
| "station UNREACHABLE" chip | The tailnet or the station is down. Check Tailscale and the station page. |
| Live tile says `telemetry pull already pending` | The broker thinks an earlier request for that reading is still open. Make sure nothing else is polling it (another monitor, or the AI backend's `/factory start`), wait a minute, then check again. If it persists, reconnecting the device on the station clears it (changes live state: coordinate with the hardware team). |
| Zone says UNKNOWN | A reading is missing, stale or 0. This is deliberate; fix the sensor or the link. |
| Records stop appearing | The collector only sees the station's latest ~30 to 40 records per poll. Check `docker compose logs collector`. |
| Port 9300 already in use | Change the host side of the `ports` entry in `docker-compose.yml` (for example `127.0.0.1:9301:9300`). |

## 8. Known limits

- Our own services (guard, backends) do not send events to the collector yet, so for now the table is mostly the station's events.
- Very busy bursts could slip between the 5-second polls.
- The page shows the collector's copy. The station's log remains the authority.
