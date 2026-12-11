"""Synthetic card-transaction generator.

Real bank data cannot be shared, so Kavora simulates it. Two behavioural
regimes are modelled:

* ``normal`` - everyday spending; fraud is mostly card-not-present theft
  (far from home, online, unusually large relative to the customer's median).
* ``drift``  - holiday season plus a new *card-skimming ring*: genuine
  customers spend more and later in the day, while fraud now happens
  in-person with cloned chip cards, close to home, in the small hours, with
  bursts of transactions. A model trained only on ``normal`` misses most of it.

Feature order is fixed and shared by training, serving and drift detection.
"""
from __future__ import annotations

import numpy as np

CATEGORIES = [
    "grocery",
    "restaurant",
    "fuel",
    "electronics",
    "travel",
    "fashion",
    "entertainment",
    "digital_services",
]

FEATURES = [
    "amount",
    "hour",
    "distance_from_home_km",
    "distance_from_last_txn_km",
    "ratio_to_median_purchase",
    "repeat_retailer",
    "used_chip",
    "used_pin",
    "online_order",
    "txn_count_1h",
    "merchant_category",
]
CAT_INDEX = FEATURES.index("merchant_category")
BINARY_FEATURES = ("repeat_retailer", "used_chip", "used_pin", "online_order")
INTEGER_FEATURES = ("hour", "txn_count_1h")


def _norm(weights: list[float]) -> np.ndarray:
    w = np.asarray(weights, dtype=float)
    return w / w.sum()


# hour-of-day profiles (index 0 = midnight)
_DAY = _norm([1, .6, .4, .3, .3, .5, 1, 2, 3.5, 4.5, 5, 5.5, 6, 6, 5.5, 5.5, 6, 6.5, 7, 6.5, 5, 4, 3, 2])
_FRAUD_ANYTIME = _norm([3, 3, 3, 2.5, 2, 2, 2, 2.5, 3, 3.5, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 3.5, 3])
_EVENING = _norm([1.5, 1, .6, .4, .3, .4, .8, 1.5, 2.5, 3.5, 4, 4.5, 5, 5, 5, 5.5, 6, 7, 8, 8.5, 8, 7, 5, 3])
_SMALL_HOURS = _norm([6, 9, 10, 9, 6, 3, 1, .5, .5, .5, .5, .5, .5, .5, .5, .5, .5, .5, .5, .5, 1, 1.5, 2.5, 4])

SCENARIOS: dict[str, dict] = {
    "normal": {
        "fraud_rate": 0.04,
        "camouflage": 0.12,
        "legit": dict(
            amount=(3.6, 0.9), hours=_DAY, dist_home=(1.5, 1.0), dist_last=(0.5, 1.0), ratio=(0.0, 0.45),
            repeat=0.88, chip=0.65, pin=0.35, online=0.30, velocity=1.2,
            cats=_norm([25, 20, 12, 8, 5, 12, 10, 8]),
        ),
        "fraud": dict(
            amount=(5.0, 1.0), hours=_FRAUD_ANYTIME, dist_home=(3.8, 1.2), dist_last=(2.8, 1.2), ratio=(1.3, 0.6),
            repeat=0.25, chip=0.15, pin=0.05, online=0.75, velocity=2.0,
            cats=_norm([3, 3, 4, 30, 20, 10, 5, 25]),
        ),
    },
    "drift": {
        "fraud_rate": 0.06,
        "camouflage": 0.05,
        "legit": dict(
            amount=(4.2, 0.9), hours=_EVENING, dist_home=(2.0, 1.1), dist_last=(0.9, 1.0), ratio=(0.3, 0.5),
            repeat=0.75, chip=0.55, pin=0.25, online=0.55, velocity=1.8,
            cats=_norm([18, 15, 8, 16, 10, 18, 9, 6]),
        ),
        "fraud": dict(
            amount=(4.4, 0.6), hours=_SMALL_HOURS, dist_home=(1.4, 0.9), dist_last=(0.6, 0.9), ratio=(0.4, 0.4),
            repeat=0.7, chip=0.92, pin=0.65, online=0.08, velocity=6.0,
            cats=_norm([20, 2, 30, 30, 2, 6, 5, 5]),
        ),
    },
}
SCENARIO_NAMES = tuple(SCENARIOS)


