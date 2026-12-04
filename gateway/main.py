"""IoT Gateway – Smart Room (T08 + T10).

Luong du lieu:
  Node B --USB Serial JSON--> Gateway --MQTT--> CoreIOT
  CoreIOT RPC setCooling / Web local Flask --> Gateway --USB Serial--> Node B --ACK--> Gateway

Chay:
  python gateway/main.py --port COM5                      # mach that
  python gateway/main.py --port socket://127.0.0.1:7777   # chay voi gateway/simulator/mock_node_b.py
  python gateway/main.py --port COM5 --no-mqtt            # chi dung local (khong Internet)
"""

from __future__ import annotations

import argparse
import csv
import logging
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ai_detector import RoomAIDetector  # noqa: E402
from config import GatewayConfig, setup_logging  # noqa: E402
from serial_bridge import SerialBridge  # noqa: E402
from state_manager import StateManager  # noqa: E402

log = logging.getLogger("gw")
log_a = logging.getLogger("gw.node_a")
log_b = logging.getLogger("gw.node_b")
log_cloud = logging.getLogger("gw.cloud")
log_ai = logging.getLogger("gw.ai")

VERSION = "1.0.0"


def parse_state_param(params: Any) -> bool | None:
    """Chap nhan cac dang params tu widget CoreIOT: {"state":true}, true, "true", 1, {"value":"on"}."""
    if isinstance(params, dict):
        for key in ("state", "value", "enabled", "cooling_state"):
            if key in params:
                return parse_state_param(params[key])
        return None
    if isinstance(params, bool):
        return params
    if isinstance(params, (int, float)):
        return params != 0
    if isinstance(params, str):
        s = params.strip().lower()
        if s in ("true", "on", "1", "yes"):
            return True
        if s in ("false", "off", "0", "no"):
            return False
        if s.startswith("{"):
            import json
            try:
                return parse_state_param(json.loads(s))
            except ValueError:
                return None
    return None


class CsvRecorder:
    """Ghi file CSV phuc vu so lieu Chuong 4 (do tre RPC, seq/mat goi)."""

    def __init__(self, path: Path, header: list[str]) -> None:
        self.path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists() or path.stat().st_size == 0
        self._fp = path.open("a", newline="", encoding="utf-8")
        self._w = csv.writer(self._fp)
        if new:
            self._w.writerow(header)
            self._fp.flush()

    def write(self, row: list[Any]) -> None:
        with self._lock:
            self._w.writerow(row)
            self._fp.flush()

    def close(self) -> None:
        with self._lock:
            self._fp.close()


def ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


