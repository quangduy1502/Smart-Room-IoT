#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <esp_now.h>
#include <esp_idf_version.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <atomic>
#include <Adafruit_NeoPixel.h>
#include <ArduinoJson.h>

#include "config.h"
#include "espnow_protocol.h"
#include "web_page.h"

#if __has_include("secrets.h")
  #include "secrets.h"
#else
  #warning "Khong tim thay include/secrets.h! Dang dung SSID/Password mau trong secrets.example.h."
  #include "secrets.example.h"
#endif

Adafruit_NeoPixel strip(NEOPIXEL_COUNT, NEOPIXEL_PIN, NEO_GRB + NEO_KHZ800);
WebServer server(80);

// Du lieu moi nhat tu Node A
static SensorPacket latestData = {0, 0.0f, 0.0f, false};
struct ReceivedPacket {
    SensorPacket packet;
    uint8_t senderMac[6];
    unsigned long receivedAtMs;
};
static QueueHandle_t rxQueue = nullptr;
static std::atomic<uint32_t> droppedPackets{0};
static constexpr size_t RX_QUEUE_SIZE = 8;
static constexpr unsigned long SENSOR_STALE_MS = 15000;

// Trang thai thiet bi lam mat (Single Source of Truth)
static bool coolingState = false;
static unsigned long lastRxMs = 0;
static bool hasReceivedPacket = false;

// Bo dem nhan lenh USB Serial tu Laptop Gateway
static constexpr size_t MAX_SERIAL_LINE = 512;
static char serialLineBuf[MAX_SERIAL_LINE + 1];
static size_t serialLineLength = 0;
static bool serialLineTooLong = false;

// Cap nhat LED NeoPixel va tuy chon phat event dong bo trang thai
void applyCoolingState(bool newState, bool emitEvent) {
    bool changed = (coolingState != newState);
    coolingState = newState;

    if (coolingState) {
        strip.setPixelColor(0, strip.Color(0, 150, 255)); // Xanh duong sang (Cooling ON)
    } else {
        strip.setPixelColor(0, strip.Color(0, 0, 0));     // Tat LED (Cooling OFF)
    }
    strip.show();

    if (emitEvent && changed) {
        JsonDocument doc;
        doc["type"] = "event";
        doc["event"] = "state_changed";
        doc["cooling_state"] = coolingState;
        serializeJson(doc, Serial);
        Serial.println();
    }
}

void sendTelemetryJson(const SensorPacket &pkt) {
    JsonDocument doc;
    doc["type"] = "telemetry";
    doc["seq"] = pkt.seq;
    doc["temperature"] = roundf(pkt.temperature * 100.0f) / 100.0f;
    doc["humidity"] = roundf(pkt.humidity * 100.0f) / 100.0f;
    doc["cooling_state"] = coolingState;
    serializeJson(doc, Serial);
    Serial.println();
}

void sendAckJson(long requestId, bool ok, const char *errMsg = nullptr) {
    JsonDocument doc;
    doc["type"] = "ack";
    doc["request_id"] = requestId;
    doc["ok"] = ok;
    if (ok) {
        doc["cooling_state"] = coolingState;
    } else if (errMsg != nullptr) {
        doc["error"] = errMsg;
    }
    serializeJson(doc, Serial);
    Serial.println();
}

// ESP-NOW calls this from the Wi-Fi task. Copy and queue without blocking.
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 0, 0)
void onEspNowRecv(const esp_now_recv_info_t *info, const uint8_t *incomingData, int len) {
    const uint8_t *mac = info->src_addr;
#else
void onEspNowRecv(const uint8_t *mac, const uint8_t *incomingData, int len) {
#endif
    if (len != static_cast<int>(sizeof(SensorPacket))) return;

    ReceivedPacket received{};
    memcpy(&received.packet, incomingData, sizeof(received.packet));
    memcpy(received.senderMac, mac, sizeof(received.senderMac));
    received.receivedAtMs = millis();
    if (xQueueSend(rxQueue, &received, 0) != pdPASS) ++droppedPackets;
}

// --- Webserver Handlers (T07) ---
void handleRoot() {
    server.send_P(200, "text/html", INDEX_HTML);
}

void handleApiStatus() {
    JsonDocument doc;
    doc["temperature"] = roundf(latestData.temperature * 100.0f) / 100.0f;
    doc["humidity"] = roundf(latestData.humidity * 100.0f) / 100.0f;
    doc["cooling_state"] = coolingState;
    doc["seq"] = latestData.seq;
    const unsigned long ageMs = hasReceivedPacket ? millis() - lastRxMs : 0;
    doc["sensor_valid"] = hasReceivedPacket && latestData.sensor_valid && ageMs < SENSOR_STALE_MS;
    doc["last_rx_ms"] = ageMs;

    String out;
    serializeJson(doc, out);
    server.sendHeader("Cache-Control", "no-store");
    server.send(200, "application/json", out);
}

void handleApiControl() {
    if (!server.hasArg("plain")) {
        server.send(400, "application/json", "{\"ok\":false,\"error\":\"missing_body\"}");
        return;
    }

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, server.arg("plain"));
    if (err || !doc["state"].is<bool>()) {
        server.send(400, "application/json", "{\"ok\":false,\"error\":\"invalid_json\"}");
        return;
    }

    bool targetState = doc["state"].as<bool>();
    Serial.printf("[DEBUG] [WEB] Nhan lenh doi cooling_state -> %s\n", targetState ? "true" : "false");
    applyCoolingState(targetState, true);

    JsonDocument resp;
    resp["ok"] = true;
    resp["cooling_state"] = coolingState;
    String out;
    serializeJson(resp, out);
    server.send(200, "application/json", out);
}

