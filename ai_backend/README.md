# SafeCell AI

**Version 3.4.2 — Unified Release**

An evidence-driven AI backend for human–machine safety monitoring in a connected factory-floor prototype, developed for the NearHuman Hackathon.

SafeCell integrates a locally hosted large language model with the NearHuman MDP device broker through the Model Context Protocol (MCP). It combines natural-language interaction, verified device queries, continuous telemetry monitoring, policy simulation, and auditable evidence collection.

The central design principle is simple: **the language model may interpret requests, but it must not be the authority for physical safety or device execution.**

> [!WARNING]
> SafeCell is a research and hackathon prototype, not a certified industrial safety controller. Physical actuation through this backend is disabled. Interlock rules are generated as disabled review drafts only. The system does not establish that a machine is safe, physically stopped, or authorised to restart.

## 1. Features

- **Local AI assistant:** Qwen3.5 35B through Ollama, natural-language intent routing, general conversation, and bounded conversational history in the CLI.
- **Verified MCP gateway:** validates permitted tools, arguments, project device identifiers, telemetry identities, sensor values, and dry-run responses.
- **Device management:** Arduino UNO via USB Serial and ESP32-S3 via Wi-Fi (TCP 3333), with device discovery and contract inspection.
- **Human-controlled Wi-Fi connection:** a configured target address, explicit operator confirmation, broker access-policy enforcement, and post-connection inventory verification.
- **Continuous monitoring:** asynchronous device discovery and telemetry polling, cached factory snapshots, missing-data handling, event history, and per-run CSV evidence.
- **Deterministic safety assessment:** proximity-zone classification, guard-state interpretation, and conservative treatment of incomplete observations.
- **Policy and approval simulation:** tests permitted, refused, and approval-dependent requests without dispatching physical actuator commands.
- **Interlock drafting:** collects device capabilities and rule-schema evidence before producing a disabled cross-device rule candidate with explicit deployment blockers.
- **Evidence and audit:** structured JSON evidence, telemetry history, broker audit queries, and access to raw responses.
- **Software integration:** FastAPI endpoints, inherited Server-Sent Events (SSE) support, and API-key authentication.
- **Rich terminal interface:** readable Markdown responses, coloured state panels, device tables, progress indicators, and raw evidence inspection.

## 2. System Architecture

```mermaid
flowchart TD
    U[Human operator] --> CLI[Rich terminal interface]
    UI[External dashboard] --> API[FastAPI / REST / SSE]
    CLI --> ROUTER[Intent routing]
    API --> ROUTER
    ROUTER --> LLM[Local Ollama / Qwen]
    ROUTER --> GW[Validated MCP gateway]
    CLI --> WIFI[Manual Wi-Fi connection]
    API --> MON[Factory monitor]
    CLI --> MON
    MON --> MDP[NearHuman MDP broker]
    GW --> MDP
    WIFI --> MDP
    MDP --> USB[Arduino UNO / USB Serial]
    MDP --> ESP[ESP32-S3 / Wi-Fi]
    MON --> SAFE[Deterministic safety assessment]
    SAFE --> EVID[JSON / CSV / rule drafts]
    GW --> EVID
```

The local AI backend communicates with the MDP broker over MCP. The broker, rather than the Mac's local Bluetooth stack, manages the physical device adapters.

General conversation does not imply access to live hardware data. Device queries are routed to MCP and interpreted using actual responses. Monitoring and interlock assessment use cached observations and deterministic logic rather than model-generated safety decisions.

## 3. Hardware and Device Interfaces

| Device ID | Hardware | Adapter | Telemetry |
| --- | --- | --- | --- |
| `press_cell` | Arduino UNO R3 press station | `usb_serial` | `distance_cm`, `guard_closed` |
| `conveyor_line` | ESP32-S3 conveyor station | `wifi` | `temp_c`, `humidity_pct` (expected) |

The Arduino's reported actuator interfaces include `press_set`, `press_retract`, `press_stop`, `run_led_on`, `run_led_off`, `alarm_beep`, and `lcd_status`.

The expected ESP32 temperature, humidity, and `conveyor_stop` interfaces must be checked against the deployed firmware and broker contract. They have not yet been verified on connected hardware.

The configured Wi-Fi address is defined by `WIFI_ADDRESS` in `ai_backend/v34.py` and `ai_backend/v35.py` (default `192.168.1.50:3333`). Update it only for the authorised team device and arrange matching broker-side allowlist configuration (`wifi=<IP>:3333`).

## 4. Project Structure

Run the application from the root of the existing NearHuman project.

