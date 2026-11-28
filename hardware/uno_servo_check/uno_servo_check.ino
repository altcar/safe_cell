#include <Servo.h>

// Uno R3: the built-in L LED blinks even with the servo disconnected.
// A positional servo uses D9 for signal and a separate rated power supply.
// Connect the servo ground, supply ground, and Arduino GND together.
constexpr uint8_t servoPin = 9;
constexpr int centerAngle = 90;
constexpr int leftAngle = 70;
constexpr int rightAngle = 110;
constexpr unsigned long holdTimeMs = 1000;

Servo testServo;

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  Serial.begin(9600);
  Serial.println(F("Uno R3 servo check started"));

  testServo.attach(servoPin);
  testServo.write(centerAngle);
  delay(holdTimeMs);
}

void loop() {
  digitalWrite(LED_BUILTIN, HIGH);
  testServo.write(leftAngle);
  delay(holdTimeMs);

  digitalWrite(LED_BUILTIN, LOW);
  testServo.write(rightAngle);
  delay(holdTimeMs);
}
