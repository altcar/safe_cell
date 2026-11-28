# Safe Cell Hardware ↔ Software Handoff Contracts

This directory holds the signed-ready MDP rulebook CSV files and the interface contract between the **Hardware** and **Software** teams for the **Safe Cell · Factory Floor** scenario.

All actions for custom Tier 3 boards MUST stay at `risk: "low"` or `"medium"` (MDP refuses `high`/`critical` on Tier 3 hardware with `device_tier_insufficient`), and `device_id` values must match the firmware `DEVICE_ID` exactly (no `.`).

---

## 1. Device Contract Summary

| `device_id` | Adapter | Role in Safe Cell | Firmware Sketch | Commands (`kind: action`) | Safe State (`safe_state: true`) | Telemetry / Events |
| --- | --- | --- | --- | --- | --- | --- |
| `cell_uno` | `usb_serial` (`/dev/ttyACM0`, `38400` baud) | Zone Safety Sensor, Alarm & E-Stop Button | `hardware/firmware/cell_uno/cell_uno.ino` | `led_on`, `led_off`, `buzzer_beep:{ms}` (`0..1000`, rate `2000ms`), `servo_set:{angle}` (`0..120`, medium) | `led_off` | `telemetry:distance_cm:<int>` every 1s;<br>`{"type":"event","event":"button","value":1\|0,"seq":N}` (EEPROM monotonic `seq`) |
| `cell_ble` | `ble` (Nordic UART, `<MAC>`) | Cell Beacon & Press Actuator | `hardware/firmware/cell_ble/cell_ble.ino` | `set_indicator_color:{r},{g},{b}` (`magnitude <= 50%`), `set_indicator_off`, `actuator_set_position:{angle}` (`0..120`, medium, `outcome: "human_confirmation"`), `actuator_retract` | `set_indicator_off` / `actuator_retract` | `ACK: <cmd>` |
| `cell_wifi` | `wifi` (`<IP>:3333`) | Conveyor Actuator (with Lease fail-safe) | `hardware/firmware/cell_wifi/cell_wifi.ino` | `set_indicator_color:{r},{g},{b}` (`magnitude <= 80%`, rate `2000ms`, `lease_ms: 5000`, `max_run_s: 30`), `set_indicator_off`, `actuator_set_position:{angle}` (`0..120`, medium, `lease_ms: 5000`, `max_run_s: 30`), `actuator_retract` | `set_indicator_off` / `actuator_retract` | `ACK: <cmd>`;<br>`lease_expired:<safe>:no_renewal` / `:max_run` |

> **Tip:** To avoid collisions if sharing a station, add your team prefix via `gen_rulebook.py --prefix teamN` and update `DEVICE_ID` in each `.ino` file to match.

---

## 2. Wiring Quick Reference

### `cell_uno` (Arduino UNO · USB)
- **LED:** Pin `7` → `220 Ω` resistor → LED → `GND` (mirrored on `LED_BUILTIN` pin `13`)
- **Buzzer:** Pin `6` → `+`, `-` → `GND`
- **Servo:** Signal Pin `9`, `5V`, `GND`
- **Emergency / Stop Button:** Pin `2` → button → `GND` (`INPUT_PULLUP`, `LOW` = pressed)
- **Distance Sensor (`HC-SR04`):** `VCC` → `5V`, `GND` → `GND`, `TRIG` → Pin `11`, `ECHO` → Pin `12`

### `cell_ble` & `cell_wifi` (ESP32-S3 DevKitC-1)
- **USB-C Flash Port:** Use the port labelled **`UART`**
- **Onboard RGB LED:** Pin `38` on board `v1.1` (change `LED_PIN` to `48` if board silkscreen says `v1.0`)
- **Servo Actuator:** Signal Pin `14`

---

## 3. Generating, Validating & Submitting Rulebooks

Inside the hardware Docker container (from `safe_cell/hardware`):

```bash
# Generate and validate all 3 rulebook CSVs into ../contracts/
make rulebooks

# Or validate a specific edited rulebook CSV
python3 tools/gen_rulebook.py --validate ../contracts/cell_uno-rulebook.csv
```

Before uploading to `https://mdp-station-N.<tailnet>.ts.net/rulebook`:
1. Keep `sequence`, `issuer`, and `signature` columns empty (desk signs them).
2. Add the device allow-list entries (one per line):
   - `usb_serial=/dev/ttyACM0` (hand the flashed UNO to the MDP desk to plug into the station Pi)
   - `ble=AA:BB:CC:DD:EE:FF` (discovered via AI `scan` tool)
   - `wifi=<ESP32_IP>:3333` (printed on 115200 baud serial monitor at boot)
3. Press **Send to the desk** and wait until status shows **signed** (~1 minute).
