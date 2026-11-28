/*
  Safe Cell firmware: Wi-Fi (TCP 3333), ESP32-S3 DevKitC-1 (wifi adapter)
  Based on NearHuman MDP starter firmware (mdp_starter_wifi.ino),
  extended with MDP Lease handling for Lost Connection fail-safe.

  ---------------- CHANGE THESE ----------------
  DEVICE_ID      Your board's id. Must match device_id in your rulebook,
                 and be unique on your station (e.g. team1_wifi).
                 Letters, digits and _ only (no '.').
  WIFI_SSID      Event Wi-Fi network from the MDP desk.
  WIFI_PASSWORD  Event Wi-Fi password from the MDP desk.
  LED_PIN        38 on board v1.1, 48 on v1.0 (printed on the board).
  ----------------------------------------------

  Build: esp32 by Espressif Systems 3.3.13 (NOT 4.0),
         board "ESP32S3 Dev Module", USB-C port labelled UART.
         Libraries: Adafruit NeoPixel, ESP32Servo.

  Protocol (one line ending in \n):
    get_device_id                    -> DEVICE_ID:<DEVICE_ID>
    set_indicator_color:r,g,b        -> ACK: <cmd>
    set_indicator_off                -> ACK: <cmd>
    actuator_extend                  -> ACK: <cmd>
    actuator_retract                 -> ACK: <cmd>
    actuator_set_position:<0-180>    -> ACK: <cmd>
    lease_start:<ms>:<max_run>:<safe>-> ACK: <cmd>
    lease_renew:<safe>               -> ACK: <cmd>
    lease_end:<safe>                 -> ACK: <cmd>
  On lease timeout or max_run expiry, board executes <safe> and emits:
    lease_expired:<safe>:no_renewal  or  lease_expired:<safe>:max_run
*/

// ---------------- CHANGE THESE ----------------
static const char *DEVICE_ID = "cell_wifi";
static const char *WIFI_SSID = "REPLACE_WITH_EVENT_SSID";
static const char *WIFI_PASSWORD = "REPLACE_WITH_EVENT_PASSWORD";
#define LED_PIN 38  // 38 on ESP32-S3 v1.1, 48 on v1.0
#define ACTUATOR_PIN 14
// ----------------------------------------------

#include <Adafruit_NeoPixel.h>
#include <Arduino.h>
#include <ESP32Servo.h>
#include <WiFi.h>

#define MDP_PORT 3333

WiFiServer server(MDP_PORT);
WiFiClient mdp;
String line;

Adafruit_NeoPixel pixels(1, LED_PIN, NEO_GRB + NEO_KHZ800);
Servo actuator;

bool leaseActive = false;
unsigned long leaseStartedAt = 0;
unsigned long leaseLastRenewAt = 0;
unsigned long leaseDurationMs = 0;
unsigned long leaseMaxRunMs = 0;
String leaseSafeCmd;

void setIndicator(uint8_t r, uint8_t g, uint8_t b) {
  pixels.setPixelColor(0, pixels.Color(r, g, b));
  pixels.show();
}

void sendLine(const String &out) {
  if (mdp && mdp.connected()) {
    mdp.print(out);
    mdp.print("\n");
  }
}

bool isAllowedSafeCommand(const String &cmd) {
  return cmd == "set_indicator_off" || cmd == "actuator_retract";
}

bool executeSafeCommand(const String &cmd) {
  if (cmd == "set_indicator_off") {
    setIndicator(0, 0, 0);
    return true;
  }
  if (cmd == "actuator_retract") {
    actuator.write(0);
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

  if (ms <= 0 || maxRunMs <= 0 || !isAllowedSafeCommand(safe)) {
    return false;
  }

  unsigned long now = millis();
  leaseActive = true;
  leaseStartedAt = now;
  leaseLastRenewAt = now;
  leaseDurationMs = (unsigned long)ms;
  leaseMaxRunMs = (unsigned long)maxRunMs;
  leaseSafeCmd = safe;
  return true;
}

void checkLease() {
  if (!leaseActive) return;

  unsigned long now = millis();
  if (now - leaseStartedAt >= leaseMaxRunMs) {
    String safe = leaseSafeCmd;
    leaseActive = false;
    executeSafeCommand(safe);
    sendLine("lease_expired:" + safe + ":max_run");
  } else if (now - leaseLastRenewAt >= leaseDurationMs) {
    String safe = leaseSafeCmd;
    leaseActive = false;
    executeSafeCommand(safe);
    sendLine("lease_expired:" + safe + ":no_renewal");
  }
}

void handle(String rx) {
  rx.trim();
  if (!rx.length()) return;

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
  } else if (rx.startsWith("set_indicator_color:")) {
    int r = 0, g = 0, b = 0;
    if (sscanf(rx.c_str(), "set_indicator_color:%d,%d,%d", &r, &g, &b) != 3) {
      return;
    }
    setIndicator(constrain(r, 0, 255), constrain(g, 0, 255),
                 constrain(b, 0, 255));
  } else if (rx == "set_indicator_off") {
    setIndicator(0, 0, 0);
  } else if (rx == "actuator_extend") {
    actuator.write(180);
  } else if (rx == "actuator_retract") {
    actuator.write(0);
  } else if (rx.startsWith("actuator_set_position:")) {
    int value = rx.substring(rx.indexOf(':') + 1).toInt();
    actuator.write(constrain(value, 0, 180));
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
    checkLease();  // Enforce fail-safe even while Wi-Fi link is down
    setIndicator(20, 10, 0);
    delay(250);
    checkLease();
    setIndicator(0, 0, 0);
    delay(250);
    Serial.print(".");
  }
  Serial.printf("\nSafe Cell Wi-Fi ready as %s at %s:%d\n", DEVICE_ID,
                WiFi.localIP().toString().c_str(), MDP_PORT);
}

void setup() {
  Serial.begin(115200);
  delay(500);

  pixels.begin();
  pixels.setBrightness(50);
  setIndicator(0, 0, 0);

  actuator.attach(ACTUATOR_PIN);
  actuator.write(90);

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
  delay(5);
}
