/*
  Safe Cell firmware: conveyor_line — Wi-Fi (TCP 3333), ESP32-S3 DevKitC-1
  Conveyor Drive + Andon Tower + DHT11 Temperature/Humidity over MDP's Wi-Fi
  adapter, with MDP Lease fail-safe (5s default in rulebook) and local
  overheat backup. Converted from the BLE firmware; the device id, commands,
  telemetry and lease protocol are unchanged.

  ---------------- CHANGE THESE ----------------
  DEVICE_ID           Must match device_id in your rulebook (conveyor_line).
                      Letters, digits and _ only (no '.').
  WIFI_SSID           Event Wi-Fi network from the MDP desk.
  WIFI_PASSWORD       Event Wi-Fi password from the MDP desk.
  CONVEYOR_LED_PIN    GPIO 18 -> 220 ohm resistor -> external conveyor LED -> GND
  LED_PIN             38 on ESP32-S3 v1.1 (48 on v1.0) — onboard Andon RGB LED
  DHT_PIN             15 -> DHT11 DATA pin (with VCC 3.3V, GND)
  ----------------------------------------------

  Build: esp32 by Espressif Systems 3.3.13 (NOT 4.0),
         board "ESP32S3 Dev Module", USB-C port labelled UART.
         Libraries: Adafruit NeoPixel, DHT sensor library, Adafruit Unified Sensor.

  Wi-Fi / TCP commands (one line ending in \n):
    get_device_id                      -> DEVICE_ID:conveyor_line
    conveyor_start                     -> GPIO 18 HIGH, Andon Green, ACK
    conveyor_stop                      -> GPIO 18 LOW,  Andon Red (safe state), ACK
    andon_green / andon_yellow / red   -> Andon RGB Green/Yellow/Red, ACK
    set_indicator_color:r,g,b          -> custom RGB (limit test), ACK
    set_indicator_off                  -> RGB off (safe state), ACK
    temp_c / humidity_pct              -> telemetry:<name>:<val> + ACK
    lease_start:<ms>:<max_run>:<safe>  -> arm lease fail-safe, ACK
    lease_renew:<safe>                 -> refresh lease timer, ACK
    lease_end:<safe>                   -> disarm lease cleanly, ACK
  On lease timeout or max_run expiry, board executes <safe> and emits:
    lease_expired:<safe>:no_renewal  or  lease_expired:<safe>:max_run
*/

// ---------------- CHANGE THESE ----------------
static const char *DEVICE_ID = "conveyor_line";
static const char *WIFI_SSID = "REPLACE_WITH_EVENT_SSID";
static const char *WIFI_PASSWORD = "REPLACE_WITH_EVENT_PASSWORD";
#define CONVEYOR_LED_PIN 18
#define LED_PIN 38  // 38 on ESP32-S3 v1.1, 48 on v1.0
#define DHT_PIN 15
#define DHT_TYPE DHT11
#define TELEMETRY_JSON 0  // 0 = MDP docs format: plain text telemetry:<name>:<value>
// ----------------------------------------------

#include <Adafruit_NeoPixel.h>
#include <Arduino.h>
#include <DHT.h>
#include <WiFi.h>

#define MDP_PORT 3333

WiFiServer server(MDP_PORT);
WiFiClient mdp;
String line;

const unsigned long TELEMETRY_EVERY_MS = 2500;
const unsigned long DHT_MIN_SAMPLE_MS = 2200;
const unsigned long DHT_CACHE_MAX_AGE_MS = 8000;
const float OVERHEAT_SHUTOFF_C = 50.0f;

Adafruit_NeoPixel pixels(1, LED_PIN, NEO_GRB + NEO_KHZ800);
DHT dht(DHT_PIN, DHT_TYPE);

bool leaseActive = false;
unsigned long leaseStartedAt = 0;
unsigned long leaseLastRenewAt = 0;
unsigned long leaseDurationMs = 0;
unsigned long leaseMaxRunMs = 0;
String leaseSafeCmd;

unsigned long lastTelemetryAt = 0;
unsigned long lastDhtSampleAt = 0;
unsigned long lastDhtValidAt = 0;
float cachedTempC = NAN;
float cachedHum = NAN;

void sendLine(const String &out) {
  if (mdp && mdp.connected()) {
    mdp.print(out);
    mdp.print("\n");
  }
}

