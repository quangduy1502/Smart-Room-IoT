# Sơ đồ nối dây & Cấu hình GPIO (Phần cứng - Thành viên A)

## 1. Node A – YoloUNO ESP32-S3 (Cảm biến Modbus RS485 + Phát ESP-NOW)

Cảm biến dùng trong lab là **PR-300BYH-WS-N01**, cấp bằng nguồn ngoài **12 V DC**. Module UART ↔ RS485 dùng mức logic **3.3 V** ở phía UART.

| Thiết bị / Chân | Nối tới | Ghi chú |
| :--- | :--- | :--- |
| **Module UART ↔ RS485** `VCC` | `3V3` của YoloUNO A | Nguồn cho module UART ↔ RS485 3.3 V |
| **Module UART ↔ RS485** `GND` | `GND` của YoloUNO A | Nối chung GND với cực âm nguồn cảm biến |
| **Module UART ↔ RS485** `TXD` hoặc `RO` | `D4 / GPIO7` của YoloUNO A | Chân nhận UART của Node A (`RS485_RX_PIN = 7`) |
| **Module UART ↔ RS485** `RXD` hoặc `DI` | `D3 / GPIO6` của YoloUNO A | Chân phát UART của Node A (`RS485_TX_PIN = 6`) |
| **Module UART ↔ RS485** `DE/RE` | Để trống | Module lab tự chuyển hướng, đặt `RS485_DE_RE_PIN = -1` |
| **Cảm biến** – dây nâu | `+12 V` của nguồn ngoài | Cấp nguồn cho cảm biến |
| **Cảm biến** – dây đen | `GND` của nguồn ngoài | Nối chung GND với YoloUNO A và module UART ↔ RS485 |
| **Cảm biến** – dây vàng | `A` của module RS485 | Tín hiệu RS485 A |
| **Cảm biến** – dây xanh dương | `B` của module RS485 | Tín hiệu RS485 B |

## 2. Node B – YoloUNO ESP32-S3 (Nhận ESP-NOW + Webserver SoftAP + USB Serial)

| Thiết bị / Chân | Chân trên YoloUNO ESP32-S3 | Ghi chú |
| :--- | :--- | :--- |
| **LED RGB NeoPixel (WS2812B) tích hợp** | `GPIO45` (`NEOPIXEL_PIN = 45`) | Hiển thị trạng thái làm mát |
| **USB-C** | Cổng USB trên board | Kết nối với máy tính chạy Gateway hoặc mở Serial Monitor ở `115200 baud` |

## 3. Quy trình chạy thử nhanh

1. **Chuẩn bị cấu hình ESP-NOW**
   - Trong `firmware/node_b_control/include/`, sao chép `secrets.example.h` thành `secrets.h`. Có thể chỉnh SSID và mật khẩu SoftAP trong file này.
   - Nạp firmware cho Node B, mở Serial Monitor ở `115200 baud` và lấy địa chỉ từ dòng `[DEBUG] [NODE B] STA MAC Address (Copy sang Node A): XX:XX:XX:XX:XX:XX`.
   - Trong `firmware/node_a_sensor/include/`, sao chép `secrets.example.h` thành `secrets.h` rồi điền 6 byte STA MAC của Node B vào `NODE_B_MAC_ADDR`. Giữ `secrets.h` trên máy local.

2. **Kiểm tra Modbus RS485 (T02)**
   - Trong `firmware/node_a_sensor/include/config.h`, đặt `USE_MOCK_SENSOR = 0`. Cấu hình UART `9600`, `SERIAL_8N1`, slave ID `4` và `MODBUS_FUNC_INPUT = 0` để đọc Holding Registers (`0x03`).
   - Thanh ghi nhiệt độ là `0x0001`, thanh ghi độ ẩm là `0x0000`. Chia cả hai giá trị thô cho `10.0`.
   - Mở Serial Monitor của Node A và ghi lại ít nhất 10 lần đọc liên tiếp có `Temp`, `Humi` và `ERR = 0`.

3. **Kiểm tra ESP-NOW (T06)**
   - Kiểm tra Node A và Node B cùng dùng kênh Wi-Fi `1`. Đối chiếu `seq` trong log gửi của Node A với `seq` trong log nhận của Node B.
   - Nếu chưa có cảm biến, có thể tạm đặt `USE_MOCK_SENSOR = 1` để thử truyền nhận. Trả về `0` trước khi kiểm tra T02 hoặc demo với cảm biến thật.

4. **Kiểm tra Webserver SoftAP (T07)**
   - Kết nối điện thoại vào Wi-Fi mặc định `SmartRoom_NodeB`, rồi mở <http://192.168.4.1>.
   - Kiểm tra web hiển thị nhiệt độ và độ ẩm. Bấm **BẬT / TẮT LÀM MÁT** và quan sát LED NeoPixel đổi trạng thái.
   - Khi trạng thái thay đổi, Serial Monitor của Node B in sự kiện `state_changed` kèm `cooling_state`. Kiểm tra Node B vẫn nhận đều các gói `seq` từ Node A trong lúc thao tác trên web.