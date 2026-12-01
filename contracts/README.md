# Safe Cell Hardware ↔ Software Handoff Contracts

This directory holds the signed-ready MDP rulebook CSV files and the interface contract between the **Hardware** and **Software** teams for the **Safe Cell · Factory Floor** scenario.

All actions for custom Tier 3 boards MUST stay at `risk: "low"` or `"medium"` (MDP refuses `high`/`critical` on Tier 3 hardware with `device_tier_insufficient`), and `device_id` values must match the firmware `DEVICE_ID` exactly (no `.`).

---

## 1. Device Contract Summary

| `device_id` | Adapter | Role in Safe Cell | Firmware Sketch | Commands (`kind: action`) | Safe State (`safe_state: true`) | Telemetry / Events |
| --- | --- | --- | --- | --- | --- | --- |
| `press_cell` | `usb_serial` (`/dev/ttyACM0`, `38400` baud) | Press Station (Servo Press, Light Curtain, Guard Door, E-Stop, Alarm, Run LED, Optional LCD 1602) | `hardware/firmware/cell_uno/cell_uno.ino` | `press_set:{angle}` (`0..120`, medium, `outcome: "human_confirmation"`, rate `2000ms`), `press_retract`, `press_stop`, `run_led_on`, `run_led_off`, `alarm_beep:{ms}` (`0..1000`, rate `2000ms`), `lcd_status:{code}` (`0..5`) | `press_stop` / `press_retract` / `run_led_off` | `telemetry:distance_cm:<int>` & `telemetry:guard_closed:<1\|0>` every 1s;<br>`{"type":"event","event":"estop"\|"guard_door","value":1\|0,"seq":N}` (EEPROM monotonic `seq`) |
| `conveyor_line` | `wifi` (`<IP>:3333`) | Conveyor + Andon Tower + DHT11 (with 5s Lease fail-safe) | `hardware/firmware/cell_conveyor_wifi/cell_conveyor_wifi.ino` | `conveyor_start` (rate `2000ms`, `lease_ms: 5000`, `max_run_s: 30`), `conveyor_stop`, `andon_green`, `andon_yellow`, `andon_red`, `set_indicator_color:{r},{g},{b}` (`magnitude <= 50%`), `set_indicator_off` | `conveyor_stop` / `andon_red` / `set_indicator_off` | `telemetry:temp_c:<float>` & `telemetry:humidity_pct:<float>` every 2.5s;<br>`lease_expired:<safe>:no_renewal` / `:max_run` |
| `cell_wifi` | `wifi` (`<IP>:3333`) | Conveyor Actuator (with Lease fail-safe) | `hardware/firmware/cell_wifi/cell_wifi.ino` | `set_indicator_color:{r},{g},{b}` (`magnitude <= 80%`, rate `2000ms`, `lease_ms: 5000`, `max_run_s: 30`), `set_indicator_off`, `actuator_set_position:{angle}` (`0..120`, medium, `lease_ms: 5000`, `max_run_s: 30`), `actuator_retract` | `set_indicator_off` / `actuator_retract` | `ACK: <cmd>`;<br>`lease_expired:<safe>:no_renewal` / `:max_run` |

> **Tip:** To avoid collisions if sharing a station, add your team prefix via `gen_rulebook.py --prefix teamN` and update `DEVICE_ID` in each `.ino` file to match.

---

## 2. Wiring Quick Reference

### `press_cell` (Arduino UNO · USB)
- **Servo (Press head, requires human approval):** Signal Pin `9`, external `5V` + common `GND` (safe home = `0°`)
- **Light Curtain (`HC-SR04`):** `VCC` → `5V`, `GND` → `GND`, `TRIG` → Pin `11`, `ECHO` → Pin `12`
- **Guard Door Tilt Switch:** Pin `3` → tilt switch → `GND` (`INPUT_PULLUP`, `GUARD_CLOSED_LEVEL = LOW`; flip to `HIGH` if sensor polarity is reversed)
- **Emergency Stop Button (E-Stop):** Pin `2` → button → `GND` (`INPUT_PULLUP`, `LOW` = pressed)
- **Startup Alarm Buzzer:** Pin `6` → `+`, `-` → `GND`
- **Red Running Indicator LED:** Pin `7` → `220 Ω` resistor → LED → `GND` *(Note: `LED_BUILTIN` pin `13` is NOT driven when `USE_LCD == 1` because pin `13` is used for LCD `D6`)*
- **LCD 1602 (Optional, `#define USE_LCD 1`):** `RS=4`, `EN=5`, `D4=8`, `D5=10`, `D6=13`, `D7=A0`, `RW` → `GND`, `VO` → contrast potentiometer wiper (`VDD=5V`, `VSS=GND`)

### `conveyor_line` (ESP32-S3 DevKitC-1 · Wi-Fi, TCP 3333)
- **USB-C Flash Port:** Use the port labelled **`UART`**
- **Conveyor Running LED:** GPIO `18` → `220 Ω` resistor → LED → `GND` (`HIGH` = running, 5s Lease auto-stop)
- **Onboard RGB Andon Tower:** GPIO `38` (`v1.1`, or `48` on `v1.0`) — Green = running, Yellow = starting soon, Red = stopped
- **DHT11 Temperature/Humidity Sensor:** DATA → GPIO `15`, `VCC` → `3.3V`, `GND` → `GND`

### `cell_wifi` (ESP32-S3 DevKitC-1 · Optional Wi-Fi)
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
python3 tools/gen_rulebook.py --validate ../contracts/press_cell-rulebook.csv
```

Before uploading to `https://mdp-station-N.<tailnet>.ts.net/rulebook`:
1. Keep `sequence`, `issuer`, and `signature` columns empty (desk signs them).
2. Add the device allow-list entries (one per line):
   - `usb_serial=/dev/ttyACM0` (hand the flashed UNO to the MDP desk to plug into the station Pi)
   - `wifi=<CONVEYOR_ESP32_IP>:3333` (printed on the 115200 baud serial monitor at boot; `conveyor_line`)
   - `wifi=<ACTUATOR_ESP32_IP>:3333` (printed at boot; `cell_wifi`)
3. Press **Send to the desk** and wait until status shows **signed** (~1 minute).

## Building a rulebook from an AI answer

The console's **Rulebook** tab (`http://127.0.0.1:9300`) turns an AI answer into a rulebook CSV in the shape the station expects (see `MDP-rulebook-guide.md`): one row, 11 columns, signing columns empty. It checks the guide's rules, runs `hardware/tools/gen_rulebook.py`'s validator, and compares the result with the CSVs in this folder, which are the **baseline** the guard uses to decide whether an AI rulebook is the same, stricter or weaker. Changing what counts as safe therefore needs a commit to these files, not an AI prompt. The console never submits anything: paste the CSV on the station's Rulebook page. See `software/README.md`, section 7.
