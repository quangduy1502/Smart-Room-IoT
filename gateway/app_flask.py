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
        limit = request.args.get("limit", default=120, type=int)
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

    return app


def run_flask_in_thread(gateway: "Gateway", host: str, port: int) -> threading.Thread:
    app = create_app(gateway)

    def _run() -> None:
        app.run(host=host, port=port, threaded=True, use_reloader=False, debug=False)

    t = threading.Thread(target=_run, name="flask", daemon=True)
    t.start()
    return t
