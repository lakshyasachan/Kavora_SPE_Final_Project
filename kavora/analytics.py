"""Read-side queries that power the live dashboard and the drift monitor."""
from __future__ import annotations

from datetime import timedelta

import numpy as np
from sqlalchemy import and_, case, func, select, text
from sqlalchemy.engine import Engine

from kavora.db import drift_reports, iso, transactions, utcnow
from kavora.ml.data import records_to_matrix

BUCKET_S = 15
HISTORY_S = 600


def live_stats(engine: Engine) -> dict:
    now = utcnow()
    t = transactions
    with engine.connect() as conn:
        last15 = conn.execute(select(func.count()).where(t.c.ts >= now - timedelta(seconds=15))).scalar() or 0
        n, alerts, avg_lat = conn.execute(
            select(
                func.count(),
                func.coalesce(func.sum(case((t.c.is_fraud.is_(True), 1), else_=0)), 0),
                func.avg(t.c.latency_ms),
            ).where(t.c.ts >= now - timedelta(seconds=60))
        ).one()
        lat = [r[0] for r in conn.execute(
            select(t.c.latency_ms).where(t.c.ts >= now - timedelta(seconds=60)).order_by(t.c.ts.desc()).limit(3000)
        )]
        pods = conn.execute(
            select(t.c.served_by, func.count(), func.max(t.c.model_version))
            .where(t.c.ts >= now - timedelta(seconds=30))
            .group_by(t.c.served_by)
        ).all()
        labelled = conn.execute(
            select(t.c.is_fraud, t.c.label).where(t.c.label.is_not(None)).order_by(t.c.ts.desc()).limit(1500)
        ).all()
    return {
        "throughput_rps": round(last15 / 15, 1),
        "transactions_60s": int(n),
        "alerts_60s": int(alerts),
        "alert_rate": round(alerts / n, 4) if n else 0.0,
        "avg_latency_ms": round(avg_lat or 0.0, 2),
        "p95_latency_ms": round(float(np.percentile(lat, 95)), 2) if lat else 0.0,
        "pods": sorted(
            [{"pod": p, "requests_30s": int(c), "model_version": v} for p, c, v in pods], key=lambda r: r["pod"]
        ),
        "performance": performance(labelled),
    }


def performance(rows) -> dict:
    tp = sum(1 for pred, lab in rows if pred and lab == 1)
    fp = sum(1 for pred, lab in rows if pred and lab == 0)
    fn = sum(1 for pred, lab in rows if not pred and lab == 1)
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return {
        "labelled": len(rows),
        "frauds": tp + fn,
        "caught": tp,
        "missed": fn,
        "false_alarms": fp,
        "precision": round(precision, 4) if precision is not None else None,
        "recall": round(recall, 4) if recall is not None else None,
    }


def timeseries(engine: Engine) -> list[dict]:
    since = utcnow() - timedelta(seconds=HISTORY_S)
    if engine.dialect.name == "postgresql":
        bucket = "floor(extract(epoch from ts) / :b)::bigint"
        fraud = "is_fraud"
    else:
        bucket = "CAST(strftime('%s', ts) AS INTEGER) / :b"
        fraud = "is_fraud = 1"
    sql = text(
        f"""
        SELECT {bucket} AS bucket,
               count(*) AS n,
               sum(CASE WHEN {fraud} THEN 1 ELSE 0 END) AS alerts,
               sum(CASE WHEN label = 1 THEN 1 ELSE 0 END) AS frauds,
               sum(CASE WHEN label = 1 AND {fraud} THEN 1 ELSE 0 END) AS caught,
               max(model_version) AS model_version
        FROM transactions WHERE ts >= :since GROUP BY 1 ORDER BY 1
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(sql, {"b": BUCKET_S, "since": since}).all()
    out = []
    window: list[tuple[int, int]] = []
    for b, n, alerts, frauds, caught, mv in rows:
        window = (window + [(int(frauds or 0), int(caught or 0))])[-4:]  # rolling 60 s recall
        f = sum(w[0] for w in window)
        c = sum(w[1] for w in window)
        out.append({
            "t": int(b) * BUCKET_S,
            "rps": round(int(n) / BUCKET_S, 2),
            "alerts": int(alerts or 0),
            "recall": round(c / f, 3) if f >= 3 else None,
            "model_version": mv,
        })
    return out


def recent_transactions(engine: Engine, limit: int = 25) -> list[dict]:
    t = transactions
    cols = [t.c.id, t.c.ts, t.c.amount, t.c.merchant_category, t.c.fraud_probability, t.c.is_fraud,
            t.c.risk_level, t.c.risk_signals, t.c.model_version, t.c.served_by, t.c.latency_ms, t.c.label]
    with engine.connect() as conn:
        rows = conn.execute(select(*cols).order_by(t.c.ts.desc()).limit(limit)).mappings().all()
    return [{**dict(r), "ts": iso(r["ts"])} for r in rows]


def recent_alerts(engine: Engine, limit: int = 8) -> list[dict]:
    t = transactions
    cols = [t.c.id, t.c.ts, t.c.amount, t.c.merchant_category, t.c.fraud_probability, t.c.risk_signals,
            t.c.served_by, t.c.model_version, t.c.label]
    with engine.connect() as conn:
        rows = conn.execute(
            select(*cols).where(t.c.is_fraud.is_(True)).order_by(t.c.ts.desc()).limit(limit)
        ).mappings().all()
    return [{**dict(r), "ts": iso(r["ts"])} for r in rows]


def window_features(engine: Engine, seconds: int, limit: int = 4000, labelled_only: bool = False) -> dict:
    """Recent traffic as arrays: X, labels (-1 = unknown), preds, model_version, age_s."""
    t = transactions
    now = utcnow()
    cond = [t.c.ts >= now - timedelta(seconds=seconds)]
    if labelled_only:
        cond.append(t.c.label.is_not(None))
    with engine.connect() as conn:
        rows = conn.execute(
            select(t.c.features, t.c.label, t.c.is_fraud, t.c.model_version, t.c.ts)
            .where(and_(*cond))
            .order_by(t.c.ts.desc())
            .limit(limit)
        ).all()
    if not rows:
        empty = np.array([])
        return {"X": np.empty((0, 11)), "labels": empty, "preds": empty, "versions": empty, "age_s": empty}
    return {
        "X": records_to_matrix([r[0] for r in rows]),
        "labels": np.array([(-1 if r[1] is None else int(r[1])) for r in rows]),
        "preds": np.array([bool(r[2]) for r in rows]),
        "versions": np.array([int(r[3] or 0) for r in rows]),
        "age_s": np.array([(now - r[4]).total_seconds() for r in rows]),
    }


def drift_history(engine: Engine, limit: int = 40) -> dict:
    with engine.connect() as conn:
        rows = conn.execute(select(drift_reports).order_by(drift_reports.c.id.desc()).limit(limit)).mappings().all()
    rows = [{**dict(r), "ts": iso(r["ts"])} for r in rows]
    return {"latest": rows[0] if rows else None, "history": list(reversed(rows))}


def purge_old(engine: Engine, keep_hours: int = 2) -> int:
    with engine.begin() as conn:
        return conn.execute(
            transactions.delete().where(transactions.c.ts < utcnow() - timedelta(hours=keep_hours))
        ).rowcount
