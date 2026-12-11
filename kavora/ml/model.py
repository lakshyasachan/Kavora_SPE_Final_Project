"""Fraud model: training, evaluation, explanation and (de)serialisation."""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import datetime, timezone

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score
from sklearn.model_selection import train_test_split

from kavora.ml.data import BINARY_FEATURES, CATEGORIES, FEATURES
from kavora.ml.drift import build_reference

CONTINUOUS = ("amount", "distance_from_home_km", "distance_from_last_txn_km", "ratio_to_median_purchase", "txn_count_1h")
DISCRETE = ("hour", "merchant_category", *BINARY_FEATURES)

_PRETTY = {
    "amount": "amount",
    "distance_from_home_km": "distance from home",
    "distance_from_last_txn_km": "distance from previous purchase",
    "ratio_to_median_purchase": "ratio to customer's median purchase",
    "txn_count_1h": "transactions in the last hour",
    "repeat_retailer": "repeat retailer",
    "used_chip": "chip used",
    "used_pin": "PIN used",
    "online_order": "online order",
}


@dataclass
class FraudModel:
    estimator: HistGradientBoostingClassifier
    threshold: float
    reference: dict
    explain_profile: dict
    metrics: dict = field(default_factory=dict)
    trained_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    training_summary: dict = field(default_factory=dict)
    version: int | None = None
    source: str = "bundled"

    # ---- inference -------------------------------------------------------
    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        return self.estimator.predict_proba(np.asarray(X, dtype=float))[:, 1]

    def risk_signals(self, x: np.ndarray, top: int = 3) -> list[str]:
        """Human-readable reasons: features where this transaction is unusual
        compared with genuine customers, or values with a high fraud lift."""
        found: list[tuple[float, str]] = []
        for name in CONTINUOUS:
            i = FEATURES.index(name)
            pct = self.explain_profile["percentiles"][name]
            rank = float(np.searchsorted(pct, x[i], side="right"))  # 0..101
            if rank >= 96:
                share = min(rank, 99)
                value = f"{x[i]:,.0f}" if name != "ratio_to_median_purchase" else f"{x[i]:.1f}x"
                found.append((rank / 100, f"{_PRETTY[name]} {value} exceeds {share:.0f}% of genuine customers"))
        for name in DISCRETE:
            i = FEATURES.index(name)
            lift = self.explain_profile["lift"][name].get(str(int(x[i])), 1.0)
            if lift >= 2.0:
                if name == "merchant_category":
                    label = f"merchant '{CATEGORIES[int(x[i])]}'"
                elif name == "hour":
                    label = f"time {int(x[i]):02d}:00"
                else:
                    label = (_PRETTY[name] if x[i] else f"no {_PRETTY[name]}")
                found.append((min(lift / 10, 0.95), f"{label} - {lift:.1f}x the usual fraud rate"))
        found.sort(key=lambda t: -t[0])
        return [msg for _, msg in found[:top]]

    # ---- persistence -----------------------------------------------------
    def to_bytes(self) -> bytes:
        buf = io.BytesIO()
        joblib.dump(self, buf, compress=3)
        return buf.getvalue()

    @staticmethod
    def from_bytes(blob: bytes) -> "FraudModel":
        return joblib.load(io.BytesIO(blob))

    def summary(self) -> dict:
        return {
            "version": self.version,
            "source": self.source,
            "threshold": round(self.threshold, 4),
            "trained_at": self.trained_at,
            "metrics": self.metrics,
            "training_summary": self.training_summary,
        }


def _explain_profile(X: np.ndarray, y: np.ndarray) -> dict:
    legit = X[y == 0]
    base_rate = max(y.mean(), 1e-6)
    percentiles = {
        name: np.percentile(legit[:, FEATURES.index(name)], np.arange(0, 101)).tolist() for name in CONTINUOUS
    }
    lift: dict[str, dict[str, float]] = {}
    for name in DISCRETE:
        col = X[:, FEATURES.index(name)]
        lift[name] = {}
        for v in np.unique(col):
            mask = col == v
            if mask.sum() >= 50:
                lift[name][str(int(v))] = round(float(y[mask].mean() / base_rate), 2)
    return {"percentiles": percentiles, "lift": lift}


def _best_threshold(y: np.ndarray, p: np.ndarray) -> float:
    precision, recall, thresholds = precision_recall_curve(y, p)
    f1 = 2 * precision[:-1] * recall[:-1] / np.clip(precision[:-1] + recall[:-1], 1e-9, None)
    return float(thresholds[int(np.argmax(f1))]) if len(thresholds) else 0.5


def train_model(
    X: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray | None = None,
    seed: int = 42,
    reference_X: np.ndarray | None = None,
    source: str = "bundled",
) -> FraudModel:
    """Fit a gradient-boosted tree model and tune its decision threshold for F1."""
    idx = np.arange(len(y))
    tr, va = train_test_split(idx, test_size=0.2, stratify=y, random_state=seed)
    # merchant_category stays integer-coded: native categorical support adds a
    # per-call preprocessing step that makes single-row scoring ~3x slower for
    # no measurable accuracy gain (PR-AUC 0.919 vs 0.921 on the benchmark).
    est = HistGradientBoostingClassifier(
        categorical_features=None,
        max_iter=250,
        learning_rate=0.08,
        max_leaf_nodes=31,
        l2_regularization=1.0,
        early_stopping=False,
        random_state=seed,
    )
    est.fit(X[tr], y[tr], sample_weight=None if sample_weight is None else sample_weight[tr])
    threshold = _best_threshold(y[va], est.predict_proba(X[va])[:, 1])
    model = FraudModel(
        estimator=est,
        threshold=threshold,
        reference=build_reference(X if reference_X is None else reference_X),
        explain_profile=_explain_profile(X, y),
        source=source,
        training_summary={"rows": int(len(y)), "frauds": int(y.sum()), "fraud_rate": round(float(y.mean()), 4)},
    )
    return model


def evaluate(model: FraudModel, X: np.ndarray, y: np.ndarray) -> dict:
    p = model.predict_proba(X)
    pred = p >= model.threshold
    tp = int(np.sum(pred & (y == 1)))
    fp = int(np.sum(pred & (y == 0)))
    fn = int(np.sum(~pred & (y == 1)))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    both_classes = 0 < y.sum() < len(y)
    return {
        "pr_auc": round(float(average_precision_score(y, p)), 4) if both_classes else None,
        "roc_auc": round(float(roc_auc_score(y, p)), 4) if both_classes else None,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "n": int(len(y)),
        "positives": int(y.sum()),
    }
