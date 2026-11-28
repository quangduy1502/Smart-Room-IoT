"""Cau noi USB Serial giua Laptop Gateway va Node B (T08).

Giao uoc (muc 5 file phan cong):
* 115200 baud, moi thong diep la 1 dong JSON ket thuc bang '\\n'.
* Dong bat dau bang "[DEBUG]" la log cua firmware -> chi ghi log, khong phan tich.
* Dong khong phai JSON object hop le / khong co truong "type" -> bo qua.
* Lenh xuong Node B: {"type":"command","cmd":"set_cooling","state":true,"request_id":42}
* ACK tu Node B:    {"type":"ack","request_id":42,"ok":true,"cooling_state":true}

Tinh nang:
* Tu dong ket noi lai khi rut/cam lai cap USB.
* Ho tro URL cua pyserial: "COM5", "/dev/ttyACM0", "socket://127.0.0.1:7777" (dung voi mock_node_b.py).
* Moi lenh co request_id tang dan, cho ACK dung request_id toi da ack_timeout giay.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable

import serial

log = logging.getLogger("gw.node_b")

MAX_LINE_BYTES = 1024


def parse_line(raw: bytes | str) -> tuple[str, Any]:
    """Phan loai 1 dong Serial.

    Tra ve:
      ("debug", text)  - dong log [DEBUG] cua firmware
      ("json", dict)   - thong diep JSON hop le co truong "type"
      ("invalid", text)- dong rac / JSON hong / thieu "type"
      ("empty", "")
    """
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    text = text.strip().lstrip("﻿")
    if not text:
        return "empty", ""
    if text.startswith("[DEBUG]"):
        return "debug", text
    if not text.startswith("{"):
        return "invalid", text
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return "invalid", text
    if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
        return "invalid", text
    return "json", obj


def build_command(state: bool, request_id: int) -> str:
    return json.dumps(
        {"type": "command", "cmd": "set_cooling", "state": bool(state), "request_id": int(request_id)},
        separators=(",", ":"),
    ) + "\n"


class SerialBridge:
    def __init__(
        self,
        port: str,
        baud: int = 115200,
        on_message: Callable[[dict[str, Any]], None] | None = None,
        on_connection_change: Callable[[bool, str], None] | None = None,
        ack_timeout_s: float = 2.0,
        reconnect_s: float = 2.0,
    ) -> None:
        self.port = port
        self.baud = baud
        self.on_message = on_message or (lambda msg: None)
        self.on_connection_change = on_connection_change or (lambda c, p: None)
        self.ack_timeout_s = ack_timeout_s
        self.reconnect_s = reconnect_s

        self._ser: serial.SerialBase | None = None
        self._write_lock = threading.Lock()
        self._cmd_lock = threading.Lock()      # moi thoi diem chi 1 lenh dang cho ACK
        self._id_lock = threading.Lock()
        self._next_id = int(time.time()) % 100000 * 10  # tranh trung id giua cac lan chay
        self._pending: dict[int, dict[str, Any]] = {}
        self._pending_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = False
        self.stats = {"lines": 0, "json": 0, "debug": 0, "invalid": 0}

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="serial-bridge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close()
        if self._thread:
            self._thread.join(timeout=3)

    def _open(self) -> serial.SerialBase:
        ser = serial.serial_for_url(self.port, baudrate=self.baud, timeout=0.2, do_not_open=True)
        # ESP32-S3 USB-CDC: khong keo DTR/RTS de tranh reset board khi mo cong
        try:
            ser.dtr = False
            ser.rts = False
        except (AttributeError, serial.SerialException, ValueError):
            pass
        ser.open()
        return ser

    def _close(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        if self.connected:
            self.connected = False
            self._fail_all_pending("serial_disconnected")
            log.warning("Mat ket noi USB Serial %s", self.port)
            self.on_connection_change(False, self.port)

    def _run(self) -> None:
        warned = False
        while not self._stop.is_set():
            try:
                self._ser = self._open()
            except (serial.SerialException, OSError, ValueError) as exc:
                if not warned:
                    log.warning("Khong mo duoc %s (%s). Thu lai moi %.0fs...", self.port, exc, self.reconnect_s)
                    warned = True
                self._stop.wait(self.reconnect_s)
                continue

            warned = False
            self.connected = True
            log.info("Da ket noi USB Serial %s @ %d baud", self.port, self.baud)
            self.on_connection_change(True, self.port)
            try:
                self._read_loop()
            except (serial.SerialException, OSError, TypeError, AttributeError) as exc:
                if not self._stop.is_set():
                    log.warning("Loi doc Serial: %s", exc)
            finally:
                self._close()
            self._stop.wait(self.reconnect_s)

    def _read_loop(self) -> None:
        buf = bytearray()
        while not self._stop.is_set():
            ser = self._ser
            if ser is None:
                return
            chunk = ser.read(ser.in_waiting or 1)
            if not chunk:
                # socket:// tra ve rong khi dong ket noi -> kiem tra con mo khong
                if not ser.is_open:
                    return
                continue
            buf.extend(chunk)
            while b"\n" in buf:
                line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                self._handle_line(bytes(line))
            if len(buf) > MAX_LINE_BYTES:
                log.debug("Bo dong qua dai (%d bytes) khong co ky tu xuong dong", len(buf))
                buf.clear()

    # ------------------------------------------------------------------ RX
    def _handle_line(self, raw: bytes) -> None:
        kind, payload = parse_line(raw)
        if kind == "empty":
            return
        self.stats["lines"] += 1
        self.stats[kind] = self.stats.get(kind, 0) + 1
        if kind == "debug":
            log.debug("FW %s", payload)
            return
        if kind == "invalid":
            log.debug("Bo qua dong khong hop le: %r", payload[:200])
            return

        msg: dict[str, Any] = payload
        if msg.get("type") == "ack":
            self._resolve_ack(msg)
        try:
            self.on_message(msg)
        except Exception:
            log.exception("Loi xu ly thong diep %s", msg)

    def _resolve_ack(self, msg: dict[str, Any]) -> None:
        rid = msg.get("request_id")
        with self._pending_lock:
            slot = self._pending.get(rid) if isinstance(rid, int) else None
        if slot is None:
            log.warning("ACK khong khop lenh nao dang cho (request_id=%s): %s", rid, msg)
            return
        slot["ack"] = msg
        slot["event"].set()

    def _fail_all_pending(self, reason: str) -> None:
        with self._pending_lock:
            for slot in self._pending.values():
                slot["error"] = reason
                slot["event"].set()

    # ------------------------------------------------------------------ TX
    def _alloc_id(self) -> int:
        with self._id_lock:
            self._next_id += 1
            return self._next_id

    def write_line(self, text: str) -> None:
        ser = self._ser
        if ser is None or not self.connected:
            raise serial.SerialException("serial_offline")
        with self._write_lock:
            ser.write(text.encode("utf-8"))
            ser.flush()

    def send_set_cooling(self, state: bool) -> dict[str, Any]:
        """Gui lenh set_cooling va cho ACK dung request_id.

        Tra ve dict: {ok, request_id, cooling_state?, error?, latency_ms}
        """
        with self._cmd_lock:
            rid = self._alloc_id()
            slot: dict[str, Any] = {"event": threading.Event(), "ack": None, "error": None}
            with self._pending_lock:
                self._pending[rid] = slot
            t0 = time.perf_counter()
            try:
                line = build_command(state, rid)
                try:
                    self.write_line(line)
                except (serial.SerialException, OSError) as exc:
                    log.warning("Khong gui duoc lenh request_id=%d: %s", rid, exc)
                    return {"ok": False, "request_id": rid, "error": "serial_offline", "latency_ms": 0}
                log.info("TX command request_id=%d state=%s", rid, state)

                if not slot["event"].wait(self.ack_timeout_s):
                    latency = round((time.perf_counter() - t0) * 1000, 1)
                    log.warning("Timeout cho ACK request_id=%d sau %.0f ms", rid, latency)
                    return {"ok": False, "request_id": rid, "error": "timeout", "latency_ms": latency}

                latency = round((time.perf_counter() - t0) * 1000, 1)
                if slot["error"]:
                    return {"ok": False, "request_id": rid, "error": slot["error"], "latency_ms": latency}
                ack = slot["ack"] or {}
                result = {"ok": bool(ack.get("ok")), "request_id": rid, "latency_ms": latency}
                if "cooling_state" in ack:
                    result["cooling_state"] = bool(ack["cooling_state"])
                if not result["ok"]:
                    result["error"] = ack.get("error", "node_b_rejected")
                log.info("RX ACK request_id=%d ok=%s latency=%.1f ms", rid, result["ok"], latency)
                return result
            finally:
                with self._pending_lock:
                    self._pending.pop(rid, None)
