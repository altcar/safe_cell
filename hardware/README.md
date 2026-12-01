# Safe Cell Hardware Docker Guide

This container pins `arduino-cli`, `arduino:avr`, **`esp32:esp32@3.3.13`**, `Adafruit NeoPixel`, `ESP32Servo`, and local Python MDP test tools. Both ESP32 sketches now use the Wi-Fi adapter (TCP 3333); there is no BLE device on this branch.

---

## 1. Build the Image (All Platforms)

Run from `safe_cell/hardware`:

```bash
cd safe_cell/hardware
docker build -t safe_cell_hw .
```

*(On Apple Silicon Macs, if needed, add `--platform linux/amd64`.)*

---

## 2. Run & Enter the Container (Method 1: Native `docker run`)

### Ubuntu / Linux (Compile + USB Flash + Serial Monitor + Wi-Fi Test)

```bash
cd safe_cell/hardware
docker run -it --name safe_cell_hw \
  --network host \
  --privileged \
  -v "$(pwd)/..":/workspace \
  -v /dev:/dev \
  -w /workspace/hardware \
  safe_cell_hw bash
```

Re-enter the existing container later:

```bash
docker start -ai safe_cell_hw
```

### macOS (Compile + Rulebooks + Wi-Fi Test)

> **Note:** Docker on macOS runs inside a Linux VM and cannot pass through host USB serial devices (`-v /dev:/dev` is unsupported). Use this container on macOS to verify compilation, generate/validate rulebook CSVs, and test `cell_wifi` over TCP. Flash boards either on the Ubuntu laptop or directly on macOS host (`arduino-cli` / Arduino IDE 2 with `esp32@3.3.13`, or lightweight `esptool` + `avrdude`). On Apple Silicon Macs, run `softwareupdate --install-rosetta --agree-to-license` before flashing Arduino UNO.

```bash
cd safe_cell/hardware
docker run -it --name safe_cell_hw \
  -v "$(pwd)/..":/workspace \
  -w /workspace/hardware \
  safe_cell_hw bash
```

Re-enter later with `docker start -ai safe_cell_hw`.

---

## 3. Common `make` Commands Inside the Container

| Command | Description |
| --- | --- |
| `make build-all` | Compile `cell_uno`, `cell_conveyor_wifi`, and `cell_wifi` |
| `make rulebooks` | Generate & validate rulebook CSVs in `../contracts/` |
| `make boards` | List connected USB serial boards (Ubuntu container) |
| `make flash-uno UNO_PORT=/dev/ttyACM0` | Compile & flash Arduino UNO over USB |
| `make flash-conveyor ESP32_PORT=/dev/ttyUSB0` | Compile & flash conveyor Wi-Fi ESP32-S3 (plug into `UART` USB-C port) |
| `make flash-wifi ESP32_PORT=/dev/ttyUSB0` | Compile & flash Wi-Fi ESP32-S3 (set `WIFI_SSID` / `WIFI_PASSWORD` first) |
| `make monitor-uno` / `make monitor-esp32` | Open `picocom` (`38400` / `115200` baud; exit with `Ctrl+A` then `Ctrl+X`) |
| `make test-uno UNO_PORT=/dev/ttyACM0` | Run Python mock MDP serial smoke test |
| `make test-wifi WIFI_HOST=<IP>` | Run Python mock MDP Wi-Fi TCP:3333 + lease expiry test |

---

## 4. Serial probe: is the board slow, or is it sending the wrong format?

`tools/serial_probe.py` times every reply and labels each line (plain `telemetry:`, JSON telemetry, JSON event, `ACK:`). The MDP waits about **5 seconds** for a reading, and the docs show only the plain format `telemetry:<name>:<value>`.

```bash
pip install pyserial        # or run inside the hardware Docker image on Linux
python3 tools/serial_probe.py --port auto                         # use the one board plugged into this computer
python3 tools/serial_probe.py --port /dev/ttyACM0                 # Linux name; on a Mac: /dev/cu.usbmodem1101 (run `ls /dev/cu.*`)
python3 tools/serial_probe.py --port /dev/ttyACM0 --listen 5      # also record unsolicited output for 5 s
```

Run it with the board plugged into **your own computer** (a board plugged into the station cannot be probed from anywhere else) and **not** connected on the station: only one program can hold a serial port, and a second one causes `device reports readiness to read but returned no data (... multiple access on port?)`.

Reading the verdict:

| It prints | Meaning |
| --- | --- |
| `reading arrived as JSON` | The flashed build uses `TELEMETRY_JSON 1`. Flash `TELEMETRY_JSON 0` (plain text). |
| `NO reading arrived ... (an ACK did arrive)` | The board answered but sent no value (for the ESP32: DHT11 returned nothing). Check the sensor wiring. |
| `reading took N s (more than half of the MDP window)` | The board really is slow; look for blocking code before the reply. |
| `OK: readings arrive quickly, in the documented plain-text format` | The board is fine; the problem is on the station side (reconnect the board there). |

After **any** reflash or re-plug, reconnect the board on the station (`disconnect_device`, then `connect_device`) before testing, or the MDP keeps a dead port handle.

---

## 5. Flashing the UNO from an Apple Silicon Mac (no Rosetta needed)

The AVR compiler that ships with `arduino-cli` is an Intel binary ("bad CPU type in executable"). Instead, compile in the Docker toolchain (native on Apple Silicon) and upload with Homebrew's native `avrdude`:

```bash
brew install avrdude
docker build -t safe_cell_hw hardware                                    # once
mkdir -p hardware/.build_uno                                              # inside the repo: Colima/Docker only shares your home folder
docker run --rm -v "$(pwd)":/workspace -w /workspace/hardware safe_cell_hw \
  arduino-cli compile --fqbn arduino:avr:uno --output-dir /workspace/hardware/.build_uno firmware/cell_uno

ls /dev/cu.usbmodem*                                                      # find the board's port
avrdude -p atmega328p -c arduino -P /dev/cu.usbmodem21401 -b 115200 -U flash:r:hardware/.build_uno/backup_before.hex:i   # back up first
avrdude -p atmega328p -c arduino -P /dev/cu.usbmodem21401 -b 115200 -D -U flash:w:hardware/.build_uno/cell_uno.ino.hex:i
python3 hardware/tools/serial_probe.py --port auto                        # expect: OK, plain-text readings
```

Then plug the board back into the station and **reconnect it there** (`disconnect_device`, `connect_device usb_serial /dev/ttyACM0`). `hardware/.build*/` is gitignored.
