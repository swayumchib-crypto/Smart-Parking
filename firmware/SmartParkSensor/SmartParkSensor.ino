#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <time.h>
#include "config.h"

constexpr int ECHO_PIN = 2;
constexpr int TRIG_PIN = 4;
constexpr unsigned long READING_INTERVAL_MS = 15000;
constexpr time_t MIN_VALID_TIME = 1735689600;

bool clockSynchronized = false;

float measureDistanceCm() {
  digitalWrite(TRIG_PIN, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);

  const unsigned long duration = pulseIn(ECHO_PIN, HIGH, 30000UL);
  if (duration == 0) return -1.0;

  const float distanceCm = duration * 0.0343f / 2.0f;
  if (distanceCm < 2.0f || distanceCm > 400.0f) return -1.0;
  return distanceCm;
}

void connectToWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("Connecting to Wi-Fi");

  for (int attempt = 0; attempt < 30 && WiFi.status() != WL_CONNECTED; ++attempt) {
    delay(500);
    Serial.print(".");
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("\nWi-Fi connected. ESP32 IP: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("\nWi-Fi connection failed; will retry.");
  }
}

bool synchronizeClock() {
  if (time(nullptr) >= MIN_VALID_TIME) return true;

  configTime(0, 0, "pool.ntp.org", "time.nist.gov");
  Serial.print("Synchronizing clock");
  for (int attempt = 0; attempt < 30; ++attempt) {
    if (time(nullptr) >= MIN_VALID_TIME) {
      Serial.println("\nClock synchronized.");
      return true;
    }
    delay(500);
    Serial.print(".");
  }
  Serial.println("\nClock synchronization failed.");
  return false;
}

void postReading(float distanceCm) {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Reading not sent: Wi-Fi is disconnected.");
    return;
  }

  const String payload =
      String("{\"slotId\":\"") + SLOT_ID +
      "\",\"distanceCm\":" + String(distanceCm, 1) + "}";

  HTTPClient http;
  WiFiClient client;
  WiFiClientSecure secureClient;
  const bool useTls = String(SERVER_URL).startsWith("https://");
  if (useTls) {
    if (!clockSynchronized) {
      clockSynchronized = synchronizeClock();
      if (!clockSynchronized) {
        Serial.println("Reading not sent: system clock unavailable for HTTPS.");
        return;
      }
    }
    secureClient.setCACert(ROOT_CA_CERT);
  }
  const bool started = useTls
      ? http.begin(secureClient, SERVER_URL)
      : http.begin(client, SERVER_URL);
  if (!started) {
    Serial.println("Could not start HTTP connection.");
    return;
  }

  http.addHeader("Content-Type", "application/json");
  http.addHeader("x-device-key", DEVICE_API_KEY);
  const int statusCode = http.POST(payload);
  if (statusCode > 0) {
    Serial.printf("Distance: %.1f cm, HTTP %d\n", distanceCm, statusCode);
  } else {
    Serial.printf("HTTP request failed: %s\n", http.errorToString(statusCode).c_str());
  }
  http.end();
}

void setup() {
  Serial.begin(115200);
  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);
  connectToWiFi();
}

void loop() {
  connectToWiFi();

  const float distanceCm = measureDistanceCm();
  if (distanceCm < 0.0f) {
    Serial.println("No valid distance reading; skipping this report.");
  } else {
    postReading(distanceCm);
  }

  delay(READING_INTERVAL_MS);
}
