"""Dynamic micro-batching for model inference.

A gradient-boosted model costs almost the same to score 1 row as 32 rows - the
per-call overhead dominates. Concurrent requests are therefore queued and a
single inference thread scores them together: it waits at most
``max_wait_ms`` for more requests to arrive (or until ``max_batch`` rows), runs
one ``predict_proba`` and hands each caller its own probability.

Every row of a batch is scored by the same model object, so a hot-swap that
happens mid-flight can never mix model versions inside one batch.
"""
from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from concurrent.futures import Future

import numpy as np

from kavora.model_service import ModelService

log = logging.getLogger("kavora.batcher")

_STOP = object()


class MicroBatcher:
    def __init__(self, service: ModelService, max_batch: int = 64, max_wait_ms: float = 3.0):
        self.service = service
        self.max_batch = max_batch
        self.max_wait = max_wait_ms / 1000
        self.q: queue.Queue = queue.Queue()
        self.batches = 0
        self.rows = 0
        self._thread = threading.Thread(target=self._run, name="micro-batcher", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.q.put(_STOP)

    @property
    def avg_batch_size(self) -> float:
        return round(self.rows / self.batches, 2) if self.batches else 0.0

    def submit(self, x: np.ndarray) -> Future:
        fut: Future = Future()
        self.q.put((x, fut))
        return fut

    async def score(self, x: np.ndarray):
        """Return ``(probability, model)`` for one feature row."""
        return await asyncio.wrap_future(self.submit(x))

    def _collect(self) -> list | None:
        first = self.q.get()
        if first is _STOP:
            return None
        batch = [first]
        deadline = time.perf_counter() + self.max_wait
        while len(batch) < self.max_batch:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            try:
                item = self.q.get(timeout=remaining)
            except queue.Empty:
                break
            if item is _STOP:
                self.q.put(_STOP)
                break
            batch.append(item)
        return batch

    def _run(self) -> None:
        while True:
            batch = self._collect()
            if batch is None:
                return
            model = self.service.model  # one model per batch
            try:
                probs = model.predict_proba(np.vstack([x for x, _ in batch]))
            except Exception as exc:  # pragma: no cover - surfaced to every caller
                log.exception("batch inference failed", extra={"event": "batch_error"})
                for _, fut in batch:
                    fut.set_exception(exc)
                continue
            self.batches += 1
            self.rows += len(batch)
            for (_, fut), p in zip(batch, probs):
                fut.set_result((float(p), model))
