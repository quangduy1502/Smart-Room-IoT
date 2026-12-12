# IoT Gateway & Giao diện Local – Phần B (Dương Gia Huy)

Phụ trách cốt lõi (Dương Gia Huy): **T08** (Gateway tập hợp dữ liệu, đẩy CoreIOT, nhận RPC 2 chiều), **T10** (giao diện web trên laptop), kèm giao diện HTML cho web nhúng Node B (**T07**, Thành viên A tích hợp). Mở rộng tích hợp vào Gateway (Bùi Quang Duy): **T09** (AI cục bộ phân tích môi trường & phát hiện bất thường) và **N02** (điều khiển giọng nói tiếng Việt & cảnh báo âm thanh).

```text
Node B ──USB Serial JSON──► serial_bridge.py ──► state_manager.py ──► mqtt_client.py ──MQTT──► CoreIOT
   ▲                              │                     │                    │
   └──── command / chờ ACK ◄──────┴──── main.py: Gateway.set_cooling() ◄─────┴── RPC setCooling
                                                        ▲
                                    app_flask.py (localhost:5000, T10) ──┘
```

## 1. Cấu trúc thư mục

| File | Vai trò |
| :--- | :--- |
| `main.py` | Điểm chạy chính. Lớp `Gateway` nối các khối; `set_cooling()` là **logic điều khiển duy nhất** dùng chung cho RPC CoreIOT và Web local. |
| `state_manager.py` | State Manager: tách riêng dữ liệu **Node A** (temperature, humidity, seq, mất gói, online) và **Node B** (cooling_state, USB online, ACK gần nhất) và **Cloud**. |
| `serial_bridge.py` | Đọc/ghi USB Serial 115200, lọc dòng `[DEBUG]` và dòng rác, gửi command có `request_id`, chờ ACK (2 s), tự kết nối lại khi rút cáp. |
| `mqtt_client.py` | MQTT CoreIOT (paho-mqtt 2.x): publish telemetry/attributes, subscribe RPC, trả `rpc/response/{requestId}`, tự kết nối lại khi mất Internet. |
| `app_flask.py`, `templates/index.html` | Local Dashboard (T10) + khối AI (T09) + điều khiển Giọng nói & Cảnh báo âm thanh (N02). Không dùng CDN → chạy được khi ngắt mạng. |
| `ai_detector.py`, `ai/train_model.py`, `ai/room_ai_model.joblib` | Mô hình AI cục bộ **T09** (`RandomForestClassifier`, Accuracy 98.75%, suy luận ~5.7 ms) phân loại 4 trạng thái (`COMFORTABLE`, `WARM_STUFFY`, `OVERHEAT`, `ANOMALY`). |
| `voice_command.py` | Bộ phân tích lệnh giọng nói tiếng Việt **N02** (`POST /api/voice`) + phản hồi giọng đọc TTS & cảnh báo âm thanh Web Audio API. |
| `config.py`, `.env.example` | Cấu hình + logger theo nguồn. Token chỉ để trong `gateway/.env` (không commit). |
| `simulator/mock_node_b.py` | Giả lập Node B 2 chiều (telemetry, event, ACK, mất gói, mất ACK, kịch bản nóng > 32 °C). |
| `tools/html_to_header.py` | Sinh `firmware/node_b_control/include/web_page.h` từ `firmware/node_b_control/web/index.html`. |
| `tests/test_gateway.py` | 34 test (unit + tích hợp với mock qua `socket://`, gồm cả T09 và N02). |

## 2. Cài đặt

```bash
cd Smart-Room-IoT
python -m venv venv
venv\Scripts\activate            # Windows  (Linux/macOS: source venv/bin/activate)
pip install -r gateway/requirements.txt
copy gateway\.env.example gateway\.env   # rồi điền SERIAL_PORT và COREIOT_ACCESS_TOKEN
```

## 3. Chạy

**Với mạch thật** (xem cổng COM của Node B trong Device Manager):
```bash
python gateway/main.py --port COM5
```

**Với mock (chưa có mạch)** – mở 2 terminal:
```bash
python gateway/simulator/mock_node_b.py                      # terminal 1 (thêm --scenario heat để test T12/T13)
python gateway/main.py --port socket://127.0.0.1:7777        # terminal 2
```
Phím tắt trong terminal mock: `t` = giả lập bấm nút Web ESP32, `h` = bật/tắt kịch bản nóng, `a` = tạm dừng Node A, `q` = thoát.

**Chỉ chạy local (không CoreIOT):** thêm `--no-mqtt`. Mở giao diện tại **http://localhost:5000**.

