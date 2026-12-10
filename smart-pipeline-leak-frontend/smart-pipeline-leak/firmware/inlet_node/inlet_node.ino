/* Inlet acquisition node: ESP32 Arduino core.
 * Pressure input requires verified external signal conditioning. Flow GPIO
 * requires a verified 3.3 V-safe pulse interface. Temperature driver is
 * intentionally unconfigured until the actual sensor model is identified.
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <time.h>
#include <sys/time.h>
#include <math.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include "secrets.h"

static const int PRESSURE_ADC_PIN = 34;
static const int FLOW_PULSE_PIN = 27;
static const int TEMP_PIN = 4;

static const uint32_t SAMPLE_WINDOW_MS = 1000;
static const uint32_t SEND_INTERVAL_MS = 1000;

OneWire oneWire(TEMP_PIN);
DallasTemperature temperatureSensor(&oneWire);

volatile uint32_t pulseCount = 0;
uint32_t lastWindowMs = 0, lastSendMs = 0;
uint32_t lastWiFiAttemptMs = 0;

float latestFlowHz = 0.0f;
uint32_t latestPressureRaw = 0;
uint64_t latestSampleTimestampMs = 0;

void IRAM_ATTR onFlowPulse() {
  ++pulseCount;
}

float readVerifiedTemperatureC() {
  temperatureSensor.requestTemperatures();
  float tempC = temperatureSensor.getTempCByIndex(0);

  if (tempC == DEVICE_DISCONNECTED_C || !isfinite(tempC)) {
    return NAN;
  }

  return tempC;
}

bool clockReady() {
  time_t now = time(nullptr);
  return now > 1700000000;
}

uint64_t currentEpochMs() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return (uint64_t)tv.tv_sec * 1000ULL +
         (uint64_t)tv.tv_usec / 1000ULL;
}

String epochMsString(uint64_t value) {
  String suffix = String((unsigned int)(value % 1000ULL));
  while (suffix.length() < 3) suffix = "0" + suffix;
  return String((unsigned long)(value / 1000ULL)) + suffix;
}

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (millis() - lastWiFiAttemptMs < 5000) return;

  lastWiFiAttemptMs = millis();
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

void setup() {
  Serial.begin(115200);

  analogReadResolution(12);

  pinMode(FLOW_PULSE_PIN, INPUT);
  attachInterrupt(digitalPinToInterrupt(FLOW_PULSE_PIN),
                 onFlowPulse, RISING);

  temperatureSensor.begin();

  configTime(0, 0, NTP_SERVER_1, NTP_SERVER_2);

  connectWiFi();

  lastWindowMs = lastSendMs = millis();
}

void loop() {
  const uint32_t now = millis();

  if (now - lastWindowMs >= SAMPLE_WINDOW_MS) {
    noInterrupts();
    uint32_t count = pulseCount;
    pulseCount = 0;
    interrupts();

    const uint32_t elapsed = now - lastWindowMs;
    latestFlowHz = elapsed ?
        (1000.0f * count / elapsed) : 0.0f;

    uint32_t total = 0;

    for (int i = 0; i < 16; i++) {
      total += analogRead(PRESSURE_ADC_PIN);
      delayMicroseconds(250);
    }

    latestPressureRaw = total / 16;

    latestSampleTimestampMs =
        clockReady() ? currentEpochMs() : 0;

    lastWindowMs = now;
  }

  connectWiFi();

  if (now - lastSendMs >= SEND_INTERVAL_MS &&
      WiFi.status() == WL_CONNECTED) {

    HTTPClient http;
    http.begin(BACKEND_INGEST_URL);
    http.addHeader("Content-Type", "application/json");

    const float tempC = readVerifiedTemperatureC();

    String body = "{\"node_id\":\"inlet\",\"timestamp_ms\":";
    body += latestSampleTimestampMs ?
        epochMsString(latestSampleTimestampMs) : "null";

    body += ",\"clock_synchronized\":";
    body += latestSampleTimestampMs ? "true" : "false";

    body += ",\"pressure_adc_raw\":";
    body += String(latestPressureRaw);

    body += ",\"flow_hz\":";
    body += String(latestFlowHz, 4);

    body += ",\"temperature_c\":";
    body += isfinite(tempC) ? String(tempC, 3) : "null";

    body += "}";

    const int status = http.POST(body);

    Serial.printf(
      "ingest HTTP %d, pressure ADC %lu, flow %.3f Hz, temperature %.2f C, clock %s\n",
      status,
      (unsigned long)latestPressureRaw,
      latestFlowHz,
      tempC,
      latestSampleTimestampMs ? "synced" : "unsynced"
    );

    http.end();
    lastSendMs = now;
  }

  delay(5);
}
