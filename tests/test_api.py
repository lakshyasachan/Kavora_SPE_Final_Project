import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from kavora.ml.data import generate, to_record

SAFE = {
    "amount": 42.5, "hour": 14, "distance_from_home_km": 3.2, "distance_from_last_txn_km": 0.8,
    "ratio_to_median_purchase": 0.9, "repeat_retailer": True, "used_chip": True, "used_pin": True,
    "online_order": False, "txn_count_1h": 1, "merchant_category": "grocery",
}
FRAUD = {
    "amount": 1890, "hour": 3, "distance_from_home_km": 412, "distance_from_last_txn_km": 380,
    "ratio_to_median_purchase": 9.4, "repeat_retailer": False, "used_chip": False, "used_pin": False,
    "online_order": True, "txn_count_1h": 4, "merchant_category": "electronics",
}


@pytest.fixture()
def client(api_env):
    from kavora.api.main import app

    with TestClient(app) as c:
        yield c


def test_health(client):
    assert client.get("/health/live").json()["status"] == "alive"
    assert client.get("/health/ready").status_code == 200


def test_info_exposes_release(client):
    info = client.get("/api/v1/info").json()
    assert {"version", "build", "commit", "pod", "model_version"} <= info.keys()


def test_predict_safe_and_fraud(client):
    safe = client.post("/api/v1/predict", json=SAFE).json()
    fraud = client.post("/api/v1/predict", json=FRAUD).json()
    assert safe["is_fraud"] is False and safe["risk_level"] == "low"
    assert fraud["is_fraud"] is True and fraud["risk_level"] == "high"
    assert fraud["risk_signals"], "flagged transactions must be explained"
    assert 0 <= fraud["fraud_probability"] <= 1


def test_predict_validation(client):
    bad = {**SAFE, "merchant_category": "casino"}
    assert client.post("/api/v1/predict", json=bad).status_code == 422
    assert client.post("/api/v1/predict", json={**SAFE, "amount": -5}).status_code == 422


def test_feedback_and_dashboard(client):
    X, y = generate(60, "normal", seed=3)
    ids = []
    for row in X:
        r = client.post("/api/v1/predict", json=to_record(row)).json()
        ids.append(r["transaction_id"])
    time.sleep(0.8)  # let the batch writer flush
    resp = client.post("/api/v1/feedback", json={"labels": [{"transaction_id": i, "label": int(l)} for i, l in zip(ids, y)]})
    assert resp.json()["received"] == 60
    d = client.get("/api/v1/dashboard").json()
    assert d["stats"]["transactions_60s"] >= 60
    assert d["stats"]["performance"]["labelled"] >= 60
    assert len(d["transactions"]) > 0
    assert d["timeseries"]


def test_simulator_control_round_trip(client):
    body = {"enabled": True, "scenario": "drift", "rate": 25}
    assert client.put("/api/v1/simulator", json=body).json() == body
    assert client.get("/api/v1/simulator").json()["scenario"] == "drift"
    assert client.put("/api/v1/simulator", json={**body, "scenario": "bogus"}).status_code == 422


def test_admin_endpoints_require_token(client):
    assert client.post("/api/v1/admin/retrain").status_code == 401
    ok = client.post("/api/v1/admin/retrain", headers={"X-Admin-Token": "test-token"})
    assert ok.status_code == 200


def test_monitor_bootstraps_and_pods_hot_swap(client, api_env):
    """Release import registers v1; the serving pod hot-swaps to it without restart."""
    from kavora.api.main import app
    from kavora.config import get_settings
    from kavora.monitor import Monitor

    ctx = app.state.ctx
    assert ctx.models.version == 0  # bundled, not yet registered
    mon = Monitor(get_settings(), ctx.engine, ctx.registry)
    mon.import_bundled_model()
    assert ctx.registry.champion_version() == 1
    deadline = time.time() + 5
    while ctx.models.version != 1 and time.time() < deadline:
        time.sleep(0.1)
    assert ctx.models.version == 1
    mon.import_bundled_model()  # idempotent
    assert len(ctx.registry.list()) == 1


def test_drift_triggers_retrain_and_promotion(client, api_env, monkeypatch):
    """End-to-end self-healing loop: drifted traffic -> retrain -> gate -> promote."""
    from kavora.api.main import app
    from kavora.config import get_settings
    from kavora.monitor import Monitor

    monkeypatch.setenv("DRIFT_MIN_SAMPLES", "200")
    monkeypatch.setenv("RETRAIN_MIN_FRAUDS", "20")
    get_settings.cache_clear()
    ctx = app.state.ctx
    mon = Monitor(get_settings(), ctx.engine, ctx.registry)
    mon.import_bundled_model()

    X, y = generate(900, "drift", seed=21)
    ids = [client.post("/api/v1/predict", json=to_record(row)).json()["transaction_id"] for row in X]
    time.sleep(0.8)
    client.post("/api/v1/feedback", json={"labels": [{"transaction_id": i, "label": int(l)} for i, l in zip(ids, y)]})

    report = mon.cycle()
    assert report["drifted"]
    models = ctx.registry.list()
    assert len(models) == 2
    newest = models[0]
    assert newest["source"].startswith("retrain:")
    assert newest["status"] == "champion", newest["decision"]
    assert np.isfinite(newest["metrics"]["evaluation"]["challenger"]["pr_auc"])