Tuỳ chọn khác: `--http-host 0.0.0.0` (cho máy khác trong LAN truy cập), `--http-port`, `--log-dir`, `-v` (in cả dòng `[DEBUG]` firmware).

## 4. Giao ước dữ liệu đã cài đặt

| Chiều | Nội dung |
| :--- | :--- |
| Node B → Gateway | `telemetry`, `event: state_changed`, `ack` (đúng README gốc, mục 5). Dòng `[DEBUG]` chỉ ghi log. |
| Gateway → Node B | `{"type":"command","cmd":"set_cooling","state":true,"request_id":N}` – `request_id` tăng dần, chờ ACK tối đa `ACK_TIMEOUT_MS`. |
| Gateway → CoreIOT | `v1/devices/me/telemetry`: `{"temperature","humidity","cooling_state","ai_status","ai_anomaly","ai_confidence","ai_heat_index"}` mỗi gói Node A; khi LED đổi trạng thái chỉ gửi `{"cooling_state"}` (không gửi lại nhiệt độ cũ để RuleChain T12 không đánh giá lại ngưỡng). |
| Gateway → CoreIOT | `v1/devices/me/attributes`: `{"node_a_online","node_b_online","gateway_version"}` khi trạng thái kết nối thay đổi. |
| CoreIOT → Gateway | RPC `setCooling` với `params` dạng `{"state":true}` (hoặc `true`, `"on"`…); `getCooling` trả trạng thái hiện tại. |
| Gateway → CoreIOT | `v1/devices/me/rpc/response/{requestId}`: `{"ok":true,"cooling_state":true}` hoặc `{"ok":false,"error":"timeout" \| "serial_offline" \| "invalid_params"}`. |

**Đồng bộ 3 giao diện:** bấm nút trên Web ESP32 → Node B gửi `event state_changed` → Gateway cập nhật State Manager và publish ngay `cooling_state` lên CoreIOT → Dashboard CoreIOT và Web local (tự làm mới mỗi 1 s) cùng đổi trạng thái.

## 5. Log và số liệu (thư mục `gateway/logs/`, không commit)

| File | Nội dung |
| :--- | :--- |
| `node_a.log` | Số đo theo seq, cảnh báo mất gói / Node A khởi động lại / offline |
| `node_b.log` | ACK, event, kết nối USB, dòng `[DEBUG]` firmware |
| `cloud.log` | Kết nối MQTT, telemetry đã gửi, RPC request/response |
| `local_web.log` | Thao tác trên giao diện Flask và lệnh giọng nói N02 |
| `ai.log` | Kết quả suy luận AI cục bộ T09 (nhãn, độ tin cậy, Heat Index, thời gian suy luận) |
| `gateway.log` | Tổng hợp tất cả |
| `node_a_telemetry.csv` | `timestamp, seq, temperature, humidity, cooling_state, seq_gap` – dùng tính tỷ lệ mất gói |
| `control_trials.csv` | `timestamp, source, request_id, target_state, ok, cooling_state, latency_ms, error` – dùng cho phép thử **RPC 10 lần** (Chương 4) |

## 6. Kiểm thử

```bash
python -m pytest gateway/tests -v
```

Checklist nghiệm thu với mạch thật (phép thử mục 9 kế hoạch):
- [ ] **T08**: bấm switch trên Dashboard CoreIOT 10 lần → LED đổi, `control_trials.csv` có 10 dòng `coreiot` `ok=True`, ghi độ trễ.
- [ ] **T10**: rút dây mạng / tắt Wi-Fi laptop → http://localhost:5000 vẫn hiện số đo và bật/tắt được LED (`source=local_web`).
- [ ] **Rút cáp USB** Node B → giao diện báo mất kết nối, lệnh trả `serial_offline`; cắm lại → tự kết nối, không cần khởi động lại Gateway.
- [ ] **Đồng bộ**: bấm nút trên web ESP32 (điện thoại) → Dashboard CoreIOT và Web local đổi trạng thái trong ≤ 2 s.

## 7. Web nhúng Node B (bàn giao cho Thành viên A)

* Nguồn: `firmware/node_b_control/web/index.html` (≈ 3.8 KB, không phụ thuộc Internet), dùng đúng API firmware hiện có: `GET /api/status`, `POST /api/control {"state":bool}`.
* Có 2 nút BẬT/TẮT riêng (không phụ thuộc trạng thái cũ), khoá nút khi đang gửi lệnh, báo "Mất kết nối tới Node B" và "Chưa nhận dữ liệu Node A" khi `last_rx_ms` > 15 s.
* Sau khi sửa HTML, chạy `python gateway/tools/html_to_header.py` để sinh lại `include/web_page.h`, rồi nạp lại Node B.
