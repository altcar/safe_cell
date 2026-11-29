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
