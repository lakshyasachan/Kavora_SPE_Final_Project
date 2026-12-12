"""Model registry backed by the database.

Every model ever trained is stored with its metrics and the promotion decision.
Exactly one model has status ``champion``; serving pods poll for it and
hot-swap whenever it changes.
"""
from __future__ import annotations

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from kavora.db import iso, models, record_event, utcnow
from kavora.ml.model import FraudModel


class ModelRegistry:
    def __init__(self, engine: Engine):
        self.engine = engine
        self._cache: dict[int, FraudModel] = {}

    def champion_version(self) -> int | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                select(models.c.version).where(models.c.status == "champion").order_by(models.c.version.desc())
            ).first()
        return row[0] if row else None

    def load(self, version: int) -> FraudModel:
        if version in self._cache:
            return self._cache[version]
        with self.engine.connect() as conn:
            row = conn.execute(
                select(models.c.artifact, models.c.source).where(models.c.version == version)
            ).first()
        if row is None:
            raise KeyError(f"model v{version} not found")
        model = FraudModel.from_bytes(row[0])
        model.version, model.source = version, row[1]
        self._cache = {version: model}  # keep memory small: only the latest load
        return model

    def load_champion(self) -> FraudModel | None:
        v = self.champion_version()
        return self.load(v) if v is not None else None

    def exists_source(self, source: str) -> bool:
        with self.engine.connect() as conn:
            return conn.execute(select(models.c.version).where(models.c.source == source)).first() is not None

    def register(self, model: FraudModel, decision: dict | None = None, status: str = "candidate") -> int:
        with self.engine.begin() as conn:
            result = conn.execute(
                insert(models).values(
                    created_at=utcnow(),
                    status=status,
                    source=model.source,
                    threshold=model.threshold,
                    metrics=model.metrics,
                    training_summary=model.training_summary,
                    decision=decision or {},
                    artifact=model.to_bytes(),
                )
            )
            version = int(result.inserted_primary_key[0])
        model.version = version
        record_event(
            self.engine,
            "model_registered",
            f"Model v{version} registered ({model.source})",
            {"version": version, "source": model.source, "metrics": model.metrics},
        )
        return version

    def promote(self, version: int, reason: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(models).where(models.c.status == "champion").values(status="archived"))
            conn.execute(
                update(models).where(models.c.version == version).values(status="champion", promoted_at=utcnow())
            )
        record_event(self.engine, "model_promoted", f"Model v{version} promoted to champion - {reason}",
                     {"version": version, "reason": reason})

    def reject(self, version: int, reason: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(models).where(models.c.version == version).values(status="rejected"))
        record_event(self.engine, "model_rejected", f"Model v{version} rejected - {reason}",
                     {"version": version, "reason": reason})

    def rollback(self) -> int | None:
        """Re-promote the most recently archived champion."""
        with self.engine.connect() as conn:
            row = conn.execute(
                select(models.c.version)
                .where(models.c.status == "archived", models.c.promoted_at.is_not(None))
                .order_by(models.c.promoted_at.desc())
            ).first()
        if row is None:
            return None
        current = self.champion_version()
        self.promote(row[0], f"manual rollback from v{current}")
        return row[0]

    def list(self, limit: int = 15) -> list[dict]:
        cols = [c for c in models.c if c.name != "artifact"]
        with self.engine.connect() as conn:
            rows = conn.execute(select(*cols).order_by(models.c.version.desc()).limit(limit)).mappings().all()
        return [
            {**dict(r), "created_at": iso(r["created_at"]), "promoted_at": iso(r["promoted_at"])} for r in rows
        ]

    def get(self, version: int) -> dict | None:
        rows = [m for m in self.list(limit=1000) if m["version"] == version]
        return rows[0] if rows else None