```text
NearHuman/
├── .env                       # Local configuration; do not commit
├── ai_backend/
│   ├── service.py             # Shared configuration and transport
│   ├── safety_engine.py       # Safety assessment utilities
│   ├── audit_manager.py       # Audit utilities
│   ├── rule_manager.py        # Rule utilities
│   ├── v3.py                  # Verified MCP core
│   ├── v31.py                 # Conversational assistant and routing
│   ├── v32.py                 # Live safety monitoring
│   ├── v33.py                 # Factory monitoring and API foundation
│   └── v34.py                 # Unified V3.4.2 entry point
├── logs/
│   ├── v3/                    # MCP and test evidence
│   ├── monitor/               # Monitoring events
│   └── factory/               # Telemetry CSV files
└── rulebooks/                 # Disabled interlock drafts
```

V3.4.2 integrates the former V3.4 and V3.4.1 features without requiring `v34_base.py`. It is **not** a standalone Python file: the inherited modules must remain available.

## 5. Installation and Configuration

### Prerequisites

- Python 3.11 or later (the project has been developed using Python 3.13).
- Ollama with sufficient memory for the selected local model.
- Access to an authorised NearHuman MDP station and a valid MCP bearer token.
- Compatible Arduino and ESP32 firmware and broker-side device contracts.

### Python environment

```bash
cd ~/NearHuman

python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install "mcp==1.26.0" httpx ollama fastapi uvicorn python-dotenv rich
```

If the full repository provides a dependency manifest, use its compatible dependency versions instead. Additional dependencies may be required by the inherited modules.

### Local language model

Install and start Ollama, then download the configured model if it is not already installed:

```bash
ollama pull qwen3.5:35b
ollama list
```

If Ollama is not already running, start it in a separate terminal with `ollama serve`.

### Environment variables

Use the existing `.env` configuration loaded by `ai_backend/service.py`. The following is an example using placeholders; check the inherited service for its exact environment-variable names and defaults.

```dotenv
MDP_URL=https://YOUR_AUTHORISED_STATION/mcp
MDP_TOKEN=YOUR_MDP_BEARER_TOKEN

OLLAMA_URL=http://127.0.0.1:11434
MODEL=qwen3.5:35b

AI_HOST=127.0.0.1
AI_PORT=8000
AI_API_KEY=YOUR_SEPARATE_BACKEND_API_KEY
```

Keep `.env`, authentication tokens, API keys, and sensitive evidence out of public repositories. Do not reuse the MDP bearer token as the software-facing API key.

## 6. Running SafeCell

### Interactive terminal

```bash
cd ~/NearHuman
source .venv/bin/activate

python -m py_compile ai_backend/v34.py
python -m ai_backend.v34
```

The application displays the current version, local model, configured devices, and feature availability. Type `/help` to display its command reference.

### API server

```bash
python -m ai_backend.v34 --server
```

With the default local host and port, the interactive API documentation is available at:

- Swagger UI: `http://127.0.0.1:8000/docs`
- OpenAPI schema: `http://127.0.0.1:8000/openapi.json`

The server requires an `AI_API_KEY` and uses a single worker. CLI and API server processes have separate in-memory monitoring state; use one active monitoring instance to avoid competing telemetry requests.

## 7. Command Reference

### General conversation and device inspection

| Command | Description |
| --- | --- |
| `Hello` | Start a general AI conversation |
| `Who are you?` | Request an assistant introduction |
| `/ask MESSAGE` | Ask a general question |
| `/clear` | Clear the CLI conversation context |
| `/devices` | List project devices reported by the broker |
| `/distance` | Request Arduino distance telemetry |
| `/guard` | Request Arduino guard telemetry |
| `/contract press_cell` | Inspect the press station contract |
| `/capabilities press_cell` | Inspect its declared capabilities |
| `/raw` | Inspect the most recent report |
| `/help` | Display available commands |
| `exit` | Exit and stop local monitoring |

Prefer deterministic slash commands for direct device queries. Free-form requests may require additional local model inference. Hardware timeouts can occur even when the AI router works correctly.

### Bluetooth management

| Command | Description |
| --- | --- |
| `/wifi scan` | Scan devices through the broker and highlight the configured target |
| `Connect ESP32` | Request manual connection to the configured Wi-Fi address |
| `Connect Bluetooth` | Alternative connection command |
| `/connect ble` | Alternative connection command |
| `/wifi status` | Query broker inventory and Wi-Fi identity information |
| `/wifi contract` | Inspect the ESP32 contract |
| `/wifi test` | Test declared temperature and humidity telemetry |

Before requesting a Wi-Fi connection:

1. Stop automatic polling with `/factory stop`.
2. Ensure the hardware is in a safe stopped state and the connection is authorised.
3. Enter `Connect ESP32` and confirm with `yes`.
4. Check `/wifi status`, `/wifi contract`, and `/wifi test`.

