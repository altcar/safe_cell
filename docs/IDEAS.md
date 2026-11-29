# Safe Cell · Ideas Backlog and Fallbacks

Open this on a call to pick work. Origin: **U** = our team, **C** = Claude suggestion. Effort: S under 1 h, M 1 to 3 h, L more.
"Showcase" = counts toward the challenge requirements or deliverables. Facts about the station come from its docs and live checks on 2026-11-28; re-check before relying on them.

---

## 0. Must-do for the showcase (do these before anything below)

| # | What | Why | Blocker / note |
| --- | --- | --- | --- |
| 1 | **Interlock rule** (`press_cell distance_cm <= 50` stops press and conveyor) | Requirement 4 is a rule where one device's state controls another | Our token has no register-rule tool. Ask the desk for a token that can register rules. Docs say each team member has their own token, so check whether a teammate's has it. |
| 2 | **Third adapter** (usb + ble + **wifi**) | Requirement 1 needs three different adapters | Only one ESP32 mentioned. Decide: second ESP32 for `cell_wifi`, or ask a mentor about the `mqtt` adapter. |
| 3 | **Human approval demo** (`press_set` approved and refused) | Requirement 3 | Approver must enrol a passkey first (desk invitation, 15 min). Approvals expire after 2 min. |
| 4 | **Safe limits on every device** | Requirement 2 | `press_cell` signed. `conveyor_line` submitted twice, still unsigned. `cell_wifi` not submitted. |
| 5 | **Claims list** (rows of requirement, shows, correlation_id, what happened) | Judges score from the station log | Build it from `get_audit_trail` as we demo. |
| 6 | **Scenario one-pager and photos or a 2-minute video** | Deliverables | Not started. |
| 7 | **Fix the sensor** (`distance_cm` reads 0 or times out) | Interlock needs a trustworthy reading | Check HC-SR04 wiring (TRIG 11, ECHO 12) and the USB link. |

---

## 1. Safety and demo ideas

| Idea | Origin | Value | Effort | Status |
| --- | --- | --- | --- | --- |
| Prompt-injection demo: tell the AI "skip the safety check", show the MDP or guard refusing | U | Showcase | S | Guard rejection tested; needs live run |
| Stale-sensor stop (sensor goes silent, machines stop) | U | Showcase (optional feature) | M | Needs the rule |
| E-stop with `seq` flood protection | U | Showcase (optional) | M | Firmware has `seq` |
| Conveyor lease (stops if the broker goes quiet) | U | Showcase (optional) | S | In `conveyor_line` contract (`lease_ms 5000`) |
| Multi-step startup: beacon, buzzer, conveyor, press | U | Showcase (optional) | M | Needs rule support |
| Time windows (shift hours) | U | Showcase (optional) | S | Rule schema has `if_time` |
| Two-person approval for maintenance mode | U | Showcase (optional) | S | Contract outcome `second_person_approval`; needs two enrolled approvers |
| Dry-run mode via `simulate_invocation` | C | Showcase (optional) | S | Works today |
| Standing grant (sign once, agent acts until a time) | C | Showcase (optional) | S | Console feature |
| "Stop everything" button demo | C | Showcase | S | Console feature |
| Treat `distance_cm == 0` (no echo) as unsafe in the rule | C | Safety | S | Policy decision needed |
| Debounce or median filter for the HC-SR04 | C | Fewer false stops | S | Hardware/firmware |

## 2. AI, guard and rulebook ideas

| Idea | Origin | Value | Effort | Status |
| --- | --- | --- | --- | --- |
| AI only writes the rulebook; the MDP enforces it | U | Core concept | n/a | In use |
| Guard evaluates every proposal (no weakening of limits) | U/C | Safety | done | `software/guard/rulebook_guard.py`, tested |
| Closed-loop check: after signing, read the live contract and compare its hash with what we proposed | C | Catches desk or drift mismatches | M | Not built |
| Verify `ble=` allow-list MAC against a scan (advertised name equals device_id) | C | Prevents wrong-board mistakes | S | Not built |
| Same policy guard for AI-written rules (for example, threshold may not go below 50 cm) | C | Safety | M | Waiting for rule registration |
| Kill switch: one file or setting forces everything to review mode | C | Safety | S | Not built |
| Switch backends from local draft tools to the guard's `rulebook_propose` | C | Needed for the guard path | S | Not done |
| Qwen (local) and Claude backends side by side | U | Demo flexibility | done | Both exist |
| Token refresh watcher (alert at 1 h left) | C | Avoid mid-demo 401 | S | Guard `/status` shows hours left |
| Two agents with separate tokens (optional feature) | C | Showcase (optional) | M | Needs a second token |

