"""Batched, asynchronous persistence of scored transactions.

Scoring must stay fast, so each prediction is queued and a background thread
writes them in batches (one INSERT per ~250 ms instead of one per request).
"""
from __future__ import annotations

import logging
import queue
import threading

from sqlalchemy import Integer, String, bindparam, column, insert, update, values
from sqlalchemy.engine import Engine

from kavora.db import transactions

log = logging.getLogger("kavora.writer")


class TransactionWriter:
    def __init__(self, engine: Engine, flush_interval: float = 0.25, max_batch: int = 1000):
        self.engine = engine
        self.flush_interval = flush_interval
        self.max_batch = max_batch
        self.q: queue.Queue[dict] = queue.Queue(maxsize=50_000)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="txn-writer", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, row: dict) -> None:
        try:
            self.q.put_nowait(row)
        except queue.Full:
            log.warning("writer queue full, dropping transaction", extra={"event": "writer_drop"})

    def _drain(self) -> list[dict]:
        batch: list[dict] = []
        try:
            batch.append(self.q.get(timeout=self.flush_interval))
        except queue.Empty:
            return batch
        while len(batch) < self.max_batch:
            try:
                batch.append(self.q.get_nowait())
            except queue.Empty:
                break
        return batch

    def flush(self, batch: list[dict]) -> None:
        if not batch:
            return
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(transactions), batch)
        except Exception as exc:
            log.error("failed to persist %s transactions: %s", len(batch), exc, extra={"event": "writer_error"})

    def _run(self) -> None:
        while not self._stop.is_set():
            self.flush(self._drain())

    def stop(self) -> None:
        self._stop.set()
        remaining = []
        while not self.q.empty():
            remaining.append(self.q.get_nowait())
        self.flush(remaining)


def apply_feedback(engine: Engine, labels: list[dict]) -> int:
    if not labels:
        return 0
    rows = [(item["transaction_id"], int(item["label"])) for item in labels]
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            # one UPDATE ... FROM (VALUES ...) per chunk instead of one round-trip per label
            updated = 0
            for i in range(0, len(rows), 1000):
                v = values(column("tid", String), column("lab", Integer), name="v").data(rows[i:i + 1000])
                stmt = update(transactions).where(transactions.c.id == v.c.tid).values(label=v.c.lab)
                updated += conn.execute(stmt).rowcount or 0
            return updated
        stmt = update(transactions).where(transactions.c.id == bindparam("tid")).values(label=bindparam("lab"))
        result = conn.execute(stmt, [{"tid": t, "lab": lab} for t, lab in rows])
    return result.rowcount if result.rowcount is not None else len(labels)
