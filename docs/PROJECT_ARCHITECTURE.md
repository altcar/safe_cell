# Model-to-Device Protocol (MDP): Fault-Tolerant Factory Safety Relay

> **Status: superseded (design reference only).** What was actually built is described in [`ARCHITECTURE_AS_BUILT.md`](ARCHITECTURE_AS_BUILT.md). The team uses the organizer-provided MDP on the station Pi, which we cannot modify. We reach it through its MCP server and desk-signed rulebooks (see `README.md` and `contracts/README.md`). The self-built MQTT relay below is not being implemented. Its ideas still apply: cached-rulebook resilience, audit log, AI-outage handling.

## 1. Overview & Hackathon Goal

The **Model-to-Device Protocol (MDP)** is a resilient, fault-tolerant industrial safety relay built on a Raspberry Pi. While modern smart-home ecosystems (like Apple HomePod/HomeKit and Google Home Hub) translate high-level intelligence into device commands, industrial machinery cannot afford downtime or unsafe states when an AI service drops offline.

This project places the **MDP Core** at the absolute center of the architecture:
1. **AI Writes the Rules (Control Plane):** The AI layer analyzes operational context and dynamically publishes safety rules into the MDP rulebook (e.g., *"Minimum 4 cm proximity clearance required before machine power-up"*). Nothing is hardcoded.
2. **MDP Executes Resiliently (Execution Plane):** Once a rule is stored in the MDP rulebook, the MDP executes it independently. **If the AI container crashes, disconnects, or fails**, the MDP does not halt production—it continues enforcing the last committed rulebook and records the incident in a persistent **Audit Log**.
3. **Hardware Provides Ground Truth:** To energize or keep the machine running, the MDP requires **at least one live hardware sensor input** (e.g., a proximity sensor) acting as the physical ground source of truth confirming the operator is safe.

---

## 2. System Architecture

All components run as isolated Docker containers on a Raspberry Pi communicating asynchronously over a local **MQTT Broker (Eclipse Mosquitto)**.

```text
+-------------------------------------------------------------------+
| 1. AI LAYER (Rule Author - Asynchronous & Fault-Tolerant)         |
|    - Synthesizes dynamic safety rules (e.g., proximity >= 4.0 cm) |
|    - Publishes rules to MDP; if AI fails, MDP continues running   |
+-------------------------------------------------------------------+
                                  |
                     Commits Rule (JSON over MQTT)
                                  v
+-------------------------------------------------------------------+
| 2. MDP CORE (Central Resilient Relay & Audit Engine)              |
|    - Persists active rulebook locally (/data/rulebook.json)       |
|    - Evaluates live Hardware Ground Truth against active rules    |
|    - Appends AI outages, rule updates & state flips to Audit Log  |
+-------------------------------------------------------------------+
                                  ^
                                  | Live Sensor Telemetry (Ground Truth)
                                  | & Relay Actuation (LOCK / UNLOCK)
+-------------------------------------------------------------------+
| 3. HARDWARE LAYER (Arduino + ESP32 + Proximity Sensor)            |
|    - Captures physical ground truth (e.g., distance_cm = 5.4)     |
|    - Drives physical machine relay based on MDP commands          |
+-------------------------------------------------------------------+
```

---

## 3. Core Architectural Principles

| Component | Role | Failure & Resilience Behavior |
| :--- | :--- | :--- |
| **MDP Core (`mdp-relay`)** | **The Centerpiece.** Persists AI-generated rules, verifies live hardware ground truth against the rulebook, controls the ESP32 relay, and writes the audit log. | **Resilient Execution:** Continues operating seamlessly during AI outages using cached rules. Only locks the machine if hardware ground truth violates a rule or all hardware telemetry is lost. |
| **AI Service (`ai-rule-engine`)** | **Dynamic Policy Generator.** Determines required safety constraints and thresholds based on machine context and pushes them to the MDP. | **Non-Blocking:** If the container crashes or stops responding, MDP logs `AI_OUTAGE_DEGRADED_MODE` to `audit.jsonl` and maintains normal machine operation under the existing rulebook. |
| **Hardware Bridge (`hardware-service`)** | **Ground Source of Truth.** Reads Arduino/ESP32 sensors (proximity sensor, safety interlocks) and bridges telemetry/relay states via MQTT. | **Mandatory Ground Truth:** MDP requires at least one valid hardware sensor stream confirming operator safety before energizing the relay. |

---

## 4. MQTT Topic & JSON Message Schemas

### A. AI Rule Commit (`factory/station01/ai/rules`)
Published by the AI container to dynamically set or update the MDP rulebook. Once received, the MDP writes this rule to disk so it survives AI failures or restarts.

```json
{
  "timestamp": "2026-11-28T15:00:05Z",
  "rule_id": "rule_prox_01",
  "source": "ai_engine",
  "constraints": [
    {
      "sensor": "proximity_cm",
      "operator": ">=",
      "threshold": 4.0,
      "description": "Minimum 4.0 cm clearance required before machine power-up"
    }
  ]
}
```

