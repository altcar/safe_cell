#include <Arduino.h>

// GPIO14 matches the ESP32-S3 DevKitC-1 wiring in the Safe Cell firmware.
// Power the unloaded positional servo separately and connect both grounds.
constexpr uint8_t servoPin = 14;
constexpr uint32_t pwmFrequencyHz = 50;
constexpr uint8_t pwmResolutionBits = 14;
constexpr uint32_t pwmPeriodUs = 1000000UL / pwmFrequencyHz;
constexpr uint32_t pwmCounts = 1UL << pwmResolutionBits;
constexpr uint32_t centerPulseUs = 1500;
constexpr uint32_t lowerPulseUs = 1350;
constexpr uint32_t higherPulseUs = 1650;
constexpr unsigned long holdTimeMs = 1000;

bool pwmReady = false;

void writeServoPulse(uint32_t pulseUs) {
  const uint32_t duty = (pulseUs * pwmCounts + pwmPeriodUs / 2) / pwmPeriodUs;
  if (!ledcWrite(servoPin, duty)) {
    Serial.println("Could not update servo PWM");
    return;
  }

  Serial.print("Servo command: ");
  Serial.print(pulseUs);
  Serial.println(" us");
}

void setup() {
  Serial.begin(115200);
  Serial.println("ESP32 servo check started");

  pwmReady = ledcAttach(servoPin, pwmFrequencyHz, pwmResolutionBits);
  if (!pwmReady) {
    Serial.print("Could not initialize servo PWM on GPIO");
    Serial.println(servoPin);
    return;
  }

  writeServoPulse(centerPulseUs);
  delay(holdTimeMs);
}

void loop() {
  if (!pwmReady) {
    delay(holdTimeMs);
    return;
  }

  writeServoPulse(lowerPulseUs);
  delay(holdTimeMs);
  writeServoPulse(higherPulseUs);
  delay(holdTimeMs);
}
