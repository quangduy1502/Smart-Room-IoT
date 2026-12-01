"""Kiem thu Gateway: python -m pytest gateway/tests -v

Gom unit test (phan tich dong Serial, State Manager, tham so RPC) va integration test
Gateway <-> mock_node_b qua socket:// (khong can mach that, khong can Internet).
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

GW_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GW_DIR))
sys.path.insert(0, str(GW_DIR / "simulator"))

from config import GatewayConfig  # noqa: E402
from main import Gateway, parse_state_param  # noqa: E402
from serial_bridge import build_command, parse_line  # noqa: E402
from state_manager import StateManager  # noqa: E402
import mock_node_b  # noqa: E402


# ---------------------------------------------------------------------- unit
@pytest.mark.parametrize("raw,kind", [
    (b'{"type":"telemetry","seq":1,"temperature":28.5,"humidity":65.2,"cooling_state":false}\r', "json"),
    (b"[DEBUG] [ESP-NOW] Nhan tu AA:BB", "debug"),
    (b"rac@@", "invalid"),
    (b'{"seq":1}', "invalid"),            # thieu "type"
    (b'{"type":"ack",', "invalid"),       # JSON hong
    (b"[1,2,3]", "invalid"),
    (b"   \r", "empty"),
    (b"\xff\xfe garbage", "invalid"),
])
def test_parse_line(raw, kind):
    assert parse_line(raw)[0] == kind


def test_build_command_matches_contract():
    assert build_command(True, 42) == '{"type":"command","cmd":"set_cooling","state":true,"request_id":42}\n'


@pytest.mark.parametrize("params,expected", [
    ({"state": True}, True), ({"state": False}, False), (True, True), (False, False),
    ("true", True), ("off", False), (1, True), (0, False), ({"value": "on"}, True),
    ('{"state":true}', True), (None, None), ({"foo": 1}, None), ("abc", None),
])
def test_parse_state_param(params, expected):
    assert parse_state_param(params) is expected


def test_state_manager_seq_loss_and_reset():
    sm = StateManager()
    sm.set_serial_connected(True, "TEST")
    for seq in (1, 2, 3, 6, 7):          # mat seq 4, 5
        sm.update_from_telemetry({"seq": seq, "temperature": 28.0, "humidity": 60.0, "cooling_state": False})
    snap = sm.snapshot()
    assert snap["node_a"]["received"] == 5
    assert snap["node_a"]["lost"] == 2
    assert snap["node_a"]["loss_rate"] == pytest.approx(2 / 7, abs=1e-4)
    info = sm.update_from_telemetry({"seq": 1, "temperature": 28.0, "humidity": 60.0})
    assert info["reset"] and sm.snapshot()["node_a"]["seq_resets"] == 1
    assert sm.update_from_telemetry({"seq": 1, "temperature": 28.0, "humidity": 60.0})["duplicate"]


def test_state_manager_separates_sources_and_online():
    sm = StateManager(node_a_timeout_s=0.2)
    assert sm.snapshot()["node_a"]["online"] is False
    sm.set_serial_connected(True, "COMX")
    sm.update_from_telemetry({"seq": 1, "temperature": 30.0, "humidity": 50.0, "cooling_state": True})
    snap = sm.snapshot()
    assert snap["node_a"]["temperature"] == 30.0 and snap["node_b"]["cooling_state"] is True
    assert snap["node_a"]["online"] and snap["node_b"]["online"]
    time.sleep(0.3)
    assert sm.snapshot()["node_a"]["online"] is False   # Node A im lang qua timeout
    assert sm.snapshot()["node_b"]["online"] is True    # Node B van cam USB


# ---------------------------------------------------------------------- integration
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def mock_env(tmp_path):
    port = free_port()
    args = argparse.Namespace(scenario="normal", interval=0.2, loss=0.0, drop_ack=0.0, ack_delay=0.01,
                              seed=1, quiet=True, no_keyboard=True)
    node = mock_node_b.MockNodeB(args)
    stop = threading.Event()
    threading.Thread(target=node.telemetry_loop, args=(stop,), daemon=True).start()
    srv = threading.Thread(target=mock_node_b.serve_tcp, args=(node, port, stop), daemon=True)
    srv.start()
    time.sleep(0.2)

    cfg = GatewayConfig(serial_port=f"socket://127.0.0.1:{port}", ack_timeout_s=0.5,
                        serial_reconnect_s=0.3, node_a_timeout_s=1.0, log_dir=tmp_path / "logs")
    gw = Gateway(cfg, enable_mqtt=False)
    gw.start()
    assert wait_for(lambda: gw.bridge.connected), "Gateway khong ket noi duoc mock"
    yield gw, node, stop
    gw.stop()
    stop.set()


def test_telemetry_flows_into_state(mock_env):
    gw, node, _ = mock_env
    assert wait_for(lambda: (gw.state.snapshot()["node_a"]["received"] or 0) >= 3)
    snap = gw.state.snapshot()
    assert snap["node_a"]["online"] and isinstance(snap["node_a"]["temperature"], float)
    assert snap["node_b"]["cooling_state"] is False
    assert gw.bridge.stats["json"] >= 3


def test_set_cooling_roundtrip_with_ack(mock_env):
    gw, node, _ = mock_env
    r = gw.set_cooling(True, "local_web")
    assert r["ok"] and r["cooling_state"] is True and node.cooling is True
    assert r["latency_ms"] < 500
    assert gw.state.cooling_state() is True
    r = gw.handle_rpc("setCooling", {"state": False})
    assert r == {"ok": True, "cooling_state": False} and node.cooling is False
    assert gw.handle_rpc("getCooling", None)["cooling_state"] is False
    assert gw.handle_rpc("reboot", {})["error"] == "unsupported_method"
    assert gw.handle_rpc("setCooling", {"x": 1})["error"] == "invalid_params"
    csv_text = (gw.cfg.log_dir / "control_trials.csv").read_text(encoding="utf-8")
    assert "local_web" in csv_text and "coreiot" in csv_text


def test_ack_timeout(mock_env):
    gw, node, _ = mock_env
    node.args.drop_ack = 1.0
    r = gw.set_cooling(True, "coreiot")
    assert not r["ok"] and r["error"] == "timeout"
    assert 400 <= r["latency_ms"] < 1500


def test_state_sync_from_esp32_web(mock_env):
    """Nguoi dung bam nut tren Web ESP32 -> Node B gui event -> Gateway cap nhat ngay."""
    gw, node, _ = mock_env
    published = []
    gw._publish = lambda payload: published.append(payload)  # chan MQTT, ghi lai noi dung
    node.apply_cooling(True, emit_event=True)
    assert wait_for(lambda: gw.state.cooling_state() is True, 2)
    assert {"cooling_state": True} in published
    assert gw.state.snapshot()["node_b"]["last_change_source"] == "node_b_event"
    gw.set_cooling(False, "coreiot")
    assert gw.state.snapshot()["node_b"]["last_change_source"] == "coreiot"


def test_serial_reconnect_after_unplug(mock_env):
    gw, node, _ = mock_env
    # Gia lap rut cap: dong socket phia Gateway
    gw.bridge._ser.close()
    assert wait_for(lambda: not gw.state.snapshot()["node_b"]["online"], 3)
    r = gw.set_cooling(True, "local_web")
    assert r["error"] in ("serial_offline", "serial_disconnected")
    assert wait_for(lambda: gw.bridge.connected, 5), "Khong tu ket noi lai"
    assert gw.set_cooling(True, "local_web")["ok"]


def test_flask_api(mock_env):
    gw, node, _ = mock_env
    from app_flask import create_app
    client = create_app(gw).test_client()
    assert client.get("/").status_code == 200
    assert wait_for(lambda: client.get("/api/status").get_json()["node_a"]["received"] > 0)
    r = client.post("/api/control", json={"state": True})
    assert r.status_code == 200 and r.get_json()["ok"] and node.cooling is True
    assert client.post("/api/control", json={"state": "yes"}).status_code == 400
    assert isinstance(client.get("/api/history").get_json(), list)
    assert client.get("/api/events").get_json()
