"""Xu ly lenh giong noi tieng Viet cho IoT Gateway (N02 - Giong noi & Am thanh).

Chuan hoa van ban khong dau (de nhan dang on dinh ke ca khi ASR nhan sai dau),
phan tich y dinh (intent) va tra ve cau phan hoi tu nhien de trinh duyet doc ra loa (TTS).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def normalize_vi(text: str) -> str:
    """Bo dau tieng Viet, chuyen chu thuong, gon khoang trang."""
    s = unicodedata.normalize("NFD", text.lower().strip())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("đ", "d")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_ON_VERBS = ("bat", "mo", "khoi dong", "chay", "kich hoat", "turn on", "start")
_OFF_VERBS = ("tat", "ngat", "dung", "dong", "turn off", "stop")
_DEVICE_WORDS = ("lam mat", "quat", "dieu hoa", "may lanh", "den", "led", "cooling", "he thong")
_QUERY_WORDS = (
    "nhiet do", "do am", "bao nhieu", "trang thai", "tinh trang",
    "kiem tra", "bao cao", "phong", "ai", "status", "thong so",
)


def parse_voice_command(text: str) -> dict[str, Any]:
    """Phan tich cau noi -> {'intent': 'cooling_on'|'cooling_off'|'query_status'|'unknown', 'normalized': ...}."""
    norm = normalize_vi(text)
    if not norm:
        return {"intent": "unknown", "normalized": ""}

    has_device = any(w in norm for w in _DEVICE_WORDS)
    has_off = any(re.search(rf"\b{re.escape(v)}\b", norm) for v in _OFF_VERBS)
    has_on = any(re.search(rf"\b{re.escape(v)}\b", norm) for v in _ON_VERBS)
    has_query = any(w in norm for w in _QUERY_WORDS)
    is_question = any(w in norm for w in ("co dang", "hay", "khong", "bao nhieu", "kiem tra"))

    # Cau hoi nghi van (vd: "kiem tra he thong dang bat hay tat?") -> uu tien query_status
    if has_query and (is_question or (has_on and has_off)):
        return {"intent": "query_status", "normalized": norm}

    # Uu tien lenh tat/bat khi co tu khoa hanh dong (hoac noi gon "bat"/"tat")
    if has_off and (has_device or norm in _OFF_VERBS):
        return {"intent": "cooling_off", "normalized": norm}
    if has_on and (has_device or norm in _ON_VERBS):
        return {"intent": "cooling_on", "normalized": norm}
    if has_query:
        return {"intent": "query_status", "normalized": norm}

    return {"intent": "unknown", "normalized": norm}


def format_status_speech(snap: dict[str, Any]) -> str:
    """Tao cau tieng Viet tu nhien de loa doc tinh trang phong hien tai."""
    a = snap.get("node_a", {})
    b = snap.get("node_b", {})
    ai = snap.get("ai", {})

    parts: list[str] = []
    t, h = a.get("temperature"), a.get("humidity")
    if isinstance(t, (int, float)) and isinstance(h, (int, float)):
        parts.append(f"Nhiệt độ phòng hiện tại là {t:.1f} độ C, độ ẩm {h:.1f} phần trăm.")
    else:
        parts.append("Hiện chưa nhận được dữ liệu cảm biến từ Node A.")

    cs = b.get("cooling_state")
    if cs is True:
        parts.append("Thiết bị làm mát đang bật.")
    elif cs is False:
        parts.append("Thiết bị làm mát đang tắt.")

    label = ai.get("ai_label_vi")
    if label:
        parts.append(f"Hệ thống AI đánh giá môi trường đang ở mức {label.lower()}.")

    return " ".join(parts)
