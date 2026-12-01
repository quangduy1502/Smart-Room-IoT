#include <Arduino.h>
#include <atomic>
#include <esp_idf_version.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <ModbusMaster.h>

#include "config.h"
#include "espnow_protocol.h"

#if __has_include("secrets.h")
  #include "secrets.h"
#else
  #warning "Khong tim thay include/secrets.h! Dang dung MAC mau trong secrets.example.h."
  #include "secrets.example.h"
#endif

HardwareSerial RS485Serial(1);
ModbusMaster modbusNode;

static uint32_t packetSeq = 0;
static std::atomic<uint32_t> espNowOkCount{0};
static std::atomic<uint32_t> espNowFailCount{0};
static bool espNowReady = false;
static uint32_t modbusOkCount = 0;
static uint32_t modbusErrCount = 0;
static unsigned long lastSendMs = 0;

// Dieukhien chan DE/RE neu dung module RS485 khong tu dong chuyen huong
void preTransmission() {
    if (RS485_DE_RE_PIN >= 0) {
        digitalWrite(RS485_DE_RE_PIN, HIGH);
        delayMicroseconds(50);
    }
}

void postTransmission() {
    if (RS485_DE_RE_PIN >= 0) {
        delayMicroseconds(50);
        digitalWrite(RS485_DE_RE_PIN, LOW);
    }
}

