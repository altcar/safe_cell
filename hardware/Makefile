UNO_FQBN   := arduino:avr:uno
ESP32_FQBN := esp32:esp32:esp32s3

UNO_PORT   ?= /dev/ttyACM0
ESP32_PORT ?= /dev/ttyUSB0
WIFI_HOST  ?= 192.168.1.50
WIFI_PORT  ?= 3333

.PHONY: help boards build-uno build-conveyor build-wifi build-all \
        flash-uno flash-conveyor flash-wifi monitor-uno monitor-esp32 \
        test-uno test-wifi rulebooks

help:
	@echo "Safe Cell Hardware Targets:"
	@echo "  make boards         - List connected serial boards"
	@echo "  make build-all      - Compile UNO and both Wi-Fi ESP32 sketches"
	@echo "  make build-uno      - Compile firmware/cell_uno ($(UNO_FQBN))"
	@echo "  make build-conveyor - Compile firmware/cell_conveyor_wifi ($(ESP32_FQBN))"
	@echo "  make build-wifi     - Compile firmware/cell_wifi ($(ESP32_FQBN))"
	@echo "  make flash-uno      - Build & upload UNO on $(UNO_PORT)"
	@echo "  make flash-conveyor - Build & upload conveyor ESP32-S3 on $(ESP32_PORT)"
	@echo "  make flash-wifi     - Build & upload actuator ESP32-S3 on $(ESP32_PORT)"
	@echo "  make monitor-uno    - Open picocom on $(UNO_PORT) at 38400 baud"
	@echo "  make monitor-esp32  - Open picocom on $(ESP32_PORT) at 115200 baud"
	@echo "  make test-uno       - Run Python mock MDP serial smoke test"
	@echo "  make test-wifi      - Run Python mock MDP Wi-Fi + lease test"
	@echo "  make rulebooks      - Generate & validate rulebook CSVs in ../contracts"

boards:
	arduino-cli board list

build-uno:
	arduino-cli compile --fqbn $(UNO_FQBN) firmware/cell_uno

build-conveyor:
	arduino-cli compile --fqbn $(ESP32_FQBN) firmware/cell_conveyor_wifi

build-wifi:
	arduino-cli compile --fqbn $(ESP32_FQBN) firmware/cell_wifi

build-all: build-uno build-conveyor build-wifi

flash-uno: build-uno
	arduino-cli upload -p $(UNO_PORT) --fqbn $(UNO_FQBN) firmware/cell_uno

flash-conveyor: build-conveyor
	arduino-cli upload -p $(ESP32_PORT) --fqbn $(ESP32_FQBN) firmware/cell_conveyor_wifi

flash-wifi: build-wifi
	arduino-cli upload -p $(ESP32_PORT) --fqbn $(ESP32_FQBN) firmware/cell_wifi

monitor-uno:
	picocom -b 38400 $(UNO_PORT)

monitor-esp32:
	picocom -b 115200 $(ESP32_PORT)

test-uno:
	python3 tools/mock_mdp_serial.py --port $(UNO_PORT)

test-wifi:
	python3 tools/mock_mdp_wifi.py --host $(WIFI_HOST) --port $(WIFI_PORT) --test-lease

rulebooks:
	python3 tools/gen_rulebook.py --out-dir ../contracts
