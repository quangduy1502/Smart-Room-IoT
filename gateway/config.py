"""Cau hinh IoT Gateway: doc tu gateway/.env (khong commit) + tham so dong lenh.

Thu tu uu tien: tham so dong lenh > bien moi truong he thong > file .env > gia tri mac dinh.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

GATEWAY_DIR = Path(__file__).resolve().parent
DEFAULT_ENV_PATH = GATEWAY_DIR / ".env"
DEFAULT_LOG_DIR = GATEWAY_DIR / "logs"


def load_env_file(env_path: Path) -> dict[str, str]:
    """Doc cap key=value tu file .env (khong can thu vien ngoai)."""
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


@dataclass
class GatewayConfig:
    serial_port: str = "COM5"
    serial_baud: int = 115200
    coreiot_host: str = "app.coreiot.io"
    coreiot_port: int = 1883
    coreiot_token: str = ""
    http_host: str = "127.0.0.1"
    http_port: int = 5000
    ack_timeout_s: float = 2.0
    node_a_timeout_s: float = 25.0
    serial_reconnect_s: float = 2.0
    log_dir: Path = DEFAULT_LOG_DIR

    @property
    def mqtt_enabled(self) -> bool:
        return bool(self.coreiot_token) and not self.coreiot_token.startswith("PASTE_")

    @classmethod
    def from_env(cls, env_path: Path = DEFAULT_ENV_PATH) -> "GatewayConfig":
        file_vals = load_env_file(env_path)

        def get(key: str, default: str) -> str:
            return os.environ.get(key, file_vals.get(key, default))

        return cls(
            serial_port=get("SERIAL_PORT", cls.serial_port),
            serial_baud=int(get("SERIAL_BAUD", str(cls.serial_baud))),
            coreiot_host=get("COREIOT_HOST", cls.coreiot_host),
            coreiot_port=int(get("COREIOT_PORT", str(cls.coreiot_port))),
            coreiot_token=get("COREIOT_ACCESS_TOKEN", ""),
            http_host=get("HTTP_HOST", cls.http_host),
            http_port=int(get("HTTP_PORT", str(cls.http_port))),
            ack_timeout_s=int(get("ACK_TIMEOUT_MS", "2000")) / 1000.0,
            node_a_timeout_s=float(get("NODE_A_TIMEOUT_S", str(cls.node_a_timeout_s))),
            serial_reconnect_s=float(get("SERIAL_RECONNECT_S", str(cls.serial_reconnect_s))),
            log_dir=Path(get("LOG_DIR", str(DEFAULT_LOG_DIR))),
        )


def mask_token(token: str | None) -> str:
    """An token khi in ra console/log."""
    if not token:
        return "<none>"
    if len(token) <= 8:
        return "***"
    return f"{token[:3]}***{token[-3:]}"


LOG_FORMAT = "%(asctime)s.%(msecs)03d | %(levelname)-5s | %(name)-8s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Moi nguon du lieu co 1 file log rieng (yeu cau T08: "luu log rieng biet theo nguon")
SOURCE_LOGGERS = {
    "node_a": "node_a.log",     # So do cam bien (temperature, humidity, seq, mat goi)
    "node_b": "node_b.log",     # Trang thai dieu khien Node B: ACK, event, dong [DEBUG], ket noi USB
    "cloud": "cloud.log",       # MQTT CoreIOT: ket noi, publish, RPC request/response
    "local": "local_web.log",   # Thao tac tu giao dien Flask (T10)
    "ai": "ai.log",             # Ket qua suy luan AI cuc bo tren Gateway (T09)
}


def setup_logging(log_dir: Path, verbose: bool = False) -> None:
    """Tao logger theo nguon + gateway.log tong hop + console."""
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter(LOG_FORMAT, DATE_FORMAT)

    root = logging.getLogger("gw")
    root.setLevel(logging.DEBUG)
    root.handlers.clear()
    root.propagate = False

    all_handler = RotatingFileHandler(log_dir / "gateway.log", maxBytes=5_000_000,
                                      backupCount=3, encoding="utf-8")
    all_handler.setFormatter(fmt)
    all_handler.setLevel(logging.DEBUG)
    root.addHandler(all_handler)

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(console)

    for name, filename in SOURCE_LOGGERS.items():
        lg = logging.getLogger(f"gw.{name}")
        lg.setLevel(logging.DEBUG)
        lg.handlers.clear()
        h = RotatingFileHandler(log_dir / filename, maxBytes=5_000_000,
                                backupCount=3, encoding="utf-8")
        h.setFormatter(fmt)
        lg.addHandler(h)
        lg.propagate = True  # Van day len gateway.log + console

    # Werkzeug (Flask) qua on ao tren console -> chi ghi WARNING tro len
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
