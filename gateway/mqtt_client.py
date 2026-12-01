from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import paho.mqtt.client as mqtt

from config import mask_token

log = logging.getLogger("gw.cloud")

TELEMETRY_TOPIC = "v1/devices/me/telemetry"
ATTRIBUTES_TOPIC = "v1/devices/me/attributes"
RPC_REQUEST_SUB = "v1/devices/me/rpc/request/+"
RPC_REQUEST_PREFIX = "v1/devices/me/rpc/request/"
RPC_RESPONSE_FMT = "v1/devices/me/rpc/response/{request_id}"

RpcHandler = Callable[[str, Any], dict[str, Any]]


class CoreIotMqttClient:
    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        on_rpc: RpcHandler,
        on_connection_change: Callable[[bool], None] | None = None,
        client_id: str | None = None,
    ) -> None:
        # client_id duy nhat theo may + tien trinh: 2 client trung client_id se bi broker
        # ngat luan phien (ket noi -> mat ket noi lien tuc)
        client_id = client_id or f"smart-room-gw-{socket.gethostname()}-{os.getpid()}"
        self.host = host
        self.port = port
        self.token = token
        self.on_rpc = on_rpc
        self.on_connection_change = on_connection_change or (lambda c: None)
        self.connected = False
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rpc")
        self._lock = threading.Lock()
        self._connected_at = 0.0
        self._quick_drops = 0

        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                                  clean_session=True)
        self.client.username_pw_set(token)
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        log.info("Ket noi CoreIOT %s:%d (token=%s)", self.host, self.port, mask_token(self.token))
        # connect_async + loop_start: tu dong ket noi lai khi mat Internet
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def stop(self) -> None:
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()
            self._executor.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------ callbacks
    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            log.error("CoreIOT tu choi ket noi: %s (kiem tra Access Token)", reason_code)
            return
        self.connected = True
        self._connected_at = time.time()
        client.subscribe(RPC_REQUEST_SUB, qos=1)
        log.info("Da ket noi CoreIOT, subscribe %s", RPC_REQUEST_SUB)
        self.on_connection_change(True)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        was = self.connected
        self.connected = False
        if was:
            log.warning("Mat ket noi CoreIOT (%s). paho se tu ket noi lai...", reason_code)
            self.on_connection_change(False)
            # Bi ngat ngay sau khi ket noi nhieu lan lien tiep -> gan nhu chac chan co
            # mot chuong trinh khac dang dung CUNG Access Token (CoreIOT chi giu 1 phien/thiet bi)
            if time.time() - self._connected_at < 10:
                self._quick_drops += 1
                if self._quick_drops in (3, 20):
                    log.error("CoreIOT ngat ket noi lien tuc ngay sau khi ket noi. Kiem tra: co cua so "
                              "main.py / coreiot_mock_gateway.py nao khac dang chay cung Access Token? "
                              "(Moi token chi nen co 1 Gateway ket noi)")
            else:
                self._quick_drops = 0

    def _on_message(self, client, userdata, msg: mqtt.MQTTMessage) -> None:
        if not msg.topic.startswith(RPC_REQUEST_PREFIX):
            return
        request_id = msg.topic[len(RPC_REQUEST_PREFIX):]
        try:
            body = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            log.warning("RPC payload khong hop le tren %s: %r", msg.topic, msg.payload[:200])
            self.respond(request_id, {"ok": False, "error": "invalid_payload"})
            return
        method = body.get("method") if isinstance(body, dict) else None
        params = body.get("params") if isinstance(body, dict) else None
        log.info("RX RPC id=%s method=%s params=%s", request_id, method, params)
        self._executor.submit(self._handle_rpc, request_id, method, params)

    def _handle_rpc(self, request_id: str, method: Any, params: Any) -> None:
        try:
            result = self.on_rpc(str(method), params)
        except Exception as exc:  # khong de RPC treo widget khi co loi bat ngo
            log.exception("Loi xu ly RPC %s", method)
            result = {"ok": False, "error": f"gateway_error: {exc}"}
        self.respond(request_id, result)

    # ------------------------------------------------------------------ publish
    def respond(self, request_id: str, payload: dict[str, Any]) -> None:
        topic = RPC_RESPONSE_FMT.format(request_id=request_id)
        self._publish(topic, payload, qos=1)
        log.info("TX RPC response %s %s", topic, payload)

    def publish_telemetry(self, payload: dict[str, Any]) -> bool:
        ok = self._publish(TELEMETRY_TOPIC, payload, qos=1)
        if ok:
            log.debug("TX telemetry %s", payload)
        return ok

    def publish_attributes(self, payload: dict[str, Any]) -> bool:
        ok = self._publish(ATTRIBUTES_TOPIC, payload, qos=1)
        if ok:
            log.debug("TX attributes %s", payload)
        return ok

    def _publish(self, topic: str, payload: dict[str, Any], qos: int = 1) -> bool:
        if not self.connected:
            log.debug("Bo qua publish %s (dang offline)", topic)
            return False
        with self._lock:
            info = self.client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=qos)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            log.warning("Publish %s that bai rc=%s", topic, info.rc)
            return False
        return True
