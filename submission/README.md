# Submission package

The challenge asks for three things: a scenario (one page), a claims list (correlation ids from the MDP's own log), and photos or up to two minutes of video. Judges score from the log: "if it is not in your log, it did not happen". Nothing here claims more than the log shows.

| File | What it is | State |
| --- | --- | --- |
| `SCENARIO.md` | The one-page scenario | Drafted. Has `[CONFIRM ...]` marks to resolve once the station is back |
| `CLAIMS.csv` | Claims list in the challenge's format | **13 rows, all confirmed by the station's own audit trail** (`claims.py verify`, 2026-11-29). Back it up before running `claims.py draft`: the station's feed rotates and a fresh draft had only 7 rows |
| `CLAIMS_GAPS.md` | What has no record yet and therefore no row | Generated with the 13-row draft |
| `VIDEO_SCRIPT.md` | Shot list for the 2-minute video, photo list | Ready (now includes the status light and scenario shot), nothing filmed yet |
| `PRESENTATION.md` | 5-minute outline and likely questions | Ready (includes the new console features) |
| `DEMO_RUNBOOK.md` | Step-by-step for the station session | Ready |
| `CHECKLIST.md` | Final checklist and deadline notes | Ready |

Tools (in `software/scripts/`): `claims.py draft|verify`, `check_rule.py`, `setup.py doctor`. Background: [`../docs/ARCHITECTURE_AS_BUILT.md`](../docs/ARCHITECTURE_AS_BUILT.md), [`../software/README.md`](../software/README.md), [`../docs/SECURITY_REVIEW.md`](../docs/SECURITY_REVIEW.md).

## Where we stand

| Requirement | Evidence in the station's log | Gap |
| --- | --- | --- |
| Core 1, three adapters | Commands on `usb_serial` and `ble`, acknowledged | No Wi-Fi board |
| Core 2, safe limits | Refusals (beep over 1000 ms, colour over 50 percent) and working commands, all confirmed | Fresh ones are useful for the video |
| Core 3, human approval | Two complete hold, approval, send chains, confirmed by the station | None |
| Core 4, interlock | **None** | The rule (`software/rules/zone_interlock.json`, validated) is not registered; the station needs to give us a way to register it |
| Optional features | None recorded | Lease, stale data, emergency stop, dry run: see the runbook |

The station is back online (2026-11-29): `claims.py verify` confirmed all 13 rows, and the status light and buzzer commands were acknowledged on both boards. Still open: the interlock rule (Core 4), the third adapter, the optional features' records, the video, and resolving the `[CONFIRM ...]` marks in `SCENARIO.md`.

## What the software adds beyond the four requirements

These are built and running, but they are **not** claims: the claims list cites only records the MDP wrote. They are the story around the cell. The AI, the console and the status light are indicators and helpers; the MDP is the enforcer.

- **Guard and master audit:** every AI request is allowlisted and logged; one hash-chained log merges our events with the station's.
- **Status light and buzzer:** green when safe, yellow in a warning, red with a buzzer every 2 s in danger, from the four sensors; settings in an editable file.
- **Scenario profiles:** describe a situation to an AI (or paste it from claude.ai), apply it with a click; it can only make the dashboard stricter.
- **Rulebook builder:** turns an AI answer into a checked rulebook CSV; a person submits it.
- **Keys on every container, hardening, a security review.**
