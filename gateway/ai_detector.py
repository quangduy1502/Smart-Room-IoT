"""Bo phan tich & phat hien bat thuong bang AI cuc bo tren IoT Gateway (T09).

Load mo hinh scikit-learn da huan luyen (`gateway/ai/room_ai_model.joblib`),
thuc hien suy luan thoi gian thuc cho moi ban tin telemetry (temperature, humidity)
de phan loai trang thai moi truong va phat hien bat thuong (anomaly), sau do
tra ket qua de Gateway hien thi len Flask (T10) va gui len CoreIOT Cloud (T09).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("gw.ai")

DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "ai" / "room_ai_model.joblib"

LABEL_VI = {
    "COMFORTABLE": "Dễ chịu",
    "WARM_STUFFY": "Ấm / Ngột ngạt",
    "OVERHEAT": "Quá nhiệt",
    "ANOMALY": "Bất thường",
}


def compute_heat_index(temp_c: float, humi: float) -> float:
    """Chi so nhiet cam nhan (Heat Index - Steadman) theo do C."""
    t_f = temp_c * 9.0 / 5.0 + 32.0
    rh = max(0.0, min(100.0, humi))
    hi_f = 0.5 * (t_f + 61.0 + (t_f - 68.0) * 1.2 + rh * 0.094)
    if hi_f >= 80.0:
        hi_f = (
            -42.379
            + 2.04901523 * t_f
            + 10.14333127 * rh
            - 0.22475541 * t_f * rh
            - 0.00683783 * t_f * t_f
            - 0.05481717 * rh * rh
            + 0.00122874 * t_f * t_f * rh
            + 0.00085282 * t_f * rh * rh
            - 0.00000199 * t_f * t_f * rh * rh
        )
    return round((hi_f - 32.0) * 5.0 / 9.0, 2)


class RoomAIDetector:
    """Suy luan AI thoi gian thuc tren Gateway (thread-safe don gian)."""

    def __init__(self, model_path: Path = DEFAULT_MODEL_PATH) -> None:
        self.model_path = Path(model_path)
        self.enabled = False
        self.model_name = "Unavailable"
        self.accuracy: float | None = None
        self._pipeline: Any = None
        self._class_names: list[str] = list(LABEL_VI.keys())
        self._prev_temp: float | None = None
        self._load()

    def _load(self) -> None:
        if not self.model_path.exists():
            log.warning("Khong tim thay file model AI %s -> chay khong co T09 AI", self.model_path)
            return
        try:
            import joblib
            bundle = joblib.load(self.model_path)
            self._pipeline = bundle["pipeline"]
            self._class_names = list(bundle["class_names"])
            self.model_name = str(bundle.get("model_name", "RandomForestClassifier"))
            self.accuracy = bundle.get("accuracy")
            self.enabled = True
            log.info("Da tai mo hinh AI T09: %s (acc=%s, file=%s)",
                     self.model_name, self.accuracy, self.model_path.name)
        except Exception as exc:
            log.warning("Khong the tai mo hinh AI (%s) -> bo qua T09 AI", exc)
            self.enabled = False

    def reset_history(self) -> None:
        self._prev_temp = None

    def predict(self, temperature: float, humidity: float) -> dict[str, Any] | None:
        """Phan tich 1 mau (temperature, humidity) -> tra dict ket qua AI."""
        if not self.enabled or self._pipeline is None:
            return None

        temp = float(temperature)
        humi = float(humidity)
        temp_delta = 0.0 if self._prev_temp is None else round(temp - self._prev_temp, 2)
        self._prev_temp = temp
        heat_index = compute_heat_index(temp, humi)

        t0 = time.perf_counter()
        probs = self._pipeline.predict_proba([[temp, humi, temp_delta, heat_index]])[0]
        infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        idx = int(max(range(len(probs)), key=lambda i: probs[i]))
        status = self._class_names[idx]
        confidence = round(float(probs[idx]) * 100.0, 1)
        is_anomaly = status in ("OVERHEAT", "ANOMALY")

        return {
            "ai_status": status,
            "ai_label_vi": LABEL_VI.get(status, status),
            "ai_anomaly": is_anomaly,
            "ai_confidence": confidence,
            "ai_heat_index": heat_index,
            "ai_temp_delta": temp_delta,
            "ai_inference_ms": infer_ms,
            "model_name": self.model_name,
            "model_accuracy": self.accuracy,
        }
