/*
  Safe Cell firmware: Arduino UNO over USB serial (usb_serial adapter)
  Based on NearHuman MDP starter firmware (mdp_starter_uno.ino).

  ---------------- CHANGE THESE ----------------
  DEVICE_ID   Your board's id. Must match device_id in your rulebook,
              and be unique on your station (e.g. team1_uno).
              Letters, digits and _ only (no '.').
  ----------------------------------------------

  Wiring (starter kit):
    LED        pin 7 -> 220 ohm resistor -> LED -> GND (mirrored on pin 13)
    Buzzer     pin 6 -> buzzer + ; buzzer - -> GND
    Servo      signal pin 9, red 5V, brown/black GND
    Button     pin 2 -> E-stop/zone button -> GND (internal pull-up)
    Distance   HC-SR04: VCC 5V, GND, TRIG pin 11, ECHO pin 12

  Link: USB serial at 38400 baud. Every message, both ways, is one line
  ending in \n:
    get_device_id      replies DEVICE_ID:<DEVICE_ID>
    led_on             LED on
    led_off            LED off (safe state)
    buzzer_beep:<ms>   beeps for ms milliseconds (firmware cap 5000 ms)
    servo_set:<0-180>  moves servo to angle
    distance_cm        replies telemetry:distance_cm:<value>
  Replies "ACK: <command>" only after acting. Unknown commands get no reply.

  Unsolicited output:
    DEVICE_ID:<id>                                  once on startup
    telemetry:distance_cm:<value>                   every 1000 ms
    {"type":"event","event":"button","value":1|0,"seq":N}  on press/release
*/

// ---------------- CHANGE THESE ----------------
static const char DEVICE_ID[] = "cell_uno";
const int LED_PIN = 7;
const int BUZZER_PIN = 6;
const int SERVO_PIN = 9;
const int BUTTON_PIN = 2;
const int TRIG_PIN = 11;
const int ECHO_PIN = 12;
// ----------------------------------------------

#include <EEPROM.h>
#include <Servo.h>

const unsigned long BAUD = 38400;
const unsigned long TELEMETRY_EVERY_MS = 1000;
const unsigned long MAX_BEEP_MS = 5000;

Servo servo;
char line[64];
byte lineLen = 0;
unsigned long seq = 0;
unsigned long lastTelemetry = 0;
int lastButton = HIGH;
unsigned long lastButtonChange = 0;

void setLed(bool on) {
  digitalWrite(LED_PIN, on ? HIGH : LOW);
  digitalWrite(LED_BUILTIN, on ? HIGH : LOW);
}

long readDistanceCm() {
  digitalWrite(TRIG_PIN, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);
  unsigned long echo = pulseIn(ECHO_PIN, HIGH, 30000UL);  // ~5 m max
  return echo ? (long)(echo / 58UL) : 0;
}

void sendDistance() {
  Serial.print(F("telemetry:distance_cm:"));
  Serial.println(readDistanceCm());
}

void ack(const char *command) {
  Serial.print(F("ACK: "));
  Serial.println(command);
}

// Parses integer after "name:"; returns false if missing or malformed.
bool argument(const char *command, const char *name, long &value) {
  size_t n = strlen(name);
  if (strncmp(command, name, n) != 0 || command[n] != ':') return false;
  char *end;
  value = strtol(command + n + 1, &end, 10);
  return end != command + n + 1 && *end == '\0';
}

void handle(const char *command) {
  long value;
  if (strcmp(command, "get_device_id") == 0) {
    Serial.print(F("DEVICE_ID:"));
    Serial.println(DEVICE_ID);
    return;
  }
  if (strcmp(command, "led_on") == 0) {
    setLed(true);
  } else if (strcmp(command, "led_off") == 0) {
    setLed(false);
  } else if (argument(command, "buzzer_beep", value) && value >= 0) {
    tone(BUZZER_PIN, 1000, (unsigned long)min(value, (long)MAX_BEEP_MS));
  } else if (argument(command, "servo_set", value) && value >= 0 &&
             value <= 180) {
    servo.write((int)value);
  } else if (strcmp(command, "distance_cm") == 0) {
    sendDistance();
  } else {
    return;  // unknown command: no ACK so MDP records it unacknowledged
  }
  ack(command);
}

void sendButtonEvent(int value) {
  seq++;
  Serial.print(F("{\"type\":\"event\",\"event\":\"button\",\"value\":"));
  Serial.print(value);
  Serial.print(F(",\"seq\":"));
  Serial.print(seq);
  Serial.println(F("}"));
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  pinMode(LED_BUILTIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);
  setLed(false);
  servo.attach(SERVO_PIN);
  servo.write(90);

  // Persist boot counter in EEPROM so seq stays strictly increasing across resets.
  unsigned long boots = 0;
  EEPROM.get(0, boots);
  if (boots == 0xFFFFFFFFUL) boots = 0;
  boots++;
  EEPROM.put(0, boots);
  seq = boots * 100000UL;

  Serial.begin(BAUD);
  delay(100);
  Serial.print(F("DEVICE_ID:"));
  Serial.println(DEVICE_ID);
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      line[lineLen] = '\0';
      if (lineLen) handle(line);
      lineLen = 0;
    } else if (c != '\r' && lineLen < sizeof(line) - 1) {
      line[lineLen++] = c;
    }
  }

  int button = digitalRead(BUTTON_PIN);
  if (button != lastButton && millis() - lastButtonChange > 30) {
    lastButtonChange = millis();
    lastButton = button;
    sendButtonEvent(button == LOW ? 1 : 0);
  }

  if (millis() - lastTelemetry >= TELEMETRY_EVERY_MS) {
    lastTelemetry = millis();
    sendDistance();
  }
}
