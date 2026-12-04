"""Giao dien Local Dashboard tren Laptop Gateway (T10) – Flask, http://localhost:5000

* Hien thi nhiet do, do am, trang thai LED, tinh trang ket noi Node A / Node B / CoreIOT.
* Nut Bat/Tat LED goi Gateway.set_cooling() -> USB Serial -> Node B (khong can Internet).
* Khong dung CDN/thu vien ngoai: van chay khi rut mang.

API:
  GET  /api/status   -> snapshot State Manager
  GET  /api/history  -> lich su so do (ve bieu do)
  GET  /api/events   -> nhat ky su kien gan day
  POST /api/control  -> body {"state": true|false}
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any

from flask import Flask, jsonify, render_template, request

from voice_command import format_status_speech, parse_voice_command

if TYPE_CHECKING:  # pragma: no cover
    from main import Gateway

log = logging.getLogger("gw.local")


def create_app(gateway: "Gateway") -> Flask:
    app = Flask(__name__, template_folder="templates")
    app.config["JSON_AS_ASCII"] = False
    app.config["TEMPLATES_AUTO_RELOAD"] = True   # sua index.html khong can khoi dong lai Gateway

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/status")
    def api_status():
        snap = gateway.state.snapshot()
        snap["serial_stats"] = dict(gateway.bridge.stats)
        snap["last_control"] = gateway.last_control
        snap["config"] = {"ack_timeout_ms": int(gateway.cfg.ack_timeout_s * 1000),
                          "node_a_timeout_s": gateway.cfg.node_a_timeout_s}
        return jsonify(snap)

    @app.get("/api/history")
    def api_history():
        limit = max(1, min(request.args.get("limit", default=120, type=int), 360))
        return jsonify(gateway.state.history_list(limit))

    @app.get("/api/events")
    def api_events():
        return jsonify(gateway.state.events_list())

    @app.post("/api/control")
    def api_control():
        body: Any = request.get_json(silent=True)
        state = body.get("state") if isinstance(body, dict) else None
        if not isinstance(state, bool):
            return jsonify({"ok": False, "error": "invalid_json"}), 400
        log.info("Nguoi dung bam nut tren Web local: state=%s (IP %s)", state, request.remote_addr)
        result = gateway.set_cooling(state, "local_web")
        return jsonify(result), (200 if result.get("ok") else 503)

    @app.post("/api/voice")
    def api_voice():
        body: Any = request.get_json(silent=True)
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip():
            return jsonify({"ok": False, "error": "empty_text", "reply": "Chưa nhận được nội dung giọng nói."}), 400

        parsed = parse_voice_command(text)
        intent = parsed["intent"]
        log.info("Lenh giong noi (N02): %r -> intent=%s", text, intent)

        if intent in ("cooling_on", "cooling_off"):
            target = intent == "cooling_on"
            res = gateway.set_cooling(target, "voice")
            if res.get("ok"):
                action_vi = "bật" if target else "tắt"
                reply = f"Đã {action_vi} thiết bị làm mát thành công."
                return jsonify({"ok": True, "intent": intent, "reply": reply, "control": res})
            reply = "Không thể điều khiển thiết bị làm mát vì mất kết nối với Node B."
            return jsonify({"ok": False, "intent": intent, "reply": reply, "control": res}), 503

        if intent == "query_status":
            reply = format_status_speech(gateway.state.snapshot())
            gateway.state.add_event("voice", f"Hỏi trạng thái: \"{text.strip()}\"")
            return jsonify({"ok": True, "intent": intent, "reply": reply})

        reply = "Chưa hiểu lệnh. Hãy nói: bật làm mát, tắt làm mát, hoặc nhiệt độ hiện tại."
        return jsonify({"ok": False, "intent": "unknown", "reply": reply})

    return app


def run_flask_in_thread(gateway: "Gateway", host: str, port: int) -> threading.Thread:
    app = create_app(gateway)

    def _run() -> None:
        app.run(host=host, port=port, threaded=True, use_reloader=False, debug=False)

    t = threading.Thread(target=_run, name="flask", daemon=True)
    t.start()
    return t