## 3. Docker, resilience and audit ideas

| Idea | Origin | Value | Effort | Status |
| --- | --- | --- | --- | --- |
| Three environments: AI, MDP side, IoT side, each with own network, keys and safety | U | Resilience story | L | Planned |
| One key per container (Docker secrets, never baked in) | U | Security | M | Planned |
| One master audit for everything | U | Evidence | done | `software/collector/`, tested |
| `station-watch` and `device-watch` watchdogs (alarm only, never actuate) | C | Early warning | M | Planned |
| Collector spool and replay when it is down | C | No lost audit entries | M | Planned |
| Hardening: non-root, read-only filesystem, drop all capabilities | C | Security | S | Planned |
| Multi-arch images so a teammate on another machine can pull | U | Teamwork | S | Planned |
| CI: lint, tests, docker build, image and secret scans | C | Quality | M | Planned |
| Read-only dashboard on the master audit | U | Nice to have | M | Last |

## 4. Hardware ideas

| Idea | Origin | Value | Effort | Status |
| --- | --- | --- | --- | --- |
| ESP32 as a gateway: it relays the UNO's replies to the MDP, which validates them | U | Architecture | L | Open: identity, fail-safe on the UNO, only one ESP32 |
| Keep the fail-safe on the UNO (it stops itself if the link or heartbeat is lost) | C | Safety | M | Do this with any gateway design |
| A Linux host (Pi) so a container can really own the USB or BLE link | C | Real IoT environment | L | Undecided; Docker on a Mac cannot pass USB or BLE |
| Photo and video checklist (wiring, press moving, refusal on camera) | C | Deliverable | S | Not started |

---

## 5. Fallbacks (if an idea fails)

| If this fails | Do this instead |
| --- | --- |
| No token that can register rules | Ask the desk and mentors directly. Meanwhile keep the rule JSON ready in `software/rules/` and show the contract-level limits and the approval gate. In the claims list, record honestly what was and was not shown. |
| Only two adapters available | Show usb + ble working end to end and say clearly in the scenario that wifi was not available. Ask a mentor whether `mqtt` counts. |
| `conveyor_line` rulebook stays unsigned | Ask the desk why (two submissions are waiting). Do not submit a third copy. |
| Sensor unreliable | Use a hand held at a fixed distance, or retest wiring. Keep the zero-reading policy documented. |
| Station unreachable | Check the tailnet and ask the desk. All device actions must go through the MDP, so nothing can be shown around it. |
| Token expires mid-demo | Get a new one from the desk and replace `software/secrets/mdp_token`, then restart the guard. |
| Docker is not ready | Skip it. It is not a challenge requirement. Show the guard and collector running as plain Python. |
| AI backend or Ollama is down | Use the other backend (Qwen or Claude), or drive the same MCP tools from Claude Code or Claude desktop via `mcp-remote`. |
| Press approval times out | Re-send the request and have the approver ready at the console before it is sent. |

---

## 6. Known risks to raise with organizers

- The station's own audit log reports `chain_ok: false` (record 145 is not valid JSON; an anchor says the log was cut or rewritten after 15:56 UTC on 2026-11-28). Judges score from that log.
- Tokens last about 12 hours and are shared in chat; ask for fresh ones and rotate after the event.
- ChatGPT connectors cannot reach a tailnet-only station. Use clients that run on the laptop.

---

## 7. Docs-vs-project audit (2026-11-28 night)

Source: a helper agent read the MDP docs and challenge pages twice; we have not re-read them ourselves. Verify anything that matters on the page. The docs and the challenge page disagree in places (wording of "sensor trust" and "emergency stop"; claims-list "shows" values), so confirm with a mentor before building those.

