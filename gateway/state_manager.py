"""State Manager cua IoT Gateway (T08).

Tach biet ro rang 2 nguon du lieu:
* Node A (Sensor): temperature, humidity, seq, thoi diem nhan cuoi, thong ke mat goi theo seq.
  Du lieu Node A di qua Node B (ESP-NOW -> USB Serial) nhung van duoc ghi nhan la "cua Node A".
* Node B (Control): cooling_state (Single Source of Truth nam o Node B), trang thai ket noi USB,
  ket qua ACK gan nhat.
* Cloud: trang thai ket noi MQTT CoreIOT, so ban tin da publish, so RPC da xu ly.

Moi thay doi deu thread-safe va co the dang ky listener de dong bo sang giao dien.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

Listener = Callable[[str, dict[str, Any]], None]

# seq cua Node A la uint32; neu seq moi nho hon nhieu so voi seq cu -> Node A vua khoi dong lai
SEQ_RESET_THRESHOLD = 1000

SOURCE_LABELS = {
    "local_web": "Web local (laptop)",
    "coreiot": "CoreIOT",
    "node_b_event": "Web ESP32 / Node B",
    "node_b_telemetry": "Node B",
    "ai": "AI Gateway (T09)",
    "voice": "Giọng nói (N02)",
}


class StateManager:
    def __init__(self, node_a_timeout_s: float = 15.0, history_size: int = 360) -> None:
        self._lock = threading.RLock()
        self._listeners: list[Listener] = []
        self.node_a_timeout_s = node_a_timeout_s
        self.started_at = time.time()

        self.node_a: dict[str, Any] = {
            "temperature": None,
            "humidity": None,
            "seq": None,
            "last_seen": None,
            "received": 0,          # so goi telemetry nhan duoc
            "lost": 0,              # so goi bi mat (suy ra tu khoang trong seq)
            "seq_resets": 0,        # so lan Node A khoi dong lai (seq quay ve)
        }
        self.node_b: dict[str, Any] = {
            "cooling_state": None,  # None = chua biet (chua nhan goi nao tu Node B)
            "serial_connected": False,
            "serial_port": None,
            "last_seen": None,
            "last_change_source": None,
            "last_change_at": None,
            "last_ack": None,
        }
        self.cloud: dict[str, Any] = {
            "enabled": False,
            "connected": False,
            "host": None,
            "published": 0,
            "rpc_received": 0,
            "last_publish_at": None,
        }
        self.ai: dict[str, Any] = {
            "enabled": False,
            "model_name": None,
            "model_accuracy": None,
            "ai_status": None,
            "ai_label_vi": None,
            "ai_anomaly": False,
            "ai_confidence": None,
            "ai_heat_index": None,
            "ai_temp_delta": None,
            "ai_inference_ms": None,
            "predictions": 0,
            "anomalies": 0,
            "last_updated": None,
        }
        self.history: deque[dict[str, Any]] = deque(maxlen=history_size)
        self.events: deque[dict[str, Any]] = deque(maxlen=50)

    # ------------------------------------------------------------------ listeners
    def add_listener(self, cb: Listener) -> None:
        with self._lock:
            self._listeners.append(cb)

    def _notify(self, kind: str, data: dict[str, Any]) -> None:
        for cb in list(self._listeners):
            try:
                cb(kind, data)
            except Exception:  # listener loi khong duoc lam hong State Manager
                pass

    def add_event(self, source: str, text: str) -> None:
        with self._lock:
            self.events.appendleft({"ts": time.time(), "source": source, "text": text})

    # ------------------------------------------------------------------ Node A
    def update_from_telemetry(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Cap nhat tu goi {"type":"telemetry", ...}. Tra ve thong tin seq (gap, reset)."""
        now = time.time()
        info = {"gap": 0, "reset": False, "duplicate": False}
        with self._lock:
            seq = msg.get("seq")
            prev = self.node_a["seq"]
            if isinstance(seq, int) and isinstance(prev, int):
                if seq == prev:
                    info["duplicate"] = True
                elif seq > prev:
                    info["gap"] = seq - prev - 1
                elif prev - seq > SEQ_RESET_THRESHOLD or seq <= 1:
                    info["reset"] = True
                    self.node_a["seq_resets"] += 1
            if not info["duplicate"]:
                self.node_a["received"] += 1
                self.node_a["lost"] += max(0, info["gap"])

            if "temperature" in msg:
                self.node_a["temperature"] = msg["temperature"]
            if "humidity" in msg:
                self.node_a["humidity"] = msg["humidity"]
            if isinstance(seq, int):
                self.node_a["seq"] = seq
            self.node_a["last_seen"] = now
            self.node_b["last_seen"] = now

            cooling_changed = False
            if isinstance(msg.get("cooling_state"), bool):
                cooling_changed = self._set_cooling_locked(msg["cooling_state"], "node_b_telemetry", now)

            self.history.append({
                "ts": now,
                "temperature": self.node_a["temperature"],
                "humidity": self.node_a["humidity"],
                "cooling_state": self.node_b["cooling_state"],
            })
            info["cooling_changed"] = cooling_changed
        self._notify("telemetry", self.snapshot())
        return info

    def node_a_online(self, now: float | None = None) -> bool:
        with self._lock:
            last = self.node_a["last_seen"]
            if last is None or not self.node_b["serial_connected"]:
                return False
            return ((now or time.time()) - last) <= self.node_a_timeout_s

    # ------------------------------------------------------------------ Node B
    def _set_cooling_locked(self, state: bool, source: str, now: float) -> bool:
        changed = self.node_b["cooling_state"] != state
        self.node_b["cooling_state"] = state
        if changed:
            self.node_b["last_change_source"] = source
            self.node_b["last_change_at"] = now
        return changed

    def set_cooling_state(self, state: bool, source: str) -> bool:
        """Ghi nhan trang thai LED do Node B bao ve (event/ACK). Tra ve True neu co doi."""
        now = time.time()
        with self._lock:
            changed = self._set_cooling_locked(bool(state), source, now)
            self.node_b["last_seen"] = now
        if changed:
            self.add_event("node_b", f"LED làm mát {'BẬT' if state else 'TẮT'} (nguồn: {SOURCE_LABELS.get(source, source)})")
            self._notify("cooling", self.snapshot())
        return changed

    def set_last_ack(self, ack: dict[str, Any]) -> None:
        with self._lock:
            self.node_b["last_ack"] = ack
            self.node_b["last_seen"] = time.time()

    def set_serial_connected(self, connected: bool, port: str | None) -> None:
        with self._lock:
            changed = self.node_b["serial_connected"] != connected
            self.node_b["serial_connected"] = connected
            self.node_b["serial_port"] = port
            if connected:
                self.node_b["last_seen"] = time.time()
        if changed:
            self.add_event("node_b", f"USB Serial {'đã kết nối' if connected else 'MẤT KẾT NỐI'} ({port})")
            self._notify("serial", self.snapshot())

    # ------------------------------------------------------------------ Cloud
    def set_cloud(self, **kwargs: Any) -> None:
        with self._lock:
            before = self.cloud.get("connected")
            self.cloud.update(kwargs)
            after = self.cloud.get("connected")
        if "connected" in kwargs and before != after:
            self.add_event("cloud", f"CoreIOT MQTT {'đã kết nối' if after else 'MẤT KẾT NỐI'}")
            self._notify("cloud", self.snapshot())

    def mark_published(self) -> None:
        with self._lock:
            self.cloud["published"] += 1
            self.cloud["last_publish_at"] = time.time()

    def mark_rpc(self) -> None:
        with self._lock:
            self.cloud["rpc_received"] += 1

    # ------------------------------------------------------------------ AI (T09)
    def set_ai_meta(self, enabled: bool, model_name: str | None = None,
                    model_accuracy: float | None = None) -> None:
        with self._lock:
            self.ai["enabled"] = enabled
            self.ai["model_name"] = model_name
            self.ai["model_accuracy"] = model_accuracy

    def update_ai(self, result: dict[str, Any]) -> bool:
        """Cap nhat ket qua suy luan AI (T09). Tra ve True neu ai_status thay doi."""
        now = time.time()
        with self._lock:
            prev_status = self.ai["ai_status"]
            new_status = result.get("ai_status")
            changed = prev_status != new_status
            self.ai.update({
                "enabled": True,
                "ai_status": new_status,
                "ai_label_vi": result.get("ai_label_vi"),
                "ai_anomaly": bool(result.get("ai_anomaly", False)),
                "ai_confidence": result.get("ai_confidence"),
                "ai_heat_index": result.get("ai_heat_index"),
                "ai_temp_delta": result.get("ai_temp_delta"),
                "ai_inference_ms": result.get("ai_inference_ms"),
                "model_name": result.get("model_name", self.ai["model_name"]),
                "model_accuracy": result.get("model_accuracy", self.ai["model_accuracy"]),
                "predictions": self.ai["predictions"] + 1,
                "anomalies": self.ai["anomalies"] + (1 if result.get("ai_anomaly") else 0),
                "last_updated": now,
            })
        if changed:
            label = result.get("ai_label_vi") or new_status
            conf = result.get("ai_confidence")
            ms = result.get("ai_inference_ms")
            tag = "BẤT THƯỜNG / " if result.get("ai_anomaly") else ""
            self.add_event("ai", f"{tag}AI phân loại: {label} ({new_status}, tin cậy {conf}%, {ms} ms)")
            self._notify("ai", self.snapshot())
        return changed

    # ------------------------------------------------------------------ views
    def cooling_state(self) -> bool | None:
        with self._lock:
            return self.node_b["cooling_state"]

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            node_a = dict(self.node_a)
            total = node_a["received"] + node_a["lost"]
            node_a["loss_rate"] = round(node_a["lost"] / total, 4) if total else 0.0
            node_a["online"] = self.node_a_online(now)
            node_a["age_s"] = round(now - node_a["last_seen"], 1) if node_a["last_seen"] else None
            node_b = dict(self.node_b)
            node_b["online"] = bool(node_b["serial_connected"])
            return {
                "now": now,
                "uptime_s": round(now - self.started_at, 1),
                "node_a": node_a,
                "node_b": node_b,
                "cloud": dict(self.cloud),
                "ai": dict(self.ai),
            }

    def history_list(self, limit: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self.history)
        return items[-limit:] if limit else items

    def events_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.events)