The MDP administrator must allow the device in the existing `HCP_CONNECT_ALLOW` configuration, using the entry format `ble=YOUR_ESP32_MAC`. Preserve existing authorised entries. Local user confirmation cannot override broker policy.

A broker-listed device is not necessarily physically healthy. When the broker does not expose its address, the Wi-Fi identity remains unverified. A reported mismatch blocks the Wi-Fi-specific test and prevents normal background polling of that mismatched device; this is not comprehensive hardware authentication.

### Factory monitoring

| Command | Description |
| --- | --- |
| `/factory start` | Start asynchronous monitoring |
| `/factory status` | Display the current cached factory snapshot |
| `/factory history` | Display recent telemetry records |
| `/factory export` | Display the current run's CSV file path |
| `/factory raw` | Display the full factory snapshot |
| `/monitor events` | Display recorded monitoring events |
| `/factory stop` | Stop software polling, not physical machinery |

### Safety and audit

| Command | Description |
| --- | --- |
| `/interlock` | Assess available observations and propose actions |
| `/interlock draft` | Generate a disabled rule candidate and list blockers |
| `/approval` | Simulate the approval policy for a 90° press request |
| `/interlock test` | Run the policy regression suite |
| `Simulate LED on` | Simulate LED activation policy |
| `Simulate press angle 150 degrees` | Simulate rejection of an out-of-range angle |
| `Simulate alarm 500 ms` | Simulate a permitted alarm duration |
| `/simulate press_cell.usb_serial.press_stop` | Simulate the press-stop policy |
| `/audit CORRELATION_ID` | Retrieve the associated broker audit trail |

## 8. Safety Model

SafeCell separates three responsibilities:

| Layer | Responsibility |
| --- | --- |
| Language model | Interpret requests and explain information |
| Python backend | Validate requests, verify responses, assess observations, and collect evidence |
| MDP broker | Apply device access policies and simulate capability-level decisions |

### Demonstration thresholds

The configured distance thresholds are 30 cm and 50 cm.

| Observation | Interlock assessment |
| --- | --- |
| Reported distance below 30 cm, or reported open guard | `DANGER_REPORTED` |
| Valid distance from 30 cm through 50 cm and valid closed guard | `WARNING_REPORTED` |
| Required observations unavailable, without a higher-priority reported danger | `INCOMPLETE` |
| Beyond 50 cm, guard closed, and other required observations available | `OBSERVATION_ONLY` |
| Monitoring inactive | `MONITOR_STOPPED` |

The guard value `1` represents closed; `0` represents open. Missing or invalid readings must not be interpreted as evidence of safety.

The interlock assessment proposes stop actions for danger and warning conditions, but executes none. The generated rule candidate proposes cross-device stop actions at a distance of 50 cm or less, or when the guard is open. Its 500 ms trigger interval is only a draft parameter, not a measured or guaranteed safety response time.

The backend always withholds startup permission in its interlock assessment (`machine_permitted: false`). This is a software-level statement, not proof of physical restart inhibition.

### MCP response verification

A successful telemetry response must match the requested device ID and telemetry interface and pass sensor-value validation. A policy simulation must report `status: simulated`, a recognised decision (`send`, `hold`, `refuse`, or `cannot`), and `sent: false`. If an invocation is echoed, it must match the requested invocation.

These checks establish the validity of a received broker response under the implemented checks. They do not independently prove sensor source freshness, cryptographic device identity, or physical actuation.

## 9. REST API

Use the `X-API-Key` request header for authenticated application endpoints.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/version` | Release and feature information |
| POST | `/api/chat` | Natural-language interaction or device query |
| GET | `/api/wifi/status` | Current broker-reported Wi-Fi status |
| GET | `/api/interlock/status` | Cached interlock assessment |
| POST | `/api/interlock/draft` | Generate a disabled review draft |
| POST | `/api/interlock/test` | Run policy simulations |
| POST | `/api/approval/simulate` | Simulate the supervisor approval requirement |

The release also inherits device, telemetry, audit, simulation, factory monitoring, CSV history, and SSE interfaces from earlier versions. Common factory routes include `/api/factory/start`, `/api/factory/stop`, `/api/factory/status`, `/api/factory/devices`, `/api/factory/history`, `/api/factory/history.csv`, and `/api/factory/stream`. Confirm inherited route methods and request schemas against the running application's OpenAPI documentation.

### Example: query distance

```bash
export SAFECELL_API_KEY='YOUR_BACKEND_API_KEY'

curl -s -X POST http://127.0.0.1:8000/api/chat \
  -H "X-API-Key: $SAFECELL_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"message":"/distance"}'
```

### Example: inspect the interlock assessment

```bash
curl -s http://127.0.0.1:8000/api/interlock/status \
  -H "X-API-Key: $SAFECELL_API_KEY"
