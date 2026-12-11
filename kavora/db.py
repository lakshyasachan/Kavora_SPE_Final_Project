"""Database schema and helpers (PostgreSQL in production, SQLite for tests)."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine

log = logging.getLogger("kavora.db")
metadata = MetaData()


def utcnow() -> datetime:
    """Naive UTC timestamp (identical behaviour on SQLite and PostgreSQL)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="milliseconds") + "Z" if dt else None


transactions = Table(
    "transactions",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("ts", DateTime, nullable=False, index=True),
    Column("features", JSON, nullable=False),
    Column("amount", Float),
    Column("merchant_category", String(32)),
    Column("fraud_probability", Float),
    Column("is_fraud", Boolean),
    Column("risk_level", String(8)),
    Column("risk_signals", JSON),
    Column("model_version", Integer),
    Column("served_by", String(80)),
    Column("latency_ms", Float),
    Column("label", Integer, nullable=True),  # delayed ground truth (chargeback feed)
)

models = Table(
    "models",
    metadata,
    Column("version", Integer, primary_key=True, autoincrement=True),
    Column("created_at", DateTime, nullable=False),
    Column("status", String(16), nullable=False, index=True),  # champion|archived|rejected|candidate
    Column("source", String(80), nullable=False, index=True),
    Column("threshold", Float),
    Column("metrics", JSON),
    Column("training_summary", JSON),
    Column("decision", JSON),
    Column("promoted_at", DateTime),
    Column("artifact", LargeBinary, nullable=False),
)

drift_reports = Table(
    "drift_reports",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", DateTime, nullable=False, index=True),
    Column("model_version", Integer),
    Column("n_samples", Integer),
    Column("max_psi", Float),
    Column("drifted", Boolean),
    Column("psi", JSON),
    Column("performance", JSON),
)

events = Table(
    "events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", DateTime, nullable=False, index=True),
    Column("kind", String(40), nullable=False),
    Column("message", Text, nullable=False),
    Column("details", JSON),
)

control = Table(
    "control",
    metadata,
    Column("key", String(40), primary_key=True),
    Column("value", JSON),
    Column("updated_at", DateTime),
)


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=1800)


def init_db(engine: Engine, attempts: int = 30) -> None:
    """Create tables, waiting for the database to accept connections."""
    for attempt in range(1, attempts + 1):
        try:
            metadata.create_all(engine)
            return
        except Exception as exc:  # DB still starting or concurrent create
            log.warning("database not ready (%s/%s): %s", attempt, attempts, exc, extra={"event": "db_retry"})
            time.sleep(2)
    metadata.create_all(engine)


def ping(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(select(1))
        return True
    except Exception:
        return False


# --- events -------------------------------------------------------------------
def record_event(engine: Engine, kind: str, message: str, details: dict | None = None) -> None:
    with engine.begin() as conn:
        conn.execute(insert(events).values(ts=utcnow(), kind=kind, message=message, details=details or {}))
    logging.getLogger("kavora.events").info(message, extra={"event": kind, "details": details or {}})


def recent_events(engine: Engine, limit: int = 20) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(select(events).order_by(events.c.id.desc()).limit(limit)).mappings().all()
    return [{**dict(r), "ts": iso(r["ts"])} for r in rows]


# --- control key/value (simulator settings, retrain requests) ----------------
def get_control(engine: Engine, key: str, default=None):
    with engine.connect() as conn:
        row = conn.execute(select(control.c.value).where(control.c.key == key)).first()
    return row[0] if row else default


def set_control(engine: Engine, key: str, value) -> None:
    with engine.begin() as conn:
        updated = conn.execute(
            update(control).where(control.c.key == key).values(value=value, updated_at=utcnow())
        ).rowcount
        if not updated:
            conn.execute(insert(control).values(key=key, value=value, updated_at=utcnow()))


def clear_control(engine: Engine, key: str) -> None:
    with engine.begin() as conn:
        conn.execute(delete(control).where(control.c.key == key))
