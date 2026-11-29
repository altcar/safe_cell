/*
  Safe Cell firmware: press_cell — Arduino UNO over USB serial (usb_serial adapter)
  Press Station controller with light curtain, guard door switch, E-stop, alarm,
  running LED, and optional 1602 LCD status display.

  ---------------- CHANGE THESE ----------------
  DEVICE_ID           Must match device_id in your rulebook (press_cell).
  USE_LCD             1 enables LiquidCrystal on pins 4,5,8,10,13,A0 (safe even
                      when no LCD is wired). Set 0 to disable and mirror pin 7
                      onto LED_BUILTIN (pin 13).
  GUARD_CLOSED_LEVEL  LOW (closed pulls pin 3 to GND) or HIGH (flip if inverted).
  ----------------------------------------------

  Wiring:
    Servo (Press head)  pin 9  (signal), external 5V + common GND; safe angle = 0
    HC-SR04 Ultrasonic  TRIG pin 11, ECHO pin 12, VCC 5V, GND
    Tilt switch (Guard) pin 3 -> tilt switch -> GND (INPUT_PULLUP)
    Button (E-Stop)     pin 2 -> button -> GND (INPUT_PULLUP, LOW = pressed)
    Buzzer (Alarm)      pin 6 -> buzzer + ; buzzer - -> GND
    Red LED (Run lamp)  pin 7 -> 220 ohm resistor -> LED -> GND
    LCD 1602 (optional) RS=4, EN=5, D4=8, D5=10, D6=13, D7=A0,
                        RW -> GND, VO -> potentiometer wiper (contrast)

  Link: USB serial at 38400 baud, one \n-terminated line per message:
    get_device_id      -> DEVICE_ID:press_cell
    press_set:<0-180>  -> moves press servo, ACK: <cmd>
    press_retract      -> moves press servo to 0, ACK: <cmd>
    press_stop         -> servo 0, LED off, buzzer off, LCD "STOP: MDP HALT", ACK
    run_led_on/off     -> red LED on pin 7, ACK: <cmd>
    alarm_beep:<ms>    -> buzzer beep (firmware cap 5000 ms), ACK: <cmd>
    lcd_status:<0-5>   -> set LCD status code (0..5), ACK: <cmd>
    distance_cm        -> JSON {"type":"telemetry","name":"distance_cm","value":<val>}
                          (or telemetry:distance_cm:<val> if TELEMETRY_JSON=0) + ACK: distance_cm
    guard_closed       -> JSON {"type":"telemetry","name":"guard_closed","value":<1|0>}
                          (or telemetry:guard_closed:<1|0> if TELEMETRY_JSON=0) + ACK: guard_closed
*/

// ---------------- CHANGE THESE ----------------
static const char DEVICE_ID[] = "press_cell";
#define USE_LCD 1
#define GUARD_CLOSED_LEVEL LOW
#define TELEMETRY_JSON 0  // 0 = MDP docs format: plain text telemetry:<name>:<value> (only EVENTS are JSON). 1 = JSON telemetry: NOT documented as accepted by MDP, readings timed out on the station

const int BUTTON_PIN = 2;
const int TILT_PIN = 3;
const int BUZZER_PIN = 6;
const int LED_PIN = 7;
const int SERVO_PIN = 9;
const int TRIG_PIN = 11;
const int ECHO_PIN = 12;

#if USE_LCD
#include <LiquidCrystal.h>
const int LCD_RS = 4;
const int LCD_EN = 5;
const int LCD_D4 = 8;
const int LCD_D5 = 10;
const int LCD_D6 = 13;
const int LCD_D7 = A0;
LiquidCrystal lcd(LCD_RS, LCD_EN, LCD_D4, LCD_D5, LCD_D6, LCD_D7);
#endif
// ----------------------------------------------

#include <EEPROM.h>
#include <Servo.h>
#include <stdio.h>
#include <string.h>

const unsigned long BAUD = 38400;
const unsigned long TELEMETRY_EVERY_MS = 1000;
const unsigned long MAX_BEEP_MS = 5000;
const unsigned long BUTTON_DEBOUNCE_MS = 50;
const unsigned long TILT_DEBOUNCE_MS = 200;

Servo servo;
char line[64];
byte lineLen = 0;
unsigned long seq = 0;
unsigned long lastTelemetry = 0;

int rawButton = HIGH;
int stableButton = HIGH;
unsigned long lastButtonBounce = 0;
int rawTilt = HIGH;
int stableTilt = HIGH;
unsigned long lastTiltBounce = 0;