void setIndicator(uint8_t r, uint8_t g, uint8_t b) {
  pixels.setPixelColor(0, pixels.Color(r, g, b));
  pixels.show();
}

void setConveyorRunning(bool running) {
  digitalWrite(CONVEYOR_LED_PIN, running ? HIGH : LOW);
  if (running) {
    setIndicator(0, 120, 0);  // Andon Green = running
  } else {
    setIndicator(120, 0, 0);  // Andon Red = stopped
  }
}

bool isAllowedSafeCommand(const String &cmd) {
  return cmd == "conveyor_stop" || cmd == "set_indicator_off" ||
         cmd == "andon_red";
}

bool executeSafeCommand(const String &cmd) {
  // Every declared safe command must actually stop the conveyor. An LED-only
  // safe command would leave GPIO 18 energised after a lease expiry.
  setConveyorRunning(false);
  if (cmd == "conveyor_stop") return true;
  if (cmd == "andon_red") {
    setIndicator(120, 0, 0);
    return true;
  }
  if (cmd == "set_indicator_off") {
    setIndicator(0, 0, 0);
    return true;
  }
  return false;
}

bool handleLeaseStart(const String &args) {
  int firstColon = args.indexOf(':');
  int secondColon = firstColon > 0 ? args.indexOf(':', firstColon + 1) : -1;
  if (firstColon <= 0 || secondColon <= firstColon + 1) return false;

  long ms = args.substring(0, firstColon).toInt();
  long maxRunMs = args.substring(firstColon + 1, secondColon).toInt();
  String safe = args.substring(secondColon + 1);
  safe.trim();

  if (ms <= 0 || maxRunMs <= 0 || !isAllowedSafeCommand(safe)) return false;

  unsigned long now = millis();
  leaseActive = true;
  leaseStartedAt = now;
  leaseLastRenewAt = now;
  leaseDurationMs = (unsigned long)ms;
  leaseMaxRunMs = (unsigned long)maxRunMs;
  leaseSafeCmd = safe;
  Serial.printf("Lease started: ms=%ld max_run=%ld safe=%s\n", ms, maxRunMs,
                safe.c_str());
  return true;
}

void checkLease() {
  if (!leaseActive) return;

  unsigned long now = millis();
  if (now - leaseStartedAt >= leaseMaxRunMs) {
    String safe = leaseSafeCmd;
    leaseActive = false;
    executeSafeCommand(safe);
    String msg = "lease_expired:" + safe + ":max_run";
    sendLine(msg);
    Serial.println(msg);
  } else if (now - leaseLastRenewAt >= leaseDurationMs) {
    String safe = leaseSafeCmd;
    leaseActive = false;
    executeSafeCommand(safe);
    String msg = "lease_expired:" + safe + ":no_renewal";
    sendLine(msg);
    Serial.println(msg);
  }
}

void sampleDhtIfDue() {
  unsigned long now = millis();
  if (lastDhtSampleAt != 0 && (now - lastDhtSampleAt < DHT_MIN_SAMPLE_MS)) {
    return;
  }
  lastDhtSampleAt = now;

  float t = dht.readTemperature();
  float h = dht.readHumidity();
  if (isnan(t) && isnan(h)) {
    Serial.printf("DHT11 read failed (NaN) on GPIO %d — check VCC/GND/DATA\n",
                  DHT_PIN);
    return;
  }
  if (!isnan(t)) cachedTempC = t;
  if (!isnan(h)) cachedHum = h;
  lastDhtValidAt = now;
}

void sendTelemetry(bool sendTemp, bool sendHum) {
  sampleDhtIfDue();
  if (lastDhtValidAt == 0 ||
      (millis() - lastDhtValidAt > DHT_CACHE_MAX_AGE_MS)) {
    return;
  }

  char buf[96];
  if (sendTemp && isfinite(cachedTempC)) {
#if TELEMETRY_JSON
    snprintf(buf, sizeof(buf),
             "{\"type\":\"telemetry\",\"name\":\"temp_c\",\"value\":%.1f}",
             cachedTempC);
#else
    snprintf(buf, sizeof(buf), "telemetry:temp_c:%.1f", cachedTempC);
#endif
    sendLine(String(buf));
    Serial.println(buf);
    if (cachedTempC >= OVERHEAT_SHUTOFF_C) {
      leaseActive = false;
      setConveyorRunning(false);
      Serial.println("EMERGENCY: Overheat shutoff triggered");
    }
  }
  if (sendHum && isfinite(cachedHum)) {
#if TELEMETRY_JSON
    snprintf(buf, sizeof(buf),
             "{\"type\":\"telemetry\",\"name\":\"humidity_pct\",\"value\":%.1f}",
             cachedHum);
#else
    snprintf(buf, sizeof(buf), "telemetry:humidity_pct:%.1f", cachedHum);
#endif
    sendLine(String(buf));
    Serial.println(buf);
  }
}