class Gateway:
    def __init__(self, cfg: GatewayConfig, enable_mqtt: bool = True) -> None:
        self.cfg = cfg
        self.state = StateManager(node_a_timeout_s=cfg.node_a_timeout_s)
        self.ai = RoomAIDetector()
        self.state.set_ai_meta(
            enabled=self.ai.enabled,
            model_name=self.ai.model_name,
            model_accuracy=self.ai.accuracy,
        )
        self.bridge = SerialBridge(
            cfg.serial_port,
            cfg.serial_baud,
            on_message=self.handle_serial_message,
            on_connection_change=self._on_serial_change,
            ack_timeout_s=cfg.ack_timeout_s,
            reconnect_s=cfg.serial_reconnect_s,
        )
        self.mqtt = None
        if enable_mqtt and cfg.mqtt_enabled:
            from mqtt_client import CoreIotMqttClient
            self.mqtt = CoreIotMqttClient(
                cfg.coreiot_host, cfg.coreiot_port, cfg.coreiot_token,
                on_rpc=self.handle_rpc,
                on_connection_change=self._on_mqtt_change,
            )
            self.state.set_cloud(enabled=True, host=cfg.coreiot_host)
        elif enable_mqtt:
            log.warning("Chua cau hinh COREIOT_ACCESS_TOKEN trong gateway/.env -> chay che do LOCAL (khong MQTT)")

        self.telemetry_csv = CsvRecorder(cfg.log_dir / "node_a_telemetry.csv",
                                         ["timestamp", "seq", "temperature", "humidity", "cooling_state", "seq_gap"])
        self.control_csv = CsvRecorder(cfg.log_dir / "control_trials.csv",
                                       ["timestamp", "source", "request_id", "target_state", "ok",
                                        "cooling_state", "latency_ms", "error"])
        self._stop = threading.Event()
        self._last_status: dict[str, bool] | None = None
        self._status_lock = threading.Lock()
        self._control_lock = threading.Lock()
        # Nguon cua lenh dang cho ACK: event state_changed den truoc ACK se duoc gan dung nguon
        self._inflight_source: str | None = None
        self.last_control: dict[str, Any] | None = None   # lenh gan nhat (hien tren Web local)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        log.info("=== Smart Room IoT Gateway v%s ===", VERSION)
        self.bridge.start()
        if self.mqtt:
            self.mqtt.start()
        threading.Thread(target=self._watchdog, name="watchdog", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.bridge.stop()
        if self.mqtt:
            self.mqtt.stop()
        self.telemetry_csv.close()
        self.control_csv.close()
        log.info("Gateway da dung.")

    # ------------------------------------------------------------------ Serial RX
    def handle_serial_message(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "telemetry":
            self._handle_telemetry(msg)
        elif mtype == "event":
            if msg.get("event") == "state_changed" and isinstance(msg.get("cooling_state"), bool):
                st = msg["cooling_state"]
                log_b.info("EVENT state_changed cooling_state=%s", st)
                self.state.set_cooling_state(st, self._inflight_source or "node_b_event")
                # Dong bo ngay len CoreIOT (chi gui cooling_state, khong gui lai nhiet do cu
                # de RuleChain khong danh gia lai nguong bang so lieu cu)
                self._publish({"cooling_state": st})
            else:
                log_b.info("EVENT %s", msg)
        elif mtype == "ack":
            log_b.info("ACK %s", msg)
            self.state.set_last_ack(msg)
        else:
            log_b.debug("Bo qua type khong ho tro: %s", msg)

    def _handle_telemetry(self, msg: dict[str, Any]) -> None:
        temp, humi = msg.get("temperature"), msg.get("humidity")
        if not isinstance(temp, (int, float)) or not isinstance(humi, (int, float)):
            log_a.warning("Telemetry thieu temperature/humidity: %s", msg)
            return
        info = self.state.update_from_telemetry(msg)
        seq = msg.get("seq")
        note = ""
        if info["gap"]:
            note = f" | MAT {info['gap']} goi"
        elif info["reset"]:
            note = " | Node A khoi dong lai (seq reset)"
        elif info["duplicate"]:
            note = " | trung seq"
        log_a.info("seq=%s T=%.2f H=%.2f cooling=%s%s", seq, temp, humi, msg.get("cooling_state"), note)
        self.telemetry_csv.write([ts(), seq, temp, humi, msg.get("cooling_state"), info["gap"]])

        payload: dict[str, Any] = {"temperature": temp, "humidity": humi}
        cs = self.state.cooling_state()
        if cs is not None:
            payload["cooling_state"] = cs

        ai_res = self.ai.predict(temp, humi)
        if ai_res is not None:
            self.state.update_ai(ai_res)
            log_ai.info(
                "T=%.2f H=%.2f dT=%+.2f HI=%.2f -> %s (anomaly=%s, conf=%.1f%%, %.2f ms)",
                temp, humi, ai_res["ai_temp_delta"], ai_res["ai_heat_index"],
                ai_res["ai_status"], ai_res["ai_anomaly"],
                ai_res["ai_confidence"], ai_res["ai_inference_ms"],
            )
            payload["ai_status"] = ai_res["ai_status"]
            payload["ai_anomaly"] = ai_res["ai_anomaly"]
            payload["ai_confidence"] = ai_res["ai_confidence"]
            payload["ai_heat_index"] = ai_res["ai_heat_index"]

        self._publish(payload)

    # ------------------------------------------------------------------ control (dung chung)
    def set_cooling(self, target: bool, source: str) -> dict[str, Any]:
        """Gui lenh bat/tat LED xuong Node B va cho ACK. Dung chung cho RPC + Web local."""
        src_log = log_cloud if source == "coreiot" else logging.getLogger("gw.local")
        src_log.info("Yeu cau set_cooling=%s tu %s", target, source)
        if not self.bridge.connected:
            result = {"ok": False, "error": "serial_offline", "request_id": None, "latency_ms": 0}
        else:
            with self._control_lock:
                self._inflight_source = source
                try:
                    result = self.bridge.send_set_cooling(target)
                finally:
                    self._inflight_source = None

        if result.get("ok") and "cooling_state" in result:
            changed = self.state.set_cooling_state(result["cooling_state"], source)
            if changed:  # thuong da duoc publish khi nhan event state_changed truoc ACK
                self._publish({"cooling_state": result["cooling_state"]})
        result.setdefault("cooling_state", self.state.cooling_state())

        self.last_control = {**result, "source": source, "target_state": target, "ts": time.time()}
        self.control_csv.write([ts(), source, result.get("request_id"), target, result.get("ok"),
                                result.get("cooling_state"), result.get("latency_ms"), result.get("error", "")])
        self.state.add_event(source, f"set_cooling({target}) -> "
                             + ("OK" if result.get("ok") else f"LỖI {result.get('error')}")
                             + f" ({result.get('latency_ms')} ms)")
        src_log.info("Ket qua set_cooling tu %s: %s", source, result)
        return result

    def handle_rpc(self, method: str, params: Any) -> dict[str, Any]:
        self.state.mark_rpc()
        if method == "setCooling":
            target = parse_state_param(params)
            if target is None:
                return {"ok": False, "error": "invalid_params"}
            r = self.set_cooling(target, "coreiot")
            resp: dict[str, Any] = {"ok": bool(r.get("ok")), "cooling_state": r.get("cooling_state")}
            if not r.get("ok"):
                resp["error"] = r.get("error")
            return resp
        if method in ("getCooling", "getValue", "getState"):
            return {"ok": True, "cooling_state": self.state.cooling_state()}
        return {"ok": False, "error": "unsupported_method"}

    # ------------------------------------------------------------------ cloud
    def _publish(self, payload: dict[str, Any]) -> None:
        if self.mqtt and self.mqtt.publish_telemetry(payload):
            self.state.mark_published()

    def _status_attrs(self) -> dict[str, bool]:
        snap = self.state.snapshot()
        return {"node_a_online": snap["node_a"]["online"], "node_b_online": snap["node_b"]["online"]}

    def _publish_status(self, force: bool = False) -> None:
        with self._status_lock:
            self._publish_status_locked(force)

    def _publish_status_locked(self, force: bool) -> None:
        status = self._status_attrs()
        if not force and status == self._last_status:
            return
        if self._last_status is not None and status != self._last_status:
            for key, val in status.items():
                if self._last_status.get(key) != val:
                    lg = log_a if key == "node_a_online" else log_b
                    lg.warning("%s -> %s", key, "ONLINE" if val else "OFFLINE")
                    self.state.add_event(key.split("_online")[0], "ONLINE" if val else "OFFLINE (quá thời gian chờ)" if key == "node_a_online" else "OFFLINE")
        self._last_status = status
        if self.mqtt:
            self.mqtt.publish_attributes({**status, "gateway_version": VERSION})

    def _on_serial_change(self, connected: bool, port: str) -> None:
        self.state.set_serial_connected(connected, port)
        self._publish_status()

    def _on_mqtt_change(self, connected: bool) -> None:
        self.state.set_cloud(connected=connected)
        if connected:
            # Dong bo lai trang thai hien tai len CoreIOT sau khi (ket noi lai) Internet
            self._publish_status(force=True)
            # Chi gui cooling_state (khong gui so do cu) de RuleChain khong danh gia lai nguong
            cs = self.state.cooling_state()
            if cs is not None:
                self._publish({"cooling_state": cs})

    def _watchdog(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self._publish_status()
            except Exception:
                log.exception("Watchdog loi")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Smart Room IoT Gateway (Serial <-> CoreIOT MQTT + Web local)")
    p.add_argument("--port", help="Cong Serial Node B (VD: COM5, /dev/ttyACM0, socket://127.0.0.1:7777)")
    p.add_argument("--baud", type=int, help="Baudrate (mac dinh 115200)")
    p.add_argument("--env", type=Path, help="Duong dan file .env (mac dinh gateway/.env)")
    p.add_argument("--no-mqtt", action="store_true", help="Khong ket noi CoreIOT (chay local)")
    p.add_argument("--no-web", action="store_true", help="Khong chay giao dien Flask")
    p.add_argument("--http-host", help="Dia chi bind Flask (mac dinh 127.0.0.1)")
    p.add_argument("--http-port", type=int, help="Cong Flask (mac dinh 5000)")
    p.add_argument("--log-dir", type=Path, help="Thu muc log (mac dinh gateway/logs)")
    p.add_argument("-v", "--verbose", action="store_true", help="In ca dong [DEBUG] cua firmware ra console")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    cfg = GatewayConfig.from_env(args.env) if args.env else GatewayConfig.from_env()
    if args.port:
        cfg.serial_port = args.port
    if args.baud:
        cfg.serial_baud = args.baud
    if args.http_host:
        cfg.http_host = args.http_host
    if args.http_port:
        cfg.http_port = args.http_port
    if args.log_dir:
        cfg.log_dir = args.log_dir

    setup_logging(cfg.log_dir, verbose=args.verbose)
    gw = Gateway(cfg, enable_mqtt=not args.no_mqtt)
    gw.start()

    if not args.no_web:
        from app_flask import run_flask_in_thread
        run_flask_in_thread(gw, cfg.http_host, cfg.http_port)
        log.info("Giao dien local: http://%s:%d", "localhost" if cfg.http_host in ("127.0.0.1", "0.0.0.0")
                 else cfg.http_host, cfg.http_port)

    stop = threading.Event()

    def _sig(*_: Any) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _sig)
    try:
        while not stop.wait(0.5):
            pass
    finally:
        gw.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