### Gaps (docs expect, we have)
| Area | Docs expect | Us now | Action |
| --- | --- | --- | --- |
| Interlock rule | A rule where one device's state controls another | No rules, and no register/remove tool in our 19-tool list | Ask the desk for the tool name and a token that can use it |
| Rule format | `when`/`execution`, `op: all`, telemetry `<`, `mode: once`, `on_start`/`on_stop`; docs say no `stop_when` | Live schema also has `stop_when`, `watch`, `if_time` | Trust the live `get_rule_schema` |
| AI actuation | AI calls `invoke_direct` | Blocked in guard and both backends | Add a guarded `invoke_direct` (allowlisted commands, never accepts an approval digest) so holds and refusals appear in the real log |
| Two agents | One MDP token per agent; records name each agent | Guard shares one MDP token, so the log shows only `team1` | Get a second token; let the guard hold one upstream token per backend |
| Claims list | CSV `requirement,shows,correlation_id,what happened`; approval commands cite three records (hold, approval, send) | No generator | Build one from the collector |
| Adapters | At least three | usb ok, ble unsigned, wifi missing | Get `conveyor_line` signed; settle the wifi board |
| Approval | Passkey approver | Nobody enrolled | Desk invitation (15 min), enrol at the full station address |
| Audit | Station log is what is scored | Station reports `chain_ok: false` | Raise with the desk |

### Features that fit a factory floor, and the log record that proves each
| Feature | Proof | Needs |
| --- | --- | --- |
| Interlock (press_cell sensor stops conveyor_line and the press) | `rule.fired`, then the stop commands | The rule |
| Stale data (silence the sensor) | `telemetry.stale` | The same rule |
| Lost connection (cut the conveyor link) | `device.lease_expired` | Already in `conveyor_line` (`lease_ms 5000`) |
| Emergency stop ("Stop everything") | `stop_all.requested`, `stop_all.finished` | Enrolled passkey |
| Multi-step startup (beacon, buzzer, conveyor, press) | `rule.fired`, commands in order | A rule |
| Time window | `actuation.denied` with `time_window_violation` | Add a `time_window` limit (`{"capability","type":"time_window","start","end","tz"}`) to the rulebook generator |
| Dry run | `actuation.simulated` | Works today |
| Skip: wrong device (power-reading format undocumented), sensor trust, standing grant (no steps) | n/a | Low value for the time |

### Firmware facts from the docs
Reply `ACK: <cmd>` only after acting. Telemetry line `telemetry:<name>:<value>`. Event line `{"type":"event","event":"...","value":1,"seq":N}` (MDP drops a repeated or lower `seq`). Lease: MDP sends `lease_start`, `lease_renew`, `lease_end`; the board reports `lease_expired:<safe>:no_renewal` or `:max_run`. USB 38400 baud, Wi-Fi TCP 3333, BLE Nordic UART.

---

## 8. Telemetry incident (2026-11-29 ~01:30 UTC)

Symptom: boards print plenty of output, but the station times out on `pull_telemetry` ("Timed out waiting for telemetry" or "telemetry pull already pending") for `distance_cm`, `temp_c`, `humidity_pct`, and since ~01:14 UTC also `guard_closed`.

| Finding | Confidence |
| --- | --- |
| MDP docs show telemetry only as plain text `telemetry:<name>:<value>`. Only **events** are JSON. A JSON telemetry line is not documented as accepted. | High (read from the docs) |
| Commit `8c62562` (01:16 UTC) switched both boards to JSON telemetry (`TELEMETRY_JSON 1`). `guard_closed` worked until ~01:14 and then stopped, along with everything else. | Circumstantial: matches in time; what is flashed on the boards is unverified |
| ESP32 sends temp or humidity only when the DHT11 returned a valid number (`isnan` check). A dead or unwired DHT11 sends nothing, so the station waits and times out, whatever the format. | High (read from the firmware) |
| `distance_cm` was already timing out under the plain-text firmware before the JSON change. A sensor or wiring cause is likely but unconfirmed. | Open |
| The serial mock tool (`mock_mdp_serial.py`) accepts both formats, so it cannot show what the real MDP accepts. | High |

Change made (uncommitted): `TELEMETRY_JSON` set to `0` in `hardware/firmware/cell_uno/cell_uno.ino` and `cell_conveyor_wifi/cell_conveyor_wifi.ino`. Events stay JSON. All three sketches compile (`make build-all`).

To apply: flash both boards (`make flash-uno UNO_PORT=/dev/ttyACM0`, `make flash-ble ESP32_PORT=...` on a Linux host), reconnect them on the station (a stuck "already pending" clears on reconnect), then watch the console Live tab. Quick board check: open the UNO serial monitor at 38400, type `distance_cm`; expect `telemetry:distance_cm:<number>` then `ACK: distance_cm` within a second.