void initWifiAndEspNow() {
    WiFi.mode(WIFI_AP_STA);
    if (!WiFi.softAP(AP_SSID, AP_PASSWORD, ESPNOW_WIFI_CHANNEL)) {
        Serial.println("[DEBUG] [WIFI] Loi khoi tao SoftAP");
        return;
    }

    Serial.print("[DEBUG] [NODE B] STA MAC Address (Copy sang Node A): ");
    Serial.println(WiFi.macAddress());
    Serial.printf("[DEBUG] [NODE B] SoftAP SSID: %s | IP: %s | Channel: %d\n",
                  AP_SSID, WiFi.softAPIP().toString().c_str(), ESPNOW_WIFI_CHANNEL);

    if (esp_now_init() != ESP_OK) {
        Serial.println("[DEBUG] [ESP-NOW] Loi khoi tao esp_now_init()");
        return;
    }
    rxQueue = xQueueCreate(RX_QUEUE_SIZE, sizeof(ReceivedPacket));
    if (rxQueue == nullptr) {
        Serial.println("[DEBUG] [ESP-NOW] Loi tao hang doi nhan");
        return;
    }
    if (esp_now_register_recv_cb(onEspNowRecv) != ESP_OK) {
        Serial.println("[DEBUG] [ESP-NOW] Loi dang ky callback nhan");
        return;
    }
    Serial.println("[DEBUG] [ESP-NOW] San sang nhan goi tin tu Node A");
}

void processSerialLine(const char *line) {

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, line);
    if (err) {
        Serial.println("[DEBUG] [SERIAL] Bo qua dong khong phai JSON hop le");
        return;
    }

    const char *type = doc["type"] | "";
    if (strcmp(type, "command") != 0) {
        Serial.printf("[DEBUG] [SERIAL] Khong phai command: %s\n", type);
        return;
    }

    if (!doc["request_id"].is<long>() || doc["request_id"].as<long>() < 0) {
        Serial.println("[DEBUG] [SERIAL] Thieu request_id hop le");
        return;
    }
    long requestId = doc["request_id"].as<long>();
    const char *cmd = doc["cmd"] | "";

    if (strcmp(cmd, "set_cooling") == 0 && doc["state"].is<bool>()) {
        bool targetState = doc["state"].as<bool>();
        Serial.printf("[DEBUG] [SERIAL] Thuc thi set_cooling=%s (request_id=%ld)\n",
                      targetState ? "true" : "false", requestId);
        applyCoolingState(targetState, true);
        sendAckJson(requestId, true);
    } else {
        Serial.printf("[DEBUG] [SERIAL] Lenh khong hop le (request_id=%ld)\n", requestId);
        sendAckJson(requestId, false, "invalid_command");
    }
}

void pollSerialCommands() {
    // Limit work per loop so USB input cannot starve HTTP and ESP-NOW.
    for (size_t readCount = 0; readCount < MAX_SERIAL_LINE && Serial.available() > 0; ++readCount) {
        const char c = static_cast<char>(Serial.read());
        if (c == '\n') {
            if (serialLineTooLong) {
                Serial.println("[DEBUG] [SERIAL] Bo qua dong vuot 512 byte");
            } else if (serialLineLength > 0) {
                serialLineBuf[serialLineLength] = '\0';
                processSerialLine(serialLineBuf);
            }
            serialLineLength = 0;
            serialLineTooLong = false;
        } else if (c != '\r' && !serialLineTooLong) {
            if (serialLineLength < MAX_SERIAL_LINE && c != '\0') {
                serialLineBuf[serialLineLength++] = c;
            } else {
                serialLineTooLong = true;
            }
        }
    }
}

void setup() {
    Serial.begin(SERIAL_BAUD);
    delay(1500);
    Serial.println("\n[DEBUG] === KHOI DONG NODE B (CONTROL + WEBSERVER + SERIAL) ===");

    strip.begin();
    strip.setBrightness(60);
    applyCoolingState(false, false);

    initWifiAndEspNow();

    server.on("/", HTTP_GET, handleRoot);
    server.on("/api/status", HTTP_GET, handleApiStatus);
    server.on("/api/control", HTTP_POST, handleApiControl);
    server.begin();
    Serial.println("[DEBUG] [WEB] HTTP Server da khoi dong tai port 80");
}

void loop() {
    server.handleClient();
    pollSerialCommands();

    const uint32_t dropped = droppedPackets.exchange(0);
    if (dropped != 0) {
        Serial.printf("[DEBUG] [ESP-NOW] Hang doi day, bo %lu goi\n", (unsigned long)dropped);
    }

    ReceivedPacket received;
    if (rxQueue != nullptr && xQueueReceive(rxQueue, &received, 0) == pdPASS) {
        const SensorPacket &pkt = received.packet;
        const uint8_t *mac = received.senderMac;
        latestData = pkt;
        lastRxMs = received.receivedAtMs;
        hasReceivedPacket = true;

        Serial.printf("[DEBUG] [ESP-NOW] Nhan tu %02X:%02X:%02X:%02X:%02X:%02X | seq=%lu | valid=%s | T=%.2f | H=%.2f\n",
                      mac[0], mac[1], mac[2], mac[3], mac[4], mac[5],
                      (unsigned long)pkt.seq,
                      pkt.sensor_valid ? "true" : "false",
                      pkt.temperature,
                      pkt.humidity);

        if (pkt.sensor_valid) {
            sendTelemetryJson(pkt);
        }
    }
}
