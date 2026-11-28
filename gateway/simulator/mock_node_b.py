"""Gia lap Node B (ESP32) 2 chieu de phat trien Gateway/CoreIOT khi chua co mach that.

Hanh vi giong firmware firmware/node_b_control/src/main.cpp:
* Moi chu ky gui telemetry: {"type":"telemetry","seq":N,"temperature":..,"humidity":..,"cooling_state":..}
* Nhan lenh {"type":"command","cmd":"set_cooling","state":true,"request_id":42}
  -> doi LED -> gui event state_changed (neu co doi) -> gui ACK cung request_id.
* Xen ke cac dong "[DEBUG] ..." va 1 it dong rac de kiem tra bo loc cua Gateway.

Ket noi (chon 1):
  --tcp 7777          (mac dinh) mo TCP server; Gateway dung --port socket://127.0.0.1:7777
  --serial COM11      mo 1 cong Serial that/ao (VD cap cong ao com0com COM10<->COM11)

Kich ban:
  --scenario normal   nhiet do dao dong quanh 28-29 C
  --scenario heat     tang dan len ~34 C roi giam ve ~28.5 C (kiem tra RuleChain T12/T13)
  --loss 0.05         bo qua 5% seq (gia lap mat goi ESP-NOW)
  --drop-ack 0.1      10% lenh khong tra ACK (kiem tra timeout 2 s)

Phim tat khi chay (go roi Enter):
  t = gia lap bam nut tren Web ESP32 (dao LED + event)   h = bat/tat kich ban nong
  a = tam dung/tiep tuc Node A (kiem tra offline)          q = thoat

LUU Y: Mock chi dung de lap trinh / test CoreIOT som. Demo T02/T06/T08 phai dung mach that.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import socket
import sys
import threading
import time
from typing import Callable

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class MockNodeB:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.cooling = False
        self.seq = 0
        self.temperature = 28.5
        self.humidity = 65.0
        self.heat = args.scenario == "heat"
        self.heat_t0 = time.time()
        self.node_a_paused = False
        self.lock = threading.Lock()
        self.writer: Callable[[str], None] | None = None
        self.rng = random.Random(args.seed)

    # ------------------------------------------------------------------ IO
    def send(self, obj: dict | str) -> None:
        line = obj if isinstance(obj, str) else json.dumps(obj, separators=(",", ":"))
        w = self.writer
        if w is None:
            return
        try:
            w(line + "\n")
        except OSError:
            pass
        if not self.args.quiet and not line.startswith("[DEBUG]"):
            print(f"  -> {line}")

    def debug(self, text: str) -> None:
        self.send(f"[DEBUG] [MOCK] {text}")

    # ------------------------------------------------------------------ logic
    def apply_cooling(self, state: bool, emit_event: bool) -> None:
        with self.lock:
            changed = self.cooling != state
            self.cooling = state
        print(f"  [LED] {'BAT (xanh duong)' if state else 'TAT'}")
        if emit_event and changed:
            self.send({"type": "event", "event": "state_changed", "cooling_state": state})

    def handle_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        print(f"  <- {line}")
        try:
            doc = json.loads(line)
        except ValueError:
            self.debug(f"Bo qua dong khong phai JSON: {line}")
            return
        if not isinstance(doc, dict) or doc.get("type") != "command":
            self.debug("Khong phai command")
            return
        rid = doc.get("request_id", -1)
        if doc.get("cmd") == "set_cooling" and isinstance(doc.get("state"), bool) and isinstance(rid, int) and rid >= 0:
            if self.args.ack_delay > 0:
                time.sleep(self.args.ack_delay)
            self.apply_cooling(doc["state"], True)
            if self.rng.random() < self.args.drop_ack:
                print(f"  [MOCK] Co tinh KHONG gui ACK cho request_id={rid}")
                return
            self.send({"type": "ack", "request_id": rid, "ok": True, "cooling_state": self.cooling})
        else:
            self.send({"type": "ack", "request_id": rid, "ok": False, "error": "invalid_command"})

    def next_reading(self) -> None:
        if self.heat:
            # Chu ky 120 s: 28.5 -> 34.2 -> 28.5 (vuot 32 roi ha <= 30)
            phase = ((time.time() - self.heat_t0) % 120) / 120
            target = 28.5 + 5.7 * math.sin(math.pi * phase)
        else:
            target = 28.5 + 0.6 * math.sin(time.time() / 60)
        if self.cooling:
            target -= 0.4
        self.temperature += (target - self.temperature) * 0.5 + self.rng.uniform(-0.1, 0.1)
        self.humidity = min(95.0, max(30.0, self.humidity + self.rng.uniform(-0.4, 0.4)))

    def telemetry_loop(self, stop: threading.Event) -> None:
        while not stop.wait(self.args.interval):
            if self.node_a_paused:
                continue
            self.seq += 1
            self.next_reading()
            if self.rng.random() < self.args.loss:
                self.debug(f"[ESP-NOW] (gia lap) mat goi seq={self.seq}")
                continue
            if self.rng.random() < 0.15:
                self.debug(f"[ESP-NOW] Nhan tu AA:BB:CC:DD:EE:01 | seq={self.seq}")
            if self.rng.random() < 0.03:
                self.send("rac@@ khong phai json")  # kiem tra Gateway loc dong rac
            self.send({
                "type": "telemetry",
                "seq": self.seq,
                "temperature": round(self.temperature, 2),
                "humidity": round(self.humidity, 2),
                "cooling_state": self.cooling,
            })

    def keyboard_loop(self, stop: threading.Event) -> None:
        for raw in sys.stdin:
            key = raw.strip().lower()
            if key == "t":
                print("  [WEB ESP32] Nguoi dung bam nut tren dien thoai")
                self.apply_cooling(not self.cooling, True)
            elif key == "h":
                self.heat = not self.heat
                self.heat_t0 = time.time()
                print(f"  [MOCK] Kich ban nong: {'BAT' if self.heat else 'TAT'}")
            elif key == "a":
                self.node_a_paused = not self.node_a_paused
                print(f"  [MOCK] Node A {'TAM DUNG' if self.node_a_paused else 'TIEP TUC'}")
            elif key == "q":
                stop.set()
                return


def serve_tcp(node: MockNodeB, port: int, stop: threading.Event) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    srv.settimeout(0.5)
    print(f"[MOCK] Cho Gateway ket noi tai socket://127.0.0.1:{port}")
    while not stop.is_set():
        try:
            conn, addr = srv.accept()
        except socket.timeout:
            continue
        print(f"[MOCK] Gateway da ket noi tu {addr}")
        conn.settimeout(0.5)
        send_lock = threading.Lock()

        def writer(text: str, c: socket.socket = conn) -> None:
            with send_lock:
                c.sendall(text.encode("utf-8"))

        node.writer = writer
        node.debug("=== KHOI DONG NODE B (MOCK) ===")
        buf = b""
        while not stop.is_set():
            try:
                data = conn.recv(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                node.handle_line(line.decode("utf-8", errors="replace"))
        node.writer = None
        conn.close()
        print("[MOCK] Gateway ngat ket noi, cho ket noi lai...")
    srv.close()


def serve_serial(node: MockNodeB, port: str, baud: int, stop: threading.Event) -> None:
    import serial  # pyserial

    ser = serial.Serial(port, baud, timeout=0.2)
    print(f"[MOCK] Dang mo {port} @ {baud}")
    lock = threading.Lock()

    def writer(text: str) -> None:
        with lock:
            ser.write(text.encode("utf-8"))

    node.writer = writer
    node.debug("=== KHOI DONG NODE B (MOCK) ===")
    buf = b""
    while not stop.is_set():
        buf += ser.read(ser.in_waiting or 1)
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            node.handle_line(line.decode("utf-8", errors="replace"))
    ser.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Gia lap Node B cho IoT Gateway")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--tcp", type=int, default=7777, help="Cong TCP (mac dinh 7777)")
    g.add_argument("--serial", help="Cong Serial (VD COM11 khi dung com0com)")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--interval", type=float, default=5.0, help="Chu ky telemetry (giay)")
    p.add_argument("--scenario", choices=["normal", "heat"], default="normal")
    p.add_argument("--loss", type=float, default=0.0, help="Xac suat mat goi ESP-NOW (0-1)")
    p.add_argument("--drop-ack", type=float, default=0.0, help="Xac suat khong tra ACK (0-1)")
    p.add_argument("--ack-delay", type=float, default=0.05, help="Do tre xu ly lenh (giay)")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--quiet", action="store_true", help="Khong in cac goi gui di")
    p.add_argument("--no-keyboard", action="store_true", help="Tat phim tat stdin")
    args = p.parse_args(argv)

    node = MockNodeB(args)
    stop = threading.Event()
    threading.Thread(target=node.telemetry_loop, args=(stop,), daemon=True).start()
    if not args.no_keyboard and sys.stdin and sys.stdin.isatty():
        threading.Thread(target=node.keyboard_loop, args=(stop,), daemon=True).start()
        print("[MOCK] Phim tat: t=bam nut Web ESP32, h=kich ban nong, a=tam dung Node A, q=thoat")
    try:
        if args.serial:
            serve_serial(node, args.serial, args.baud, stop)
        else:
            serve_tcp(node, args.tcp, stop)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
