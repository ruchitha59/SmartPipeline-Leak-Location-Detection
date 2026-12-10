
/*
 * Smart Pipeline Leak Detection
 * ESP8266 NodeMCU - Outlet Node
 *
 * Pressure sensor : A0
 * Flow sensor     : D5 (GPIO14)
 * Backend         : /api/ingest
 *
 * Existing JSON format and hardware pins preserved.
 */

#include <ESP8266WiFi.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClient.h>
#include <time.h>
#include <sys/time.h>
#include "secrets.h"

// ---------------- PIN CONFIGURATION ----------------

static const int PRESSURE_ADC_PIN = A0;
static const int FLOW_PULSE_PIN = D5;

// ---------------- TIMING ----------------

static const uint32_t SAMPLE_WINDOW_MS = 1000;
static const uint32_t SEND_INTERVAL_MS = 1000;
static const uint32_t WIFI_RETRY_INTERVAL_MS = 5000;

// ---------------- SENSOR VARIABLES ----------------

volatile uint32_t pulseCount = 0;

uint32_t lastWindowMs = 0;
uint32_t lastSendMs = 0;
uint32_t lastWiFiAttemptMs = 0;

float latestFlowHz = 0.0f;
uint32_t latestPressureRaw = 0;
uint64_t latestSampleTimestampMs = 0;

// ---------------- INTERRUPT ----------------

void ICACHE_RAM_ATTR onFlowPulse() {
  ++pulseCount;
}

// ---------------- TIME FUNCTIONS ----------------

bool clockReady() {
  return time(nullptr) > 1700000000;
}

uint64_t currentEpochMs() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);

  return (uint64_t)tv.tv_sec * 1000ULL +
         (uint64_t)tv.tv_usec / 1000ULL;
}

String epochMsString(uint64_t value) {
  String suffix = String((unsigned int)(value % 1000ULL));

  while (suffix.length() < 3) {
    suffix = "0" + suffix;
  }

  return String((unsigned long)(value / 1000ULL)) + suffix;
}

// ---------------- WIFI CONNECTION ----------------

void connectWiFi() {

  if (WiFi.status() == WL_CONNECTED) {
    return;
  }

  uint32_t now = millis();

  if (now - lastWiFiAttemptMs < WIFI_RETRY_INTERVAL_MS) {
    return;
  }

  lastWiFiAttemptMs = now;

  Serial.println("WiFi disconnected. Reconnecting...");

  WiFi.reconnect();
}

// ---------------- SENSOR SAMPLING ----------------

void readSensors(uint32_t now) {

  if (now - lastWindowMs < SAMPLE_WINDOW_MS) {
    return;
  }

  noInterrupts();
  uint32_t count = pulseCount;
  pulseCount = 0;
  interrupts();

  uint32_t elapsed = now - lastWindowMs;

  latestFlowHz = elapsed
      ? (1000.0f * count / elapsed)
      : 0.0f;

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

// ---------------- SEND DATA TO BACKEND ----------------

void sendToBackend(uint32_t now) {

  if (now - lastSendMs < SEND_INTERVAL_MS) {
    return;
  }

  // Schedule the next attempt even if Wi-Fi is disconnected.
  // This prevents the send loop from getting stuck.
  lastSendMs = now;

  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("WiFi unavailable. Skipping HTTP request.");
    return;
  }

  WiFiClient client;
  HTTPClient http;

  http.setTimeout(3000);

  if (!http.begin(client, BACKEND_INGEST_URL)) {
    Serial.println("HTTP begin failed.");
    return;
  }

  http.addHeader("Content-Type", "application/json");

  String body = "{\"node_id\":\"outlet\",\"timestamp_ms\":";

  body += latestSampleTimestampMs
      ? epochMsString(latestSampleTimestampMs)
      : "null";

  body += ",\"clock_synchronized\":";
  body += latestSampleTimestampMs ? "true" : "false";

  body += ",\"pressure_adc_raw\":";
  body += String(latestPressureRaw);

  body += ",\"flow_hz\":";
  body += String(latestFlowHz, 4);

  body += ",\"temperature_c\":null}";

  int status = http.POST(body);

  Serial.printf(
    "ingest HTTP %d, pressure ADC %lu, flow %.3f Hz, clock %s\n",
    status,
    (unsigned long)latestPressureRaw,
    latestFlowHz,
    latestSampleTimestampMs ? "synced" : "unsynced"
  );

  http.end();
}

// ---------------- SETUP ----------------

void setup() {

  Serial.begin(115200);
  delay(100);

  Serial.println();
  Serial.println("Smart Pipeline - ESP8266 Outlet Node");

  pinMode(FLOW_PULSE_PIN, INPUT);

  attachInterrupt(
    digitalPinToInterrupt(FLOW_PULSE_PIN),
    onFlowPulse,
    RISING
  );

  WiFi.mode(WIFI_STA);
  WiFi.persistent(false);
  WiFi.setAutoReconnect(true);

  configTime(0, 0, NTP_SERVER_1, NTP_SERVER_2);

  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  lastWiFiAttemptMs = millis();

  lastWindowMs = millis();
  lastSendMs = millis();

  Serial.println("ESP8266 initialized.");
}

// ---------------- MAIN LOOP ----------------

void loop() {

  uint32_t now = millis();

  // Always acquire sensor data.
  readSensors(now);

  // Maintain Wi-Fi connection.
  connectWiFi();

  // Send readings periodically.
  sendToBackend(now);

  delay(5);
}