void handle(String rx) {
  rx.trim();
  if (!rx.length()) return;
  Serial.printf("MDP RX: %s\n", rx.c_str());

  if (rx == "get_device_id") {
    sendLine(String("DEVICE_ID:") + DEVICE_ID);
    return;
  }

  if (rx.startsWith("lease_start:")) {
    if (!handleLeaseStart(rx.substring(12))) return;
  } else if (rx.startsWith("lease_renew:")) {
    String safe = rx.substring(12);
    safe.trim();
    if (!leaseActive || safe != leaseSafeCmd) return;
    leaseLastRenewAt = millis();
  } else if (rx.startsWith("lease_end:")) {
    String safe = rx.substring(10);
    safe.trim();
    if (!isAllowedSafeCommand(safe)) return;
    if (leaseActive && safe != leaseSafeCmd) return;
    leaseActive = false;
  } else if (rx == "conveyor_start") {
    setConveyorRunning(true);
  } else if (rx == "conveyor_stop") {
    setConveyorRunning(false);
  } else if (rx == "andon_green") {
    setIndicator(0, 120, 0);
  } else if (rx == "andon_yellow") {
    setIndicator(120, 80, 0);
  } else if (rx == "andon_red") {
    setIndicator(120, 0, 0);
  } else if (rx.startsWith("set_indicator_color:")) {
    int r = 0, g = 0, b = 0;
    if (sscanf(rx.c_str(), "set_indicator_color:%d,%d,%d", &r, &g, &b) != 3) {
      return;
    }
    setIndicator(constrain(r, 0, 255), constrain(g, 0, 255),
                 constrain(b, 0, 255));
  } else if (rx == "set_indicator_off") {
    setIndicator(0, 0, 0);
  } else if (rx == "temp_c") {
    sendTelemetry(true, false);
  } else if (rx == "humidity_pct") {
    sendTelemetry(false, true);
  } else {
    return;  // unknown command: no ACK so MDP records it unacknowledged
  }
  sendLine("ACK: " + rx);
}

void connectWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(DEVICE_ID);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.printf("Joining %s", WIFI_SSID);
  while (WiFi.status() != WL_CONNECTED) {
    checkLease();  // Enforce fail-safe even while Wi-Fi is down
    setIndicator(20, 10, 0);
    delay(250);
    checkLease();
    setIndicator(120, 0, 0);
    delay(250);
    Serial.print(".");
  }
  Serial.printf("\nSafe Cell conveyor ready as %s at %s:%d\n", DEVICE_ID,
                WiFi.localIP().toString().c_str(), MDP_PORT);
}

void setup() {
  Serial.begin(115200);
  delay(500);

  pinMode(CONVEYOR_LED_PIN, OUTPUT);
  pixels.begin();
  pixels.setBrightness(50);
  setConveyorRunning(false);  // Boot safe: conveyor OFF, Andon Red

  dht.begin();

  connectWifi();
  server.begin();
}

void loop() {
  checkLease();

  if (WiFi.status() != WL_CONNECTED) {
    connectWifi();
  }

  // One MDP connection at a time; a new connection replaces the old one.
  WiFiClient incoming = server.accept();
  if (incoming) {
    if (mdp) mdp.stop();
    mdp = incoming;
    line = "";
    Serial.printf("MDP connected from %s\n",
                  mdp.remoteIP().toString().c_str());
  }

  while (mdp && mdp.connected() && mdp.available()) {
    char c = mdp.read();
    if (c == '\n') {
      handle(line);
      line = "";
    } else if (c != '\r' && line.length() < 200) {
      line += c;
    }
  }

  unsigned long now = millis();
  if (now - lastTelemetryAt >= TELEMETRY_EVERY_MS) {
    lastTelemetryAt = now;
    sendTelemetry(true, true);
  }

  delay(5);
}