def _sample(n: int, p: dict, rng: np.random.Generator) -> np.ndarray:
    X = np.empty((n, len(FEATURES)), dtype=float)
    if n == 0:
        return X
    X[:, 0] = np.round(np.clip(rng.lognormal(*p["amount"], n), 0.5, 50_000), 2)
    X[:, 1] = rng.choice(24, n, p=p["hours"])
    X[:, 2] = np.round(rng.lognormal(*p["dist_home"], n), 2)
    X[:, 3] = np.round(rng.lognormal(*p["dist_last"], n), 2)
    X[:, 4] = np.round(rng.lognormal(*p["ratio"], n), 3)
    X[:, 5] = rng.random(n) < p["repeat"]
    X[:, 6] = rng.random(n) < p["chip"]
    X[:, 7] = rng.random(n) < p["pin"]
    X[:, 8] = rng.random(n) < p["online"]
    X[:, 9] = rng.poisson(p["velocity"], n)
    X[:, 10] = rng.choice(len(CATEGORIES), n, p=p["cats"])
    return X


def generate(
    n: int,
    scenario: str = "normal",
    seed: int | None = None,
    rng: np.random.Generator | None = None,
    fraud_rate: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(X, y)`` with ``n`` transactions from the given scenario."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; expected one of {SCENARIO_NAMES}")
    rng = rng or np.random.default_rng(seed)
    spec = SCENARIOS[scenario]
    rate = spec["fraud_rate"] if fraud_rate is None else fraud_rate
    n_fraud = int(rng.binomial(n, rate))
    n_camo = int(round(n_fraud * spec["camouflage"]))
    legit = _sample(n - n_fraud, spec["legit"], rng)
    fraud = _sample(n_fraud - n_camo, spec["fraud"], rng)
    # camouflaged fraud looks like a genuine purchase apart from a burst of activity
    camo = _sample(n_camo, spec["legit"], rng)
    camo[:, 9] += rng.poisson(2, n_camo)
    X = np.vstack([legit, fraud, camo])
    y = np.concatenate([np.zeros(len(legit), int), np.ones(n_fraud, int)])
    order = rng.permutation(n)
    return X[order], y[order]


def reference_dataset(n: int = 60_000, seed: int = 42) -> tuple[np.ndarray, np.ndarray]:
    """Historical training data (the 'feature store' snapshot)."""
    return generate(n, "normal", seed=seed)


def benchmark_dataset(n: int = 20_000, seed: int = 2024) -> tuple[np.ndarray, np.ndarray]:
    """Fixed hold-out set used to compare every model on equal terms."""
    return generate(n, "normal", seed=seed)


def to_record(row: np.ndarray) -> dict:
    """Convert one feature row to the JSON payload accepted by the API."""
    rec: dict = {}
    for i, name in enumerate(FEATURES):
        v = row[i]
        if name == "merchant_category":
            rec[name] = CATEGORIES[int(v)]
        elif name in BINARY_FEATURES:
            rec[name] = bool(v)
        elif name in INTEGER_FEATURES:
            rec[name] = int(v)
        else:
            rec[name] = float(v)
    return rec


def records_to_matrix(records: list[dict]) -> np.ndarray:
    X = np.empty((len(records), len(FEATURES)), dtype=float)
    cat_lookup = {c: i for i, c in enumerate(CATEGORIES)}
    for r, rec in enumerate(records):
        for i, name in enumerate(FEATURES):
            v = rec[name]
            X[r, i] = cat_lookup[v] if name == "merchant_category" else float(v)
    return X
