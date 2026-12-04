"""Huan luyen mo hinh AI cuc bo cho IoT Gateway (T09).

Bai toan:
  Phan loai trang thai moi truong phong hoc & phat hien bat thuong (Anomaly Detection)
  tu chuoi du lieu nhiet do + do am theo thoi gian thuc tren Laptop Gateway.

Dac trung dau vao (4 features):
  1. temperature  (degC)
  2. humidity     (% RH)
  3. temp_delta   (degC thay doi so voi mau truoc do)
  4. heat_index   (degC - chi so nhiet cam nhan Steadman)

4 lop (classes):
  0: COMFORTABLE  - De chiu (22..28.5 C, 35..68% RH, on dinh)
  1: WARM_STUFFY  - Am / Ngot ngat (28.5..32 C hoac do am cao > 72%)
  2: OVERHEAT     - Qua nhiet (> 32 C)
  3: ANOMALY      - Bat thuong (nhiet do nhay dot bien |delta| >= 2.5 C hoac loi cam bien ngoai dai)

Chay:
  python gateway/ai/train_model.py
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

AI_DIR = Path(__file__).resolve().parent
REPO_ROOT = AI_DIR.parent.parent
MODEL_PATH = AI_DIR / "room_ai_model.joblib"
METRICS_PATH = AI_DIR / "metrics.json"
LAB_MODBUS_LOG = REPO_ROOT / "tests" / "logs" / "20261127_111553_modbus_50.log"

CLASS_NAMES = ["COMFORTABLE", "WARM_STUFFY", "OVERHEAT", "ANOMALY"]
FEATURE_NAMES = ["temperature", "humidity", "temp_delta", "heat_index"]


def compute_heat_index(temp_c: float, humi: float) -> float:
    """Tinh chi so nhiet cam nhan (Heat Index - Steadman) theo do C."""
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


def load_real_lab_samples() -> list[tuple[float, float, float]]:
    """Doc cac mau thuc nghiem tu log Modbus RS485 tai Lab (neu co)."""
    samples: list[tuple[float, float, float]] = []
    if not LAB_MODBUS_LOG.exists():
        return samples
    pattern = re.compile(r"T=([0-9.]+).*H=([0-9.]+)")
    prev_t: float | None = None
    for line in LAB_MODBUS_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
        m = pattern.search(line)
        if not m:
            continue
        t = float(m.group(1))
        h = float(m.group(2))
        dt = 0.0 if prev_t is None else round(t - prev_t, 2)
        prev_t = t
        samples.append((t, h, dt))
    return samples


def build_dataset(seed: int = 42, samples_per_class: int = 300) -> tuple[np.ndarray, np.ndarray, int]:
    """Tao tap du lieu 1200 mau (ket hop mau Lab that + phan bo phong hoc co nhieu cam bien)."""
    rng = np.random.default_rng(seed)
    X_rows: list[list[float]] = []
    y_rows: list[int] = []

    def add(t: float, h: float, dt: float, label: int, noisy: bool = True) -> None:
        # Mo phong sai so do cua cam bien PR-300BYH-WS-N01 (~ +/-0.3 C, +/-1.5% RH)
        if noisy:
            t_obs = t + float(rng.normal(0.0, 0.28))
            h_obs = float(np.clip(h + float(rng.normal(0.0, 1.4)), 0.0, 100.0))
        else:
            t_obs, h_obs = t, h
        X_rows.append([round(t_obs, 2), round(h_obs, 2), round(dt, 2), compute_heat_index(t_obs, h_obs)])
        y_rows.append(label)

    # 1. Lop 0: COMFORTABLE (bao gom cac mau that do tai Lab ~27.9-28.0 C, 41-43% RH)
    real_samples = load_real_lab_samples()
    for t, h, dt in real_samples:
        add(t, h, dt, 0, noisy=False)
    remain_0 = max(0, samples_per_class - len(real_samples))
    for _ in range(remain_0):
        t = float(rng.uniform(21.5, 28.4))
        h = float(rng.uniform(35.0, 68.0))
        dt = float(rng.normal(0.0, 0.25))
        dt = float(np.clip(dt, -1.0, 1.0))
        add(t, h, dt, 0)

    # 2. Lop 1: WARM_STUFFY (am 28.6..31.9 C hoac do am cao 72..88%)
    for i in range(samples_per_class):
        if i % 3 == 0:
            # Nhiet do binh thuong nhung do am cao (ngot ngat)
            t = float(rng.uniform(25.5, 31.8))
            h = float(rng.uniform(72.0, 88.0))
        else:
            t = float(rng.uniform(28.6, 31.9))
            h = float(rng.uniform(38.0, 75.0))
        dt = float(np.clip(rng.normal(0.1, 0.35), -1.2, 1.4))
        add(t, h, dt, 1)

    # 3. Lop 2: OVERHEAT (qua nhiet > 32.1 C, on dinh hoac tang tu tu)
    for _ in range(samples_per_class):
        t = float(rng.uniform(32.1, 41.5))
        h = float(rng.uniform(30.0, 85.0))
        dt = float(np.clip(rng.normal(0.2, 0.45), -1.4, 1.8))
        add(t, h, dt, 2)

    # 4. Lop 3: ANOMALY (nhiet do nhay dot bien hoac ngoai nguong vat ly phong hoc)
    for i in range(samples_per_class):
        mode = i % 3
        if mode == 0:
            # Tang/giam dot bien |delta| >= 2.5 C trong 1 chu ky
            t = float(rng.uniform(22.0, 39.0))
            h = float(rng.uniform(30.0, 85.0))
            sign = 1.0 if rng.random() > 0.35 else -1.0
            dt = sign * float(rng.uniform(2.5, 9.0))
        elif mode == 1:
            # Nhiet do cuc doan (chay / loi cam bien)
            t = float(rng.uniform(45.5, 70.0)) if rng.random() > 0.4 else float(rng.uniform(0.0, 14.5))
            h = float(rng.uniform(20.0, 90.0))
            dt = float(rng.uniform(-2.0, 3.0))
        else:
            # Do am bat thuong (loi cam bien hoac ngung tu nuoc)
            t = float(rng.uniform(20.0, 36.0))
            h = float(rng.uniform(0.0, 14.0)) if rng.random() > 0.5 else float(rng.uniform(95.0, 100.0))
            dt = float(rng.normal(0.0, 0.5))
        add(t, h, dt, 3)

    return np.array(X_rows, dtype=np.float64), np.array(y_rows, dtype=np.int64), len(real_samples)


def train_and_export() -> dict:
    X, y, real_count = build_dataset(seed=42, samples_per_class=300)
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, stratify=y, random_state=42
    )

    pipeline = Pipeline([
        ("scaler", StandardScaler()),
        ("clf", RandomForestClassifier(
            n_estimators=60,
            max_depth=8,
            min_samples_leaf=2,
            random_state=42,
        )),
    ])
    pipeline.fit(X_train, y_train)

    y_pred = pipeline.predict(X_test)
    acc = float(accuracy_score(y_test, y_pred))
    f1 = float(f1_score(y_test, y_pred, average="macro"))
    cm = confusion_matrix(y_test, y_pred).tolist()
    report = classification_report(y_test, y_pred, target_names=CLASS_NAMES, output_dict=True)

    # Do thoi gian suy luan trung binh tren 100 lan goi don le (nhu luc Gateway chay that)
    sample = X_test[:1]
    t0 = time.perf_counter()
    for _ in range(100):
        pipeline.predict_proba(sample)
    avg_infer_ms = (time.perf_counter() - t0) * 1000.0 / 100.0

    bundle = {
        "pipeline": pipeline,
        "class_names": CLASS_NAMES,
        "feature_names": FEATURE_NAMES,
        "model_name": "RandomForestClassifier (n=60, depth=8)",
        "accuracy": round(acc, 4),
        "macro_f1": round(f1, 4),
    }
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, MODEL_PATH, compress=3)
    model_size_kb = round(MODEL_PATH.stat().st_size / 1024.0, 2)

    metrics = {
        "model_name": bundle["model_name"],
        "features": FEATURE_NAMES,
        "classes": CLASS_NAMES,
        "dataset": {
            "total_samples": int(len(y)),
            "real_lab_samples": real_count,
            "train_samples": int(len(y_train)),
            "test_samples": int(len(y_test)),
        },
        "accuracy": round(acc, 4),
        "macro_f1": round(f1, 4),
        "confusion_matrix": cm,
        "model_size_kb": model_size_kb,
        "avg_inference_ms": round(avg_infer_ms, 3),
        "per_class": {
            cls: {
                "precision": round(report[cls]["precision"], 4),
                "recall": round(report[cls]["recall"], 4),
                "f1": round(report[cls]["f1-score"], 4),
                "support": int(report[cls]["support"]),
            }
            for cls in CLASS_NAMES
        },
    }
    METRICS_PATH.write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")

    print("=== T09 AI Model Training Complete ===")
    print(f"Dataset   : {len(y)} samples ({real_count} real lab + {len(y) - real_count} calibrated), 80/20 split")
    print(f"Accuracy  : {acc * 100:.2f}% | Macro-F1: {f1 * 100:.2f}%")
    print(f"Model     : {MODEL_PATH} ({model_size_kb} KB)")
    print(f"Inference : {avg_infer_ms:.3f} ms / sample")
    print("Confusion Matrix (rows=true, cols=pred):")
    for name, row in zip(CLASS_NAMES, cm):
        print(f"  {name:12s}: {row}")
    return metrics


if __name__ == "__main__":
    train_and_export()
