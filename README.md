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
| Three adapters | USB (`press_cell`), BLE (`conveyor_line`), and Wi-Fi. |
| Safe limits | Enforce scenario limits per device (`press_cell`: press servo `0–120°`, alarm `≤1000 ms` / `2 s` rate; `conveyor_line`: `5 s` lease, `2 s` start rate, indicator RGB `≤50%`; see `contracts/README.md`). |
| Human approval | A direct AI request to start the press requires a supervisor's passkey. The safety rule is the only automatic start route. The zone interlock applies to both routes. |
| Safety interlock | The press and conveyor can run only while `distance_cm > 50`. At 50 cm or below, MDP stops both. |

## Hardware devices & pinout

### Arduino UNO (`usb_serial`) → `press_cell` (Press Station)

| Component | Pin(s) | Role |
| --- | --- | --- |
| Servo | `9` | Press head (`press_set`, requires `human_confirmation` approval) |
| HC-SR04 Ultrasonic | `11 / 12` (TRIG / ECHO) | Light curtain: detects person in zone (`distance_cm`) |
| Tilt switch | `3` | Guard door open / closed (`guard_closed` / `guard_door`) |
| Push button | `2` | Emergency stop (`estop`, EEPROM monotonic `seq`) |
| Buzzer | `6` | Startup alarm (`alarm_beep`) |
| Red LED | `7` | Running indicator (`run_led_on` / `run_led_off`) |
| LCD 1602 (optional) | `4, 5, 8, 10, 13, A0` + contrast potentiometer on `VO` (`RW → GND`) | Live status and stop reason |

### ESP32-S3 (`ble`) → `conveyor_line` (Conveyor + Andon Tower)

| Component | Pin(s) | Role |
| --- | --- | --- |
| External LED | `18` | Conveyor running (`conveyor_start` / `conveyor_stop`, 5 s lease auto-stop on disconnect) |
| Onboard RGB | `38` | Andon tower: Green = running, Yellow = starting soon, Red = stopped |
| DHT11 | `15` | Cell temperature & humidity (`temp_c` / `humidity_pct`; stops on overheat) |

For full MDP commands, wiring notes, and signed-ready rulebooks, see [`contracts/README.md`](contracts/README.md), [`contracts/press_cell-rulebook.csv`](contracts/press_cell-rulebook.csv), and [`contracts/conveyor_line-rulebook.csv`](contracts/conveyor_line-rulebook.csv).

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
