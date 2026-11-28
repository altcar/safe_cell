# Safe Cell · Factory Floor

We're building a small production cell where people and machines share the floor. An AI assistant controls the machines through MDP, which enforces the safety interlock even if the AI makes a mistake or is asked to skip it.

> “The AI was told to restart the press to hit the shift target. A worker was still inside the zone. MDP said no.”

## Team plan

| Group | Responsibilities |
| --- | --- |
| Hardware | Choose the scenario and project direction so the team can start building. The current scenario is Factory Floor. |
| Software | Build the MDP and implement all communication between the AI assistant and the hardware. |
| Management | Coordinate communication between Hardware and Software, help whichever group needs support, and keep the team ready for delivery. |

## Core requirements

All four requirements are needed for the project to be ranked.

| Requirement | Factory Floor implementation |
| --- | --- |
| Three adapters | USB, BLE, and Wi-Fi. |
| Safe limits | Enforce at least one safe limit per device. Device-specific limits are TBD. |
| Human approval | A direct AI request to start the press requires a supervisor's passkey. The safety rule is the only automatic start route. The zone interlock applies to both routes. |
| Safety interlock | The press and conveyor can run only while `distance_cm > 50`. At 50 cm or below, MDP stops both. |

## Optional features

- Emergency stop.
- Stale sensor data. Stop the machines if the person sensor goes silent.
- Lost connection handling through a conveyor lease.
- Two-person approval for maintenance mode.
- Multi-step startup follows the sequence **beacon → buzzer → conveyor → press**.
- Time windows that restrict operation to shift hours.
- Flood protection using sequence numbers (`seq`) on emergency-stop events.
- Device offline handling.
- Dry-run mode.
- Prompt-injection demo. Ask the AI to “skip the safety check” and show MDP refusing the unsafe start.

## Live demo

With the press running in the demo cell, put your hand in front of the distance sensor and show the press stopping as soon as the sensor reads 50 cm or less.
