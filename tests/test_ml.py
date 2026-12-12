import numpy as np
import pytest

from kavora.ml import gate
from kavora.ml.data import FEATURES, SCENARIOS, generate, records_to_matrix, to_record
from kavora.ml.drift import build_reference, compute_drift, psi
from kavora.ml.model import FraudModel, evaluate, train_model


def test_generator_shapes_and_fraud_rate():
    X, y = generate(20_000, "normal", seed=1)
    assert X.shape == (20_000, len(FEATURES))
    assert set(np.unique(y)) == {0, 1}
    assert abs(y.mean() - SCENARIOS["normal"]["fraud_rate"]) < 0.01


def test_generator_is_deterministic():
    a, ya = generate(500, "drift", seed=3)
    b, yb = generate(500, "drift", seed=3)
    assert np.array_equal(a, b) and np.array_equal(ya, yb)


def test_unknown_scenario_rejected():
    with pytest.raises(ValueError):
        generate(10, "nope")


def test_record_round_trip():
    X, _ = generate(50, "normal", seed=2)
    records = [to_record(row) for row in X]
    assert np.allclose(records_to_matrix(records), X)


def test_psi_identical_distributions_is_zero():
    assert psi([0.25, 0.25, 0.5], [0.25, 0.25, 0.5]) == pytest.approx(0.0, abs=1e-9)


def test_drift_detection_separates_scenarios():
    X_ref, _ = generate(20_000, "normal", seed=10)
    ref = build_reference(X_ref)
    stable = compute_drift(ref, generate(3_000, "normal", seed=11)[0])
    shifted = compute_drift(ref, generate(3_000, "drift", seed=12)[0])
    assert not stable["drifted"] and stable["max_psi"] < 0.1
    assert shifted["drifted"] and shifted["max_psi"] > 0.2
    assert "amount" in shifted["drifted_features"]


@pytest.fixture(scope="module")
def model() -> FraudModel:
    X, y = generate(15_000, "normal", seed=5)
    return train_model(X, y, seed=5)


def test_model_quality_on_normal_traffic(model):
    X, y = generate(6_000, "normal", seed=6)
    m = evaluate(model, X, y)
    assert m["pr_auc"] > 0.8
    assert m["recall"] > 0.7


def test_old_model_degrades_under_drift(model):
    X, y = generate(6_000, "drift", seed=7)
    assert evaluate(model, X, y)["recall"] < 0.5


def test_serialisation_round_trip(model):
    clone = FraudModel.from_bytes(model.to_bytes())
    X, _ = generate(100, "normal", seed=8)
    assert np.allclose(clone.predict_proba(X), model.predict_proba(X))


def test_risk_signals_explain_obvious_fraud(model):
    x = np.array([2500, 3, 600, 450, 12.0, 0, 0, 0, 1, 5, 3], dtype=float)
    signals = model.risk_signals(x)
    assert signals and any("distance" in s or "ratio" in s for s in signals)


def test_gate_promotes_only_when_better():
    champ = {"pr_auc": 0.80, "recall": 0.8}
    assert gate.decide({"pr_auc": 0.90, "recall": 0.8}, champ).promote
    assert not gate.decide({"pr_auc": 0.802, "recall": 0.8}, champ).promote  # below min delta
    assert not gate.decide({"pr_auc": 0.75, "recall": 0.8}, champ).promote
    assert gate.decide({"pr_auc": 0.9, "recall": 0.8}, None).promote


def test_gate_enforces_quality_floor():
    d = gate.decide({"pr_auc": 0.6, "recall": 0.4}, None)
    assert not d.promote and "minimum" in d.reason


def test_gate_sanity_metrics_used_for_floor():
    good_bench = {"pr_auc": 0.9, "recall": 0.8}
    d = gate.decide({"pr_auc": 0.65, "recall": 0.45}, {"pr_auc": 0.2, "recall": 0.1}, sanity=good_bench)
    assert d.promote
