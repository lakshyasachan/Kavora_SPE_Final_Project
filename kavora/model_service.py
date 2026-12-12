"""Holds the in-memory model of a serving pod and hot-swaps it with zero downtime."""
from __future__ import annotations

import logging
import threading
import time

from kavora.ml.model import FraudModel
from kavora.ml.train import load_bundle
from kavora.registry import ModelRegistry

log = logging.getLogger("kavora.model")


class ModelService:
    def __init__(self, registry: ModelRegistry | None, bundle_dir: str, poll_seconds: float = 5.0):
        self.registry = registry
        self.bundle_dir = bundle_dir
        self.poll_seconds = poll_seconds
        self._model: FraudModel | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.swaps = 0
        self.last_registry_ok = time.monotonic()  # refreshed by every successful poll

    def healthy(self, max_age_s: float = 60.0) -> bool:
        """Cheap readiness check (no I/O): model loaded and registry recently reachable."""
        if self._model is None:
            return False
        return self.registry is None or time.monotonic() - self.last_registry_ok < max_age_s

    @property
    def model(self) -> FraudModel:
        if self._model is None:
            raise RuntimeError("model not loaded")
        return self._model

    @property
    def ready(self) -> bool:
        return self._model is not None

    @property
    def version(self) -> int:
        return (self._model.version or 0) if self._model else 0

    def load_initial(self) -> None:
        champion = None
        if self.registry is not None:
            try:
                champion = self.registry.load_champion()
            except Exception as exc:
                log.warning("registry unavailable, using bundled model: %s", exc)
        if champion is None:
            champion, _ = load_bundle(self.bundle_dir)
            champion.version = None
        self._set(champion, reason="startup")

    def _set(self, model: FraudModel, reason: str) -> None:
        old = self.version
        with self._lock:
            self._model = model  # atomic reference swap: in-flight requests keep the old object
        log.info(
            "model v%s loaded (%s)", model.version or 0, reason,
            extra={"event": "model_loaded", "model_version": model.version or 0, "previous_version": old,
                   "reason": reason, "model_source": model.source},
        )

    def check_for_update(self) -> bool:
        if self.registry is None:
            return False
        version = self.registry.champion_version()
        self.last_registry_ok = time.monotonic()
        if version is None or version == self.version:
            return False
        self._set(self.registry.load(version), reason="hot-swap")
        self.swaps += 1
        return True

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            try:
                self.check_for_update()
            except Exception as exc:
                log.warning("model poll failed: %s", exc, extra={"event": "model_poll_error"})

    def start(self) -> None:
        threading.Thread(target=self._loop, name="model-poller", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
