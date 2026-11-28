#include <Arduino.h>
#include <DHT.h>

// Connect the sensor's DATA pin to GPIO4 and its GND to ESP32 GND.
constexpr uint8_t dhtPin = 4;
constexpr unsigned long sampleIntervalMs = 2000;

DHT dht(dhtPin, DHT11);

void setup() {
  Serial.begin(115200);
  dht.begin();
  Serial.print("DHT11 check started on GPIO");
  Serial.println(dhtPin);
}

void loop() {
  delay(sampleIntervalMs);

  const float humidity = dht.readHumidity();
  const float temperature = dht.readTemperature();
  if (isnan(humidity) || isnan(temperature)) {
    Serial.println("DHT11 read failed. Check power, ground, and DATA wiring.");
    return;
  }

  Serial.printf("Temperature: %.1f C | Humidity: %.1f %%\n", temperature, humidity);
}