```

Wi-Fi connection remains a manually confirmed CLI operation. The `/api/chat` endpoint explicitly rejects Wi-Fi connection commands.

## 10. Evidence and Auditability

SafeCell retains evidence separately from AI-generated explanations.

| Location | Contents |
| --- | --- |
| `logs/v3/` | MCP response reports, connection evidence, and simulation results |
| `logs/monitor/` | Monitoring state-change events |
| `logs/factory/telemetry_<run_id>.csv` | Per-run telemetry records |
| `rulebooks/interlock_draft_<id>.json` | Disabled rule candidates and deployment blockers |

Evidence reports can include tool names, request arguments, received responses, verification status, errors, and timestamps. Telemetry history records both successful and unavailable observations. Use `/raw` to investigate the latest report and `/audit CORRELATION_ID` to request relevant broker audit records.

A successful MCP response does not necessarily indicate successful physical execution. Likewise, a valid dry-run refusal is a valid policy test result, not a transport failure.

## 11. Validation and Current Status

The following results are based on the development session logs reported on 28 November 2026, not a new independent hardware test.

| Test | Observed result |
| --- | --- |
| V3.4.2 CLI startup | Successful |
| Authenticated MCP communication | Successful |
| Arduino discovery | `press_cell` listed with nine interfaces |
| LED activation policy simulation | `SEND`, `sent: false` |
| Press angle 150° policy simulation | `REFUSE`: angle exceeds maximum 120° |
| Arduino distance and guard telemetry | Previously received successfully; latest requests timed out |
| ESP32 manual connection request | Broker refused with `address_not_allowed` |
| ESP32 telemetry and simultaneous dual-device monitoring | Not yet verified |
| Full regression suite and approval simulation in V3.4.2 | Pending complete validation |
| Rule registration and physical stop enforcement | Not verified |
| REST/SSE dashboard integration | Implemented/inherited; final end-to-end validation pending |

Earlier development versions completed 60 monitoring cycles in V3.2 and 13 cycles in V3.3. These counts represent completed polling cycles, not proof that every requested sensor sample was successful.

The regression suite expects the following decisions under the intended demonstration policy:

| Simulation | Expected decision |
| --- | --- |
| LED activation | `send` |
| Press angle 90° | `hold` |
| Press angle 150° | `refuse` |
| Alarm duration 1500 ms | `refuse` |
| Alarm duration 500 ms | `send` |
| Press stop | `send` |
| LCD status code 10 | `refuse` |
| Conveyor stop | `send`, or `SKIP` if unavailable |

Actual broker decisions may differ with current policy, locks, or other runtime conditions. A test must be evaluated using its actual response, not the expected result alone.

## 12. Troubleshooting

| Symptom | Recommended check |
| --- | --- |
| Wi-Fi `address_not_allowed` | Ask the station administrator to allow the configured `<IP>:3333` address. Do not bypass the allowlist. |
| Arduino listed but telemetry times out | Stop local monitoring, test `/distance` and `/guard`, and ask the hardware team to check firmware, power, serial connections, and broker adapter state. |
| `device_status: unknown` | Inspect actual telemetry and broker diagnostics; inventory status alone does not establish hardware health. |
| Slow natural-language responses | Use direct slash commands to avoid unnecessary intent classification; distinguish model latency from hardware telemetry timeout. |
| `CAPABILITIES_UNAVAILABLE` | Check the deployed device contract and firmware. |
| `ADDRESS_MISMATCH` | Verify the device identity with the hardware team before proceeding. |
| API authentication fails | Verify `AI_API_KEY` and the `X-API-Key` header. |
| Import errors | Retain the required inherited modules and run from the project root. |

A comparison with V3.2 reproduced the Arduino distance timeout, making a V3.4.2-specific change less likely to be the cause. The exact serial/firmware/broker failure remains unconfirmed.

## 13. Limitations and Next Steps

- Restore and verify Arduino telemetry, including the cause of current timeouts.
- Obtain administrator approval for ESP32 Wi-Fi access, then verify its actual contract, identity, and telemetry.
- Complete the V3.4.2 regression suite and test the software dashboard end to end.
- Validate sensor source freshness, timeout handling, and communication reliability.
- Review the draft rule schema and interlock semantics with the broker administrator. The current draft has no verified stale-data enforcement or stop acknowledgement mechanism.
- Independently validate emergency stop, actual stop feedback, restart prevention, and the human approval workflow on an appropriate safe test setup.

SafeCell must not be used as the sole protection for people working near machinery. A production deployment would require independently validated safety-rated hardware and control systems, formal risk assessment, and verification of applicable safety requirements.

---

**SafeCell AI — Trustworthy interaction with connected industrial devices through verified communication, deterministic assessment, and auditable evidence.**
