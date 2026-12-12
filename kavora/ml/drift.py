"""Data-drift detection with the Population Stability Index (PSI).

For every feature the training distribution is summarised as bin proportions
(deciles for continuous features, category frequencies for discrete ones).
Live traffic is binned the same way and compared:

    PSI = sum((actual - expected) * ln(actual / expected))

Rule of thumb used in credit-risk modelling: < 0.1 stable, 0.1-0.2 moderate,
> 0.2 significant shift.
"""
from __future__ import annotations

import numpy as np

from kavora.ml.data import BINARY_FEATURES, CATEGORIES, FEATURES

N_BINS = 10
EPS = 1e-4


def _discrete_values(name: str) -> list[int] | None:
    if name == "merchant_category":
        return list(range(len(CATEGORIES)))
    if name in BINARY_FEATURES:
        return [0, 1]
    if name == "hour":
        return list(range(24))
    return None


def _proportions_numeric(col: np.ndarray, edges: list[float]) -> np.ndarray:
    idx = np.searchsorted(np.asarray(edges), col, side="right")
    counts = np.bincount(idx, minlength=len(edges) + 1).astype(float)
    return counts / max(len(col), 1)


def _proportions_discrete(col: np.ndarray, values: list[int]) -> np.ndarray:
    counts = np.array([(col == v).sum() for v in values], dtype=float)
    return counts / max(len(col), 1)


def build_reference(X: np.ndarray) -> dict:
    ref: dict = {}
    for i, name in enumerate(FEATURES):
        col = X[:, i]
        values = _discrete_values(name)
        if values is not None:
            ref[name] = {"type": "discrete", "values": values, "props": _proportions_discrete(col, values).tolist()}
        else:
            edges = np.unique(np.quantile(col, np.linspace(0, 1, N_BINS + 1)[1:-1])).tolist()
            ref[name] = {"type": "numeric", "edges": edges, "props": _proportions_numeric(col, edges).tolist()}
    return ref


def psi(expected: np.ndarray, actual: np.ndarray) -> float:
    e = np.clip(np.asarray(expected, float), EPS, None)
    a = np.clip(np.asarray(actual, float), EPS, None)
    return float(np.sum((a - e) * np.log(a / e)))


def compute_drift(reference: dict, X: np.ndarray, threshold: float = 0.2) -> dict:
    scores: dict[str, float] = {}
    for i, name in enumerate(FEATURES):
        spec = reference.get(name)
        if not spec:
            continue
        col = X[:, i]
        if spec["type"] == "discrete":
            actual = _proportions_discrete(col, spec["values"])
        else:
            actual = _proportions_numeric(col, spec["edges"])
        scores[name] = round(psi(spec["props"], actual), 4)
    drifted = sorted((f for f, s in scores.items() if s > threshold), key=lambda f: -scores[f])
    max_psi = max(scores.values()) if scores else 0.0
    return {
        "psi": scores,
        "max_psi": round(max_psi, 4),
        "threshold": threshold,
        "drifted_features": drifted,
        # require broad evidence (or one extreme feature) so noise never triggers a retrain
        "drifted": len(drifted) >= 2 or max_psi > 2.5 * threshold,
        "n_samples": int(len(X)),
    }
