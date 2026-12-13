"""Card-network traffic simulator.

Streams synthetic transactions to the scoring API and, a couple of seconds
later, sends the ground-truth labels (simulating the chargeback feed that real
banks receive). Scenario and rate are read from the API every few seconds, so
the dashboard can inject data drift or a traffic spike live during a demo.

    python -m kavora.simulator                       # controlled from the dashboard
    python -m kavora.simulator --rate 150 --duration 120 --no-control   # load test
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
import uuid

import httpx
import numpy as np

from kavora.config import get_settings
from kavora.logging_setup import setup_logging
from kavora.ml.data import generate, to_record

log = logging.getLogger("kavora.simulator")


class Simulator:
    def __init__(self, api: str, rate: float, scenario: str, use_control: bool, max_in_flight: int = 48):
        # max_in_flight bounds the queue: when the API is saturated the excess is
        # shed at the client (counted as "dropped") instead of piling up latency.
        self.api = api.rstrip("/")
        self.control = {"enabled": True, "scenario": scenario, "rate": rate}
        self.use_control = use_control
        self.rng = np.random.default_rng()
        self.buffers: dict[str, list[tuple[dict, int]]] = {}
        self.pending_labels: list[tuple[float, dict]] = []
        self.sem = asyncio.Semaphore(max_in_flight)
        self.stats = {"sent": 0, "ok": 0, "errors": 0, "dropped": 0, "alerts": 0}

    def next_transaction(self, scenario: str) -> tuple[dict, int]:
        buf = self.buffers.setdefault(scenario, [])
        if not buf:
            X, y = generate(500, scenario, rng=self.rng)
            buf.extend((to_record(X[i]), int(y[i])) for i in range(len(y)))
        return buf.pop()

    async def refresh_control(self, client: httpx.AsyncClient) -> None:
        while True:
            try:
                r = await client.get(f"{self.api}/api/v1/simulator")
                if r.status_code == 200:
                    self.control = r.json()
            except httpx.HTTPError as exc:
                log.warning("control refresh failed: %s", exc)
            await asyncio.sleep(2)

    async def send(self, client: httpx.AsyncClient, record: dict, label: int) -> None:
        tid = uuid.uuid4().hex
        try:
            r = await client.post(f"{self.api}/api/v1/predict", json={**record, "transaction_id": tid})
            if r.status_code == 200:
                self.stats["ok"] += 1
                self.stats["alerts"] += int(r.json().get("is_fraud", False))
                # chargeback / analyst label arrives ~2 s after the authorisation
                self.pending_labels.append((time.time() + 2.0, {"transaction_id": tid, "label": label}))
            else:
                self.stats["errors"] += 1
        except httpx.HTTPError:
            self.stats["errors"] += 1
        finally:
            self.sem.release()

    async def feedback_loop(self, client: httpx.AsyncClient) -> None:
        while True:
            await asyncio.sleep(2)
            now = time.time()
            due = [item for t, item in self.pending_labels if t <= now]
            self.pending_labels = [(t, item) for t, item in self.pending_labels if t > now]
            for i in range(0, len(due), 2000):
                try:
                    await client.post(f"{self.api}/api/v1/feedback", json={"labels": due[i:i + 2000]})
                except httpx.HTTPError as exc:
                    log.warning("feedback failed: %s", exc)

    async def report_loop(self) -> None:
        last = dict(self.stats)
        while True:
            await asyncio.sleep(10)
            rps = (self.stats["ok"] - last["ok"]) / 10
            log.info(
                "simulator: %.1f tx/s scenario=%s", rps, self.control.get("scenario"),
                extra={"event": "simulator_stats", "achieved_rps": rps, **self.control, **self.stats},
            )
            last = dict(self.stats)

    async def run(self, duration: float | None = None) -> None:
        limits = httpx.Limits(max_connections=200, max_keepalive_connections=200)
        async with httpx.AsyncClient(timeout=10, limits=limits) as client:
            background = [asyncio.create_task(self.feedback_loop(client)), asyncio.create_task(self.report_loop())]
            if self.use_control:
                background.append(asyncio.create_task(self.refresh_control(client)))
            tick, budget, started = 0.05, 0.0, time.time()
            while duration is None or time.time() - started < duration:
                await asyncio.sleep(tick)
                c = self.control
                if not c.get("enabled", True):
                    continue
                budget += float(c.get("rate", 0)) * tick
                n, budget = int(budget), budget - int(budget)
                for _ in range(n):
                    if self.sem.locked():
                        self.stats["dropped"] += 1
                        continue
                    await self.sem.acquire()
                    record, label = self.next_transaction(c.get("scenario", "normal"))
                    self.stats["sent"] += 1
                    asyncio.create_task(self.send(client, record, label))
            await asyncio.sleep(3)
            for task in background:
                task.cancel()
        log.info("simulator finished", extra={"event": "simulator_done", **self.stats})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default=os.getenv("KAVORA_API_URL", "http://localhost:8000"))
    parser.add_argument("--rate", type=float, default=float(os.getenv("SIM_RATE", "8")))
    parser.add_argument("--scenario", default=os.getenv("SIM_SCENARIO", "normal"))
    parser.add_argument("--duration", type=float, default=None, help="seconds; default runs forever")
    parser.add_argument("--no-control", action="store_true", help="ignore dashboard control, use CLI values")
    args = parser.parse_args()
    setup_logging(get_settings(), "kavora-simulator")
    sim = Simulator(args.api, args.rate, args.scenario, use_control=not args.no_control)
    asyncio.run(sim.run(args.duration))


if __name__ == "__main__":
    main()
