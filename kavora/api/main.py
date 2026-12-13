"""Kavora real-time fraud scoring API + live control-room dashboard."""
from __future__ import annotations

import hmac
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import anyio.to_thread
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.engine import Engine

from kavora import analytics
from kavora.config import Settings, get_settings
from kavora.db import get_control, init_db, make_engine, ping, record_event, recent_events, set_control, utcnow
from kavora.batcher import MicroBatcher
from kavora.logging_setup import setup_logging
from kavora.ml.data import CATEGORIES, SCENARIO_NAMES, records_to_matrix
from kavora.model_service import ModelService
from kavora.registry import ModelRegistry
from kavora.vault import SecretStore, resolve_admin_token, resolve_database_url
from kavora.writer import TransactionWriter, apply_feedback

STATIC_DIR = Path(__file__).parent / "static"
log = logging.getLogger("kavora.api")

DEFAULT_SIMULATOR = {"enabled": True, "scenario": "normal", "rate": 8.0}


# ---------------------------------------------------------------------------- schemas
class TransactionIn(BaseModel):
    transaction_id: str | None = Field(default=None, max_length=40)
    amount: float = Field(gt=0, le=1_000_000, description="Transaction amount")
    hour: int = Field(ge=0, le=23, description="Local hour of day")
    distance_from_home_km: float = Field(ge=0, le=20_000)
    distance_from_last_txn_km: float = Field(ge=0, le=20_000)
    ratio_to_median_purchase: float = Field(ge=0, le=10_000)
    repeat_retailer: bool
    used_chip: bool
    used_pin: bool
    online_order: bool
    txn_count_1h: int = Field(ge=0, le=1_000)
    merchant_category: str

    @field_validator("merchant_category")
    @classmethod
    def _known_category(cls, v: str) -> str:
        if v not in CATEGORIES:
            raise ValueError(f"merchant_category must be one of {CATEGORIES}")
        return v


class ScoreOut(BaseModel):
    transaction_id: str
    fraud_probability: float
    is_fraud: bool
    risk_level: Literal["low", "medium", "high"]
    risk_signals: list[str]
    threshold: float
    model_version: int
    served_by: str
    latency_ms: float


class FeedbackItem(BaseModel):
    transaction_id: str
    label: Literal[0, 1]


class FeedbackIn(BaseModel):
    labels: list[FeedbackItem] = Field(max_length=5000)


class SimulatorIn(BaseModel):
    enabled: bool = True
    scenario: str = "normal"
    rate: float = Field(default=8.0, ge=0, le=400)

    @field_validator("scenario")
    @classmethod
    def _known_scenario(cls, v: str) -> str:
        if v not in SCENARIO_NAMES:
            raise ValueError(f"scenario must be one of {SCENARIO_NAMES}")
        return v


# ---------------------------------------------------------------------------- app state
@dataclass
class Context:
    settings: Settings
    engine: Engine
    registry: ModelRegistry
    models: ModelService
    batcher: MicroBatcher
    writer: TransactionWriter
    admin_token: str
    started_at: datetime


def get_ctx(request: Request) -> Context:
    return request.app.state.ctx