### B. Hardware Ground Truth (`factory/station01/hardware/telemetry`)
Streamed from the Arduino/ESP32 hardware layer. Provides the single required ground source of truth proving physical safety.

```json
{
  "timestamp": "2026-11-28T15:00:06Z",
  "station_id": "station_01",
  "ground_truth_valid": true,
  "sensors": {
    "proximity_cm": 5.4
  }
}
```

### C. MDP Relay Command (`factory/station01/mdp/command`)
Issued exclusively by the MDP Core to the ESP32 relay controller.

```json
{
  "timestamp": "2026-11-28T15:00:07Z",
  "station_id": "station_01",
  "action": "UNLOCK",
  "relay_state": 1,
  "active_rule_id": "rule_prox_01",
  "ground_truth_verified": true,
  "degraded_ai_mode": false
}
```

### D. MDP Audit Log (`factory/station01/mdp/audit` & `/data/audit.jsonl`)
Append-only log capturing every rule commit, relay state change, rule violation, or AI failure while execution continues.

```json
{
  "timestamp": "2026-11-28T15:00:12Z",
  "event_type": "AI_OFFLINE_CONTINUING_WITH_CACHED_RULEBOOK",
  "active_rule_id": "rule_prox_01",
  "hardware_ground_truth": {
    "proximity_cm": 5.4,
    "satisfies_rule": true
  },
  "relay_state": 1,
  "details": "AI heartbeat lost. Logged anomaly; continuing machine execution under cached rule (proximity_cm >= 4.0)."
}
```

---

## 5. Docker Deployment (`docker-compose.yml`)

All three layers and the MQTT broker run as isolated containers on the Raspberry Pi. Persistent volumes on the `mdp-relay` container ensure the active rulebook and audit logs are preserved across container restarts.

```yaml
services:
  # 1. Local MQTT Message Bus
  mqtt-broker:
    image: eclipse-mosquitto:2.0
    container_name: mdp_mqtt_broker
    restart: unless-stopped
    ports:
      - "1883:1883"   # MQTT for ESP32 & internal services
      - "9001:9001"   # WebSockets for live dashboard/monitoring
    volumes:
      - ./mosquitto/config:/mosquitto/config
    networks:
      - factory_net

  # 2. MDP Central Relay & Audit Engine (Core)
  mdp-relay:
    build: ./mdp_relay
    container_name: mdp_core
    restart: unless-stopped
    depends_on:
      - mqtt-broker
    environment:
      - MQTT_BROKER=mqtt-broker
      - MQTT_PORT=1883
      - RULEBOOK_PATH=/data/rulebook.json
      - AUDIT_LOG_PATH=/data/audit.jsonl
      - REQUIRE_HARDWARE_GROUND_TRUTH=true
    volumes:
      - ./mdp_data:/data   # Persists cached AI rules & immutable audit logs
    networks:
      - factory_net

  # 3. AI Dynamic Rule Engine
  ai-rule-engine:
    build: ./ai_engine
    container_name: mdp_ai
    restart: unless-stopped
    depends_on:
      - mqtt-broker
    environment:
      - MQTT_BROKER=mqtt-broker
      - MQTT_PORT=1883
    networks:
      - factory_net

  # 4. Hardware Bridge (Arduino / ESP32 Ground Truth)
  hardware-service:
    build: ./hardware_service
    container_name: mdp_hardware
    restart: unless-stopped
    depends_on:
      - mqtt-broker
    environment:
      - MQTT_BROKER=mqtt-broker
      - MQTT_PORT=1883
      - SERIAL_PORT=/dev/ttyUSB0
    devices:
      - "/dev/ttyUSB0:/dev/ttyUSB0"
    networks:
      - factory_net

networks:
  factory_net:
    driver: bridge
```

### Mosquitto Configuration (`./mosquitto/config/mosquitto.conf`)
```conf
listener 1883 0.0.0.0
allow_anonymous true

listener 9001 0.0.0.0
protocol websockets
```

---

## 6. End-to-End Execution & Fault-Tolerance Flow

1. **Dynamic Rule Creation:** The AI container evaluates the task/environment and publishes a rule to `factory/station01/ai/rules` (e.g., `proximity_cm >= 4.0`). The MDP Core persists this rule in `/data/rulebook.json` and logs `RULE_COMMITTED` to `audit.jsonl`.
2. **Ground Truth Verification:** The Arduino reads the physical proximity sensor and forwards the measurement via the ESP32 to the MDP Core.
3. **Relay Actuation:** As long as at least one valid hardware sensor confirms physical safety (`proximity_cm >= 4.0`), the MDP Core sends `UNLOCK` (`relay_state: 1`) to energize the machine.
4. **AI Failure Resilience:** If the AI container stops or crashes mid-operation, the MDP Core detects the missed heartbeat, writes an `AI_OFFLINE` warning to `audit.jsonl`, and **keeps the machine running smoothly** using its locally cached rulebook.
5. **Physical Safety Interlock:** If the proximity sensor drops below `4.0 cm` (or hardware telemetry drops out completely), the MDP Core immediately overrides and issues `LOCK` (`relay_state: 0`), cutting power and logging the safety trip.