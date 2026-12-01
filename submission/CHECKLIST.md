# Final checklist

**Deadline:** Sunday 29 Nov, 09:00 (organisers collect the log, rulebooks and rules from the station). Presentations 10:00 to 11:00, five minutes each.
**Check with the desk:** which clock is the deadline on? The station's clock runs 3 h 19 min behind real time. And how do we hand in?

## Must have (all four to be ranked)
- [ ] **Core 1, three adapters:** USB and Bluetooth have records. Wi-Fi: shown, or stated plainly in the scenario that it was not available.
- [ ] **Core 2, safe limits:** a signed contract with limits on every device. Refusals and working commands are in the claims list.
- [ ] **Core 3, human approval:** hold, approval and send, all three ids cited.
- [ ] **Core 4, interlock:** the rule registered and a `rule.fired` record. If this is not achieved, say so; do not invent it.

## Hand-in (three things)
- [ ] `SCENARIO.md`, at most one page, every `[CONFIRM ...]` resolved (`grep -n "\[CONFIRM\|\[ADD" submission/SCENARIO.md` prints nothing)
- [ ] `CLAIMS.csv`, columns `requirement,shows,correlation_id,what happened`, every row `[ok]` in `claims.py verify`
- [ ] Photos and/or a video of at most 2 minutes (`VIDEO_SCRIPT.md`)

## Do not send
The audit log, rulebooks and rules. The organisers collect them from the station.

## On the day
- [ ] Fresh MDP token; the boards reconnected on the station; the console Live tab not UNKNOWN
- [ ] Both Claude routes open (`software/secrets/CLAUDE_ACCESS.txt`); the stack healthy (`make doctor`); `docker compose ps` shows every container healthy
- [ ] `software/config/signals.json` has `"mode": "live"` (or `dry_run` if the boards are not connected); the Live tab's Status signal card says "light confirmed"
- [ ] Back up `submission/CLAIMS.csv` before running `claims.py draft`; run `claims.py verify` and expect `13 of 13` (or more)
- [ ] Commit and push everything so it exists outside one laptop
- [ ] Rehearse `PRESENTATION.md` once with a timer
- [ ] Nobody has a serial monitor open on the boards, and no other client is polling the same readings
- [ ] The scenario profile on the Live tab is the one you want to show (or press Reset to default)
- [ ] Keys: nothing from `software/secrets/` or `software/.env` in git (`git status`), the viewer password not in any slide or video