def require_admin(ctx: Context = Depends(get_ctx), x_admin_token: str = Header(default="")) -> None:
    if not ctx.admin_token or not hmac.compare_digest(x_admin_token.encode(), ctx.admin_token.encode()):
        raise HTTPException(status_code=401, detail="invalid admin token (stored in Vault: secret/kavora/api)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings, "kavora-api")
    # Few worker threads: scoring is CPU-bound under the GIL, so 40 concurrent
    # threads only add contention. Extra requests wait cheaply on the event loop.
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.worker_threads
    store = SecretStore(settings)
    engine = make_engine(resolve_database_url(settings, store))
    init_db(engine)
    registry = ModelRegistry(engine)
    service = ModelService(registry, settings.bundle_dir, settings.model_poll_seconds)
    service.load_initial()
    service.start()
    batcher = MicroBatcher(service)
    batcher.start()
    writer = TransactionWriter(engine)
    writer.start()
    app.state.ctx = Context(
        settings=settings,
        engine=engine,
        registry=registry,
        models=service,
        batcher=batcher,
        writer=writer,
        admin_token=resolve_admin_token(settings, store),
        started_at=datetime.now(timezone.utc),
    )
    log.info(
        "kavora api started",
        extra={"event": "startup", "model_version": service.version, "vault": store.enabled,
               "database": engine.dialect.name},
    )
    yield
    log.info("kavora api shutting down", extra={"event": "shutdown"})
    batcher.stop()
    service.stop()
    writer.stop()
    engine.dispose()


app = FastAPI(
    title="Kavora Fraud Detection API",
    description="Real-time card-fraud scoring with a self-healing MLOps loop.",
    version=get_settings().app_version,
    lifespan=lifespan,
)

_QUIET_PATHS = ("/health", "/api/v1/predict", "/api/v1/dashboard", "/api/v1/feedback", "/api/v1/simulator",
                "/static", "/favicon")


@app.middleware("http")
async def access_log(request: Request, call_next):
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("unhandled error", extra={"event": "http_error", "path": request.url.path})
        return JSONResponse({"detail": "internal error"}, status_code=500)
    status = response.status_code
    if status >= 400 or not request.url.path.startswith(_QUIET_PATHS):
        log.info(
            "%s %s -> %s", request.method, request.url.path, status,
            extra={"event": "http_request", "method": request.method, "path": request.url.path,
                   "status": status, "duration_ms": round((time.perf_counter() - start) * 1000, 2)},
        )
    return response


# ---------------------------------------------------------------------------- health / info
# Health checks are async and do no I/O: they answer from the event loop even
# when every worker thread is busy scoring, so load never fails the probes.
@app.get("/health/live", tags=["health"])
async def live():
    return {"status": "alive"}


@app.get("/health/ready", tags=["health"])
async def ready(request: Request):
    ctx: Context | None = getattr(request.app.state, "ctx", None)
    if ctx is None or not ctx.models.healthy():
        raise HTTPException(503, "not ready")
    return {"status": "ready", "model_version": ctx.models.version}


@app.get("/health/deep", tags=["health"])
def deep_health(ctx: Context = Depends(get_ctx)):
    """Full dependency check (database round-trip) for humans and smoke tests."""
    if not ctx.models.ready or not ping(ctx.engine):
        raise HTTPException(503, "dependencies unavailable")
    return {"status": "ok", "model_version": ctx.models.version, "database": ctx.engine.dialect.name}


def _info(ctx: Context) -> dict:
    m = ctx.models.model
    s = ctx.settings
    return {
        "service": "kavora-api",
        "version": s.app_version,
        "build": s.build_number,
        "commit": s.git_commit,
        "pod": s.pod_name,
        "started_at": ctx.started_at.isoformat(timespec="seconds"),
        "uptime_s": int((datetime.now(timezone.utc) - ctx.started_at).total_seconds()),
        "model_version": ctx.models.version,
        "model_source": m.source,
        "model_threshold": round(m.threshold, 4),
        "hot_swaps": ctx.models.swaps,
        "avg_batch_size": ctx.batcher.avg_batch_size,
    }


@app.get("/api/v1/info", tags=["health"])
def info(ctx: Context = Depends(get_ctx)):
    return _info(ctx)


# ---------------------------------------------------------------------------- scoring
@app.post("/api/v1/predict", response_model=ScoreOut, tags=["scoring"])
async def predict(txn: TransactionIn, ctx: Context = Depends(get_ctx)):
    start = time.perf_counter()
    record = txn.model_dump(exclude={"transaction_id"})
    x = records_to_matrix([record])[0]
    # scored together with other in-flight requests (dynamic micro-batching);
    # the returned model is the exact object that scored this row
    prob, model = await ctx.batcher.score(x)
    is_fraud = prob >= model.threshold
    level = "high" if is_fraud else ("medium" if prob >= model.threshold * 0.5 else "low")
    signals = model.risk_signals(x) if level != "low" else []
    latency = round((time.perf_counter() - start) * 1000, 3)
    tid = txn.transaction_id or uuid.uuid4().hex
    version = model.version or 0
    ctx.writer.submit({
        "id": tid, "ts": utcnow(), "features": record, "amount": txn.amount,
        "merchant_category": txn.merchant_category, "fraud_probability": prob, "is_fraud": is_fraud,
        "risk_level": level, "risk_signals": signals, "model_version": version,
        "served_by": ctx.settings.pod_name, "latency_ms": latency, "label": None,
    })
    log.log(
        logging.WARNING if is_fraud else logging.INFO,
        "FRAUD ALERT" if is_fraud else "transaction approved",
        extra={"event": "prediction", "transaction_id": tid, "fraud_probability": round(prob, 4),
               "is_fraud": is_fraud, "risk_level": level, "amount": txn.amount,
               "merchant_category": txn.merchant_category, "online_order": txn.online_order,
               "model_version": version, "latency_ms": latency, "risk_signals": signals},
    )
    return ScoreOut(
        transaction_id=tid, fraud_probability=round(prob, 4), is_fraud=is_fraud, risk_level=level,
        risk_signals=signals, threshold=round(model.threshold, 4), model_version=version,
        served_by=ctx.settings.pod_name, latency_ms=latency,
    )


@app.post("/api/v1/feedback", tags=["scoring"])
def feedback(body: FeedbackIn, ctx: Context = Depends(get_ctx)):
    """Delayed ground truth (chargebacks / analyst decisions) used for live metrics and retraining."""
    updated = apply_feedback(ctx.engine, [i.model_dump() for i in body.labels])
    return {"received": len(body.labels), "updated": updated}


# ---------------------------------------------------------------------------- registry & MLOps
@app.get("/api/v1/models", tags=["mlops"])
def list_models(ctx: Context = Depends(get_ctx)):
    return {"champion": ctx.registry.champion_version(), "models": ctx.registry.list()}


@app.get("/api/v1/models/champion", tags=["mlops"])
def champion(ctx: Context = Depends(get_ctx)):
    v = ctx.registry.champion_version()
    if v is None:
        raise HTTPException(404, "no champion registered yet")
    return ctx.registry.get(v)


@app.get("/api/v1/drift", tags=["mlops"])
def drift(ctx: Context = Depends(get_ctx)):
    return analytics.drift_history(ctx.engine)


@app.post("/api/v1/admin/retrain", tags=["admin"], dependencies=[Depends(require_admin)])
def request_retrain(ctx: Context = Depends(get_ctx)):
    set_control(ctx.engine, "retrain_requested", {"at": utcnow().isoformat(), "by": "dashboard"})
    record_event(ctx.engine, "retrain_requested", "Manual retraining requested by operator")
    return {"status": "queued"}


@app.post("/api/v1/admin/rollback", tags=["admin"], dependencies=[Depends(require_admin)])
def rollback(ctx: Context = Depends(get_ctx)):
    version = ctx.registry.rollback()
    if version is None:
        raise HTTPException(409, "no previous champion to roll back to")
    return {"status": "rolled_back", "champion": version}


# ---------------------------------------------------------------------------- simulator control
@app.get("/api/v1/simulator", tags=["simulator"])
def get_simulator(ctx: Context = Depends(get_ctx)):
    return get_control(ctx.engine, "simulator", DEFAULT_SIMULATOR)


@app.put("/api/v1/simulator", tags=["simulator"])
def put_simulator(body: SimulatorIn, ctx: Context = Depends(get_ctx)):
    before = get_control(ctx.engine, "simulator", DEFAULT_SIMULATOR)
    after = body.model_dump()
    set_control(ctx.engine, "simulator", after)
    if before != after:
        record_event(
            ctx.engine, "simulator_changed",
            f"Traffic simulator: scenario={after['scenario']}, rate={after['rate']:g} tx/s"
            + ("" if after["enabled"] else " (paused)"),
            after,
        )
    return after


# ---------------------------------------------------------------------------- dashboard
@app.get("/api/v1/dashboard", tags=["dashboard"])
def dashboard(ctx: Context = Depends(get_ctx)):
    return {
        "info": _info(ctx),
        "stats": analytics.live_stats(ctx.engine),
        "timeseries": analytics.timeseries(ctx.engine),
        "transactions": analytics.recent_transactions(ctx.engine),
        "alerts": analytics.recent_alerts(ctx.engine),
        "models": ctx.registry.list(limit=8),
        "drift": analytics.drift_history(ctx.engine, limit=40),
        "events": recent_events(ctx.engine, limit=14),
        "simulator": get_control(ctx.engine, "simulator", DEFAULT_SIMULATOR),
        "server_time": utcnow().isoformat() + "Z",
    }


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})