// ESP-IDF 5.5 changed the send callback, independently of the receive callback.
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 5, 0)
void onEspNowSent(const esp_now_send_info_t *, esp_now_send_status_t status) {
#else
void onEspNowSent(const uint8_t *, esp_now_send_status_t status) {
#endif
    if (status == ESP_NOW_SEND_SUCCESS) {
        ++espNowOkCount;
    } else {
        ++espNowFailCount;
    }
}

bool initEspNow() {
    WiFi.mode(WIFI_STA);
    WiFi.disconnect();
    esp_err_t channelError = esp_wifi_set_channel(ESPNOW_WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
    if (channelError != ESP_OK) {
        Serial.printf("[DEBUG] [ESP-NOW] Loi dat kenh: %s\n", esp_err_to_name(channelError));
        return false;
    }

    Serial.print("[DEBUG] [NODE A] STA MAC Address: ");
    Serial.println(WiFi.macAddress());
    Serial.printf("[DEBUG] [NODE A] Wi-Fi Channel: %d\n", ESPNOW_WIFI_CHANNEL);

    if (esp_now_init() != ESP_OK) {
        Serial.println("[DEBUG] [ESP-NOW] Loi khoi tao esp_now_init()");
        return false;
    }

    if (esp_now_register_send_cb(onEspNowSent) != ESP_OK) {
        Serial.println("[DEBUG] [ESP-NOW] Loi dang ky callback gui");
        return false;
    }

    esp_now_peer_info_t peerInfo = {};
    memcpy(peerInfo.peer_addr, NODE_B_MAC_ADDR, 6);
    peerInfo.channel = ESPNOW_WIFI_CHANNEL;
    peerInfo.encrypt = false;

    if (esp_now_add_peer(&peerInfo) != ESP_OK) {
        Serial.println("[DEBUG] [ESP-NOW] Loi them peer Node B");
        return false;
    }

    Serial.printf("[DEBUG] [ESP-NOW] Da them Node B MAC: %02X:%02X:%02X:%02X:%02X:%02X\n",
                  NODE_B_MAC_ADDR[0], NODE_B_MAC_ADDR[1], NODE_B_MAC_ADDR[2],
                  NODE_B_MAC_ADDR[3], NODE_B_MAC_ADDR[4], NODE_B_MAC_ADDR[5]);
    return true;
}

bool readModbusSensor(float &tempOut, float &humiOut) {
#if USE_MOCK_SENSOR
    // CHI DUNG DE TEST ESP-NOW KHI CHUA CO CAM BIEN THAT
    tempOut = 27.5f + (random(-20, 60) / 10.0f);
    humiOut = 62.0f + (random(-50, 50) / 10.0f);
    Serial.printf("[DEBUG] [MOCK] Temp=%.1f C, Humi=%.1f %% (KHONG DUNG CHO T02!)\n",
                  tempOut, humiOut);
    return true;
#else
    uint8_t resTemp;
    uint8_t resHumi;

    // Doc thanh ghi nhiet do
    if (MODBUS_FUNC_INPUT) {
        resTemp = modbusNode.readInputRegisters(REG_ADDR_TEMP, 1);
    } else {
        resTemp = modbusNode.readHoldingRegisters(REG_ADDR_TEMP, 1);
    }

    if (resTemp != modbusNode.ku8MBSuccess) {
        modbusErrCount++;
        Serial.printf("[DEBUG] [MODBUS] Loi doc nhiet do: 0x%02X (OK=%lu, ERR=%lu)\n",
                      resTemp, (unsigned long)modbusOkCount, (unsigned long)modbusErrCount);
        return false;
    }
    int16_t rawTemp = (int16_t)modbusNode.getResponseBuffer(0);
    tempOut = rawTemp / REG_SCALE_TEMP;
    delay(20);

    // Doc thanh ghi do am
    if (MODBUS_FUNC_INPUT) {
        resHumi = modbusNode.readInputRegisters(REG_ADDR_HUMI, 1);
    } else {
        resHumi = modbusNode.readHoldingRegisters(REG_ADDR_HUMI, 1);
    }

    if (resHumi != modbusNode.ku8MBSuccess) {
        modbusErrCount++;
        Serial.printf("[DEBUG] [MODBUS] Loi doc do am: 0x%02X (OK=%lu, ERR=%lu)\n",
                      resHumi, (unsigned long)modbusOkCount, (unsigned long)modbusErrCount);
        return false;
    }
    uint16_t rawHumi = modbusNode.getResponseBuffer(0);
    humiOut = rawHumi / REG_SCALE_HUMI;

    modbusOkCount++;
    Serial.println("----------------------------------------");
    Serial.printf("[DEBUG] [MODBUS] Doc OK #%lu\n", (unsigned long)modbusOkCount);
    Serial.printf("Temp = %.2f C\n", tempOut);
    Serial.printf("Humi = %.2f %%RH\n", humiOut);
    Serial.printf("ERR  = %lu\n", (unsigned long)modbusErrCount);
    Serial.println("----------------------------------------");
    return true;
#endif
}

void setup() {
    Serial.begin(115200);
    delay(1500);
    Serial.println("\n[DEBUG] === KHOI DONG NODE A (SENSOR + ESP-NOW) ===");

    if (RS485_DE_RE_PIN >= 0) {
        pinMode(RS485_DE_RE_PIN, OUTPUT);
        digitalWrite(RS485_DE_RE_PIN, LOW);
    }

    RS485Serial.begin(MODBUS_BAUDRATE, MODBUS_UART_FORMAT, RS485_RX_PIN, RS485_TX_PIN);
    modbusNode.begin(MODBUS_SLAVE_ID, RS485Serial);
    modbusNode.preTransmission(preTransmission);
    modbusNode.postTransmission(postTransmission);

    Serial.printf("[DEBUG] [MODBUS] UART1 RX=%d, TX=%d, DE/RE=%d, Baud=%d, SlaveID=%d\n",
                  RS485_RX_PIN, RS485_TX_PIN, RS485_DE_RE_PIN, MODBUS_BAUDRATE, MODBUS_SLAVE_ID);

    espNowReady = initEspNow();
    if (!espNowReady) {
        Serial.println("[DEBUG] [NODE A] Van doc Modbus khi ESP-NOW chua san sang");
    }
    lastSendMs = millis() - TELEMETRY_INTERVAL_MS; // Gui ngay lan dau
}

void loop() {
    unsigned long now = millis();
    if (now - lastSendMs >= TELEMETRY_INTERVAL_MS) {
        lastSendMs = now;

        float temp = 0.0f;
        float humi = 0.0f;
        bool valid = readModbusSensor(temp, humi);

        if (!espNowReady) return;

        packetSeq++;
        SensorPacket pkt = {};
        pkt.seq = packetSeq;
        pkt.temperature = temp;
        pkt.humidity = humi;
        pkt.sensor_valid = valid;

        esp_err_t err = esp_now_send(NODE_B_MAC_ADDR, (uint8_t *)&pkt, sizeof(pkt));
        Serial.printf("[DEBUG] [NODE A] Gui seq=%lu | valid=%s | T=%.2f | H=%.2f | esp_now_send=%s | radio_ok=%lu | radio_fail=%lu\n",
                      (unsigned long)pkt.seq,
                      pkt.sensor_valid ? "true" : "false",
                      pkt.temperature,
                      pkt.humidity,
                      esp_err_to_name(err),
                      (unsigned long)espNowOkCount.load(),
                      (unsigned long)espNowFailCount.load());
    }
}
