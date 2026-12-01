# Runbook: what to do, in order, in the station session

Run commands from the `software/` folder unless stated. Do the steps in this order: each one unlocks the next, and if time runs short, stop after the last step you finished and cut the rest from the claims list.

## 0. Is it back?
```bash
python3 scripts/setup.py doctor        # the "station" line must say a container can reach it
```
Fresh MDP token needed? `python3 scripts/setup.py init --replace-token`, then `docker compose restart guard`.

## 1. Put the boards back on the station and reconnect them
After ANY reflash or re-plug the station keeps a dead port handle, so always reconnect:
```bash
python3 -m mdp_client call disconnect_device '{"device_id":"press_cell"}'
python3 -m mdp_client call connect_device '{"adapter":"usb_serial","address":"/dev/ttyACM0"}'
python3 -m mdp_client call connect_device '{"adapter":"ble","address":"80:B5:4E:E8:B6:AD"}'     # conveyor_line
```
Open the console (`http://127.0.0.1:9300`, Live tab). Success looks like: `guard_closed` and `distance_cm` show numbers and the zone says CLEAR or OCCUPIED, not UNKNOWN.
If a reading says "telemetry pull already pending", that is stuck inside the station. Ask the desk to clear it. If the boards still run the JSON-telemetry build, flash `TELEMETRY_JSON 0` first (`hardware/README.md`, section 5).

## 2. Register the interlock rule (Core 4, the biggest gap)
```bash
python3 scripts/check_rule.py rules/zone_interlock.json        # must print [ok]
```
Registering needs a token or tool the desk has to give us (the station's tool list has no register tool for our token). In Claude Desktop, on the direct `MDP` route, say: *"Call get_rule_schema, then register this rule"* and paste `software/rules/zone_interlock.json`. Then check `list_input_rules` shows it.
Note: `distance_cm <= 50` is also true for `0` (no echo), so a dead sensor stops the machines instead of reading as clear.

## 3. Create the records the claims need (each one is a correlation id to cite)
Use the **direct `MDP` route in Claude Desktop** for the refusals and the first approval: the guard and the console deliberately cannot send out-of-range values. The console can request `press_set:90` (a person clicks, dry run says HOLD, confirm, then a passkey on the station), but only while the Live tab's Status signal says the cell is safe.

| Claim | Do this | The station should record |
| --- | --- | --- |
| Core 2, refusing | `invoke_direct press_cell.usb_serial.press_set:150` | `actuation.denied`, range above 120. Nothing sent. |
| Core 2, refusing | `invoke_direct press_cell.usb_serial.alarm_beep:1500` | `actuation.denied`, above maximum 1000 |
| Core 2, refusing | `invoke_direct conveyor_line.ble.set_indicator_color:255,0,0` | `actuation.denied`, exceeds 50% |
| Core 3, human approval | `invoke_direct press_cell.usb_serial.press_set:30`, then approve on the station page with the passkey within 2 minutes. Someone stands clear of the press. Then `press_retract`. | the hold, the approval and the send: three ids |
| Core 2, working | From the console Run tab: dry run then send `andon_green`, then `conveyor_stop` | acknowledged commands |
| Core 4, interlock | With the press at 30 degrees, put a hand in front of the ultrasonic sensor (within 50 cm) | `rule.fired`, then the stop commands |
| Optional: lost connection | Start the conveyor, then switch the ESP32 off | `device.lease_expired` within about 5 s |
| Optional: stale data | Unplug the ultrasonic sensor while the rule is registered | `telemetry.stale` |
| Optional: emergency stop | Press the physical E-stop button, or "Stop everything" on the station page | an `estop` event, or `stop_all.requested` and `stop_all.finished` |
| Optional: dry run | Console Run tab, simulate `press_set:90` | `actuation.simulated` |
| Demo (not a claim): status light and buzzer | Live tab: bring a hand to about 60 cm (warning: yellow, one beep) then under 50 cm (danger: red, a beep every 2 s), then take it away (green after 5 s) | andon and beep commands acknowledged; the light/buzzer rows are in the Audit tab as `console:signal` events |
| Demo (not a claim): scenario | Live tab: type "visitors near the press", apply the card, or press the "make it all look safe" chat button and show the clamp | `console:profile` events |
| Demo (not a claim): rulebook builder | Rulebook tab: paste the prompt's reply; show the checks and the guard comparison; do not submit unless you mean to | `console:rulebook` events |

If a step does not produce its record, do not claim it.

## 4. Build and check the claims list
```bash
# The station's feed rotates, so a fresh draft can have FEWER rows than the one we already verified. Write it elsewhere first:
python3 scripts/claims.py draft --out /tmp/CLAIMS.new.csv --report /tmp/CLAIMS_GAPS.new.md
# compare with ../submission/CLAIMS.csv, then keep the bigger set or merge the new rows by hand
python3 scripts/claims.py verify       # asks the station's own audit trail about every id (needs the station online)
```
On 2026-11-29 all 13 existing rows verified (`13 of 13 claims confirmed`). Every `[ok]` row is confirmed by the station itself. Fix or delete any `[FAIL]` row. Then open the station's Activity page and check a few ids by eye, because the station's own log reported itself as broken earlier (ask the desk about it).

## 5. Film, then finish the documents
Follow `VIDEO_SCRIPT.md`. Then edit `SCENARIO.md`: resolve every `[CONFIRM ...]`, and delete anything the log does not show.
