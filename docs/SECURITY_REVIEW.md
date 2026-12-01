# Security review: no high-confidence vulnerabilities found

**Date:** 2026-11-29
**Scope:** the uncommitted changes on `main`, reviewed by reading the code only. Nothing was run, and no sub-tasks were used (the false-positive pass was done inline). The diff listing the harness supplied was empty, so the changed files were read directly. They cover the console server, the guard actuation changes, `signals.py`, `scenario.py`, `rulebook_builder.py`, the new static scripts, and the compose and secrets changes.

No finding reached the 8/10 confidence bar, so none are reported. The attack paths that were checked:

| Area | What was traced | Result |
| --- | --- | --- |
| Console auth | `/api/rulebook`, `/api/profile` and the static scripts all sit behind the Basic-auth check. Passwords use `hmac.compare_digest`. POST routes also need the `X-Requested-With: console` header and a JSON content type. OPTIONS gets a 405. | No bypass found. |
| Press request | `/api/send` runs `press_gate` for any `press_set` invocation. The guard accepts `press_set` only for the `console` client, capped at 0–120. It is not in `ALLOWED` or the catalog, so the AI chat and the command list never see it. | No bypass found. A "hold" dry run is accepted for `press_set` only. |
| Signaler key | The guard restricts the `signaler` client to the andon lights, buzzer and run lamp. The 1–500 ms range check still applies. | Enforced in code. |
| Rulebook builder | It only parses JSON and CSV, with no `eval`, pickle or YAML. Allow-list lines are fullmatch-checked. Nothing is sent to the guard or the station. Chat replies are built into a stored draft that a person submits on the station. | A prompt-injected AI can only produce a draft CSV. |
| Scenario profiles | Every profile (chat, paste, saved file, or applied from the UI) is clamped server-side to be no looser than the defaults. | The AI can't weaken the dashboard on its own. |
| XSS | The new scripts build the DOM with `textContent`. The one `href` (the station page) is set server-side and only for `https://`, with `noopener noreferrer`. The CSP allows same-origin scripts only. | No sink found. |
| Path traversal and injection | Static files come from a fixed name map. Store paths come from environment variables. There are no subprocess or SQL sinks. | None found. |

## Below the reporting threshold (not vulnerabilities)

- **Signaler key surface:** the `signaler` key is limited for `/actuate`, but the guard's MCP tools (such as `scan` and `connect_device`) are open to every client key. The key sits in the same container as the console key, so this gives no extra reach. Giving it a per-client tool allowlist would be good hygiene.
- **Sensor lookup:** `scenario.pick()` matches a reading by the suffix `.distance_cm`, so a second device reporting the same sensor name could shadow the real one. That needs a rogue device the station has already signed, which is unlikely. Matching on the exact `press_cell`/`conveyor_line` device ids would remove the risk.
- **CSV download:** an AI-supplied `device_name` starting with `=` becomes a spreadsheet formula if the downloaded CSV is opened in Excel. The file is meant for the station's upload page, and it holds no secrets. Prefixing such cells with `'` would close it.

## Not covered by this pass

The request also asked for confirmation that every container requires its auth key and that the AI can't be prompt-injected. This pass was a read-only review of the changes, so it did not do any of the following:

- Send unauthenticated requests to each running service (collector, guard, console, backends, Ollama) to confirm they refuse them.
- Run prompt-injection tests against the live chat.
- Run image or dependency scans.

These belong in a separate runtime audit.