int pressAngle = 0;
bool runLedOn = false;
long lastDistanceCm = 0;
bool lastGuardClosed = true;
byte lcdCode = 0;  // 0=READY, 1=RUNNING, 2=ZONE, 3=GUARD, 4=E-STOP, 5=MDP HALT

#if USE_LCD
const unsigned long LCD_RESYNC_DELAY_MS = 300;
char prevRow0[17] = "";
char prevRow1[17] = "";
bool lcdResyncPending = false;
unsigned long lcdResyncStart = 0;
#endif

void setRunLed(bool on) {
  runLedOn = on;
  digitalWrite(LED_PIN, on ? HIGH : LOW);
#if !USE_LCD
  digitalWrite(LED_BUILTIN, on ? HIGH : LOW);
#endif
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

void sendTelemetryInt(const char *name, long value) {
#if TELEMETRY_JSON
  Serial.print(F("{\"type\":\"telemetry\",\"name\":\""));
  Serial.print(name);
  Serial.print(F("\",\"value\":"));
  Serial.print(value);
  Serial.println(F("}"));
#else
  Serial.print(F("telemetry:"));
  Serial.print(name);
  Serial.print(':');
  Serial.println(value);
#endif
}

void sendDistance() {
  lastDistanceCm = readDistanceCm();
  sendTelemetryInt("distance_cm", lastDistanceCm);
}

void sendGuardClosed() {
  lastGuardClosed = (stableTilt == GUARD_CLOSED_LEVEL);
  sendTelemetryInt("guard_closed", lastGuardClosed ? 1 : 0);
}

void sendJsonEvent(const char *eventName, int value) {
  seq++;
  Serial.print(F("{\"type\":\"event\",\"event\":\""));
  Serial.print(eventName);
  Serial.print(F("\",\"value\":"));
  Serial.print(value);
  Serial.print(F(",\"seq\":"));
  Serial.print(seq);
  Serial.println(F("}"));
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

#if USE_LCD
void formatPadded16(char *out, const char *text) {
  byte i = 0;
  while (i < 16 && text[i] != '\0') {
    out[i] = text[i];
    i++;
  }
  while (i < 16) {
    out[i++] = ' ';
  }
  out[16] = '\0';
}

const char *resolveLcdBanner() {
  if (stableButton == LOW) return "STOP: E-STOP";
  if (!lastGuardClosed) return "STOP: GUARD OPEN";
  switch (lcdCode) {
    case 2:
      return "STOP: ZONE<=50cm";
    case 3:
      return "STOP: GUARD OPEN";
    case 4:
      return "STOP: E-STOP";
    case 5:
      return "STOP: MDP HALT";
    default:
      break;
  }
  if (lastDistanceCm > 0 && lastDistanceCm <= 50) return "WARN: ZONE<=50cm";
  if (pressAngle > 0 || runLedOn || lcdCode == 1) return "RUNNING";
  return "IDLE / SAFE";
}

void updateLcd() {
  char row0[17];
  char row1[17];
  char raw1[24];

  formatPadded16(row0, resolveLcdBanner());

  const char *guardStr = lastGuardClosed ? "CL" : "OP";
  if (lastDistanceCm <= 0) {
    snprintf(raw1, sizeof(raw1), "D:--- G:%s P:%03d", guardStr, pressAngle);
  } else {
    long d = lastDistanceCm > 999 ? 999 : lastDistanceCm;
    snprintf(raw1, sizeof(raw1), "D:%3ld G:%s P:%03d", d, guardStr, pressAngle);
  }
  formatPadded16(row1, raw1);

  if (strcmp(row0, prevRow0) != 0) {
    lcd.setCursor(0, 0);
    lcd.print(row0);
    strcpy(prevRow0, row0);
  }
  if (strcmp(row1, prevRow1) != 0) {
    lcd.setCursor(0, 1);
    lcd.print(row1);
    strcpy(prevRow1, row1);
  }
}

void scheduleLcdResync(unsigned long now) {
  lcdResyncPending = true;
  lcdResyncStart = now;
}

void reinitLcd() {
  lcd.begin(16, 2);
  prevRow0[0] = '\0';
  prevRow1[0] = '\0';
  updateLcd();
}
#else
void updateLcd() {}
void scheduleLcdResync(unsigned long) {}
void reinitLcd() {}
#endif

void movePressSafeStop(byte stopCode) {
  if (pressAngle != 0) {
    pressAngle = 0;
    servo.write(0);
  }
  setRunLed(false);
  noTone(BUZZER_PIN);
  lcdCode = stopCode;
  updateLcd();
  scheduleLcdResync(millis());
}

void handle(const char *command) {
  long value;
  if (strcmp(command, "get_device_id") == 0) {
    Serial.print(F("DEVICE_ID:"));
    Serial.println(DEVICE_ID);
    return;
  }

  if (argument(command, "press_set", value) && value >= 0 && value <= 180) {
    if (pressAngle != (int)value) {
      pressAngle = (int)value;
      servo.write(pressAngle);
      scheduleLcdResync(millis());
    }
    if (lcdCode >= 2) lcdCode = (pressAngle > 0 || runLedOn) ? 1 : 0;
    updateLcd();
  } else if (strcmp(command, "press_retract") == 0) {
    if (pressAngle != 0) {
      pressAngle = 0;
      servo.write(0);
      scheduleLcdResync(millis());
    }
    if (!runLedOn && lcdCode == 1) lcdCode = 0;
    updateLcd();
  } else if (strcmp(command, "press_stop") == 0) {
    movePressSafeStop(5);
  } else if (strcmp(command, "run_led_on") == 0) {
    setRunLed(true);
    if (lcdCode >= 2) lcdCode = 1;
    updateLcd();
  } else if (strcmp(command, "run_led_off") == 0) {
    setRunLed(false);
    if (pressAngle == 0 && lcdCode == 1) lcdCode = 0;
    updateLcd();
  } else if (argument(command, "alarm_beep", value) && value >= 0) {
    if (value == 0) {
      noTone(BUZZER_PIN);
    } else {
      tone(BUZZER_PIN, 1000, (unsigned long)min(value, (long)MAX_BEEP_MS));
    }
  } else if (argument(command, "lcd_status", value) && value >= 0 &&
             value <= 5) {
    lcdCode = (byte)value;
    if (lcdCode == 0) {
      reinitLcd();
    } else {
      updateLcd();
    }
  } else if (strcmp(command, "distance_cm") == 0) {
    sendDistance();
    updateLcd();
  } else if (strcmp(command, "guard_closed") == 0) {
    sendGuardClosed();
    updateLcd();
  } else {
    return;  // unknown command: no ACK so MDP records it unacknowledged
  }
  ack(command);
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
#if !USE_LCD
  pinMode(LED_BUILTIN, OUTPUT);
#endif
  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  pinMode(TILT_PIN, INPUT_PULLUP);
  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);

  setRunLed(false);
  servo.attach(SERVO_PIN);
  servo.write(0);  // safe retracted home position
  pressAngle = 0;

  rawButton = stableButton = digitalRead(BUTTON_PIN);
  rawTilt = stableTilt = digitalRead(TILT_PIN);
  lastGuardClosed = (stableTilt == GUARD_CLOSED_LEVEL);

#if USE_LCD
  lcd.begin(16, 2);
  updateLcd();
#endif

  // Persist boot counter in EEPROM so seq increases monotonically across resets.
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

bool debounceSwitch(int pin, int &rawState, int &stableState,
                    unsigned long &lastBounce, unsigned long debounceMs,
                    unsigned long now) {
  int reading = digitalRead(pin);
  if (reading != rawState) {
    rawState = reading;
    lastBounce = now;
  }
  if (rawState != stableState && (now - lastBounce >= debounceMs)) {
    stableState = rawState;
    return true;
  }
  return false;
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

  unsigned long now = millis();

  if (debounceSwitch(BUTTON_PIN, rawButton, stableButton, lastButtonBounce,
                     BUTTON_DEBOUNCE_MS, now)) {
    int pressed = (stableButton == LOW) ? 1 : 0;
    if (pressed) {
      movePressSafeStop(4);
    } else {
      if (lcdCode == 4) lcdCode = 0;
      updateLcd();
      scheduleLcdResync(now);
    }
    sendJsonEvent("estop", pressed);
  }

  if (debounceSwitch(TILT_PIN, rawTilt, stableTilt, lastTiltBounce,
                     TILT_DEBOUNCE_MS, now)) {
    bool closed = (stableTilt == GUARD_CLOSED_LEVEL);
    lastGuardClosed = closed;
    if (!closed) {
      movePressSafeStop(3);
    } else {
      if (lcdCode == 3) lcdCode = 0;
      updateLcd();
      scheduleLcdResync(now);
    }
    sendJsonEvent("guard_door", closed ? 1 : 0);
    sendGuardClosed();
  }

  if (now - lastTelemetry >= TELEMETRY_EVERY_MS) {
    lastTelemetry = now;
    sendDistance();
    sendGuardClosed();
    updateLcd();
  }

#if USE_LCD
  if (lcdResyncPending && (now - lcdResyncStart >= LCD_RESYNC_DELAY_MS)) {
    lcdResyncPending = false;
    reinitLcd();
  }
#endif
}
