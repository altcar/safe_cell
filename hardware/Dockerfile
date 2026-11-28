FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
ENV ARDUINO_DIRECTORIES_DATA=/opt/arduino/data
ENV ARDUINO_DIRECTORIES_DOWNLOADS=/opt/arduino/downloads
ENV ARDUINO_DIRECTORIES_USER=/opt/arduino/user

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    make \
    jq \
    picocom \
    netcat-openbsd \
    python3 \
    python3-pip \
    python3-serial \
    usbutils \
    && rm -rf /var/lib/apt/lists/*

# Install arduino-cli into /usr/local/bin
RUN curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh \
    | BINDIR=/usr/local/bin sh

# Pin esp32:esp32@3.3.13 — DO NOT upgrade to 4.0.x because it breaks BLEDevice/BLEServer in MDP starter firmware.
RUN arduino-cli config init \
    && arduino-cli config add board_manager.additional_urls \
       https://espressif.github.io/arduino-esp32/package_esp32_index.json \
    && arduino-cli core update-index \
    && arduino-cli core install arduino:avr \
    && arduino-cli core install esp32:esp32@3.3.13

# Libraries required by MDP UNO & ESP32-S3 firmware
RUN arduino-cli lib install "Servo" "LiquidCrystal" "Adafruit NeoPixel" "ESP32Servo" "DHT sensor library" "Adafruit Unified Sensor"

WORKDIR /workspace/hardware
CMD ["bash"]
