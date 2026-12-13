"""Kavora MLOps controller - the self-healing loop.

Every ``MONITOR_INTERVAL_S`` seconds it:

1. compares live feature distributions with the champion's training data (PSI);
2. measures live precision / recall from delayed fraud labels;
3. on data drift, performance decay or an operator request, retrains a
   challenger on recent labelled traffic;
4. runs the champion/challenger gate and promotes the challenger *only if it is
   better*; serving pods then hot-swap the model without restarting.

On start-up it also registers the model bundled in the freshly deployed image
and puts it through the same gate (so a new release cannot silently replace a
better production model).

    python -m kavora.monitor
"""
from __future__ import annotations

import logging
import signal
import time

import numpy as np
from sqlalchemy import insert
from sklearn.model_selection import train_test_split

from kavora import analytics
from kavora.config import Settings, get_settings
from kavora.db import clear_control, drift_reports, get_control, init_db, make_engine, record_event, utcnow
from kavora.logging_setup import setup_logging
from kavora.ml import gate
from kavora.ml.data import FEATURES, benchmark_dataset, generate
from kavora.ml.drift import compute_drift
from kavora.ml.model import FraudModel, evaluate, train_model
from kavora.ml.train import load_bundle
from kavora.registry import ModelRegistry
from kavora.vault import SecretStore, resolve_database_url

log = logging.getLogger("kavora.monitor")

RETRAIN_WINDOW_S = 600
RECALL_FLOOR = 0.5


class Monitor:
    def __init__(self, settings: Settings, engine, registry: ModelRegistry):
        self.s = settings
        self.engine = engine
        self.registry = registry
        self.last_retrain = 0.0
        self.alerting = False
        self.waiting_for_labels = False
        self.cycles = 0
        self.rng = np.random.default_rng()

    # ------------------------------------------------------------------ helpers
    def evaluation_set(self) -> tuple[np.ndarray, np.ndarray, str]:
        w = analytics.window_features(self.engine, 1800, limit=20000, labelled_only=True)
        y = w["labels"]
        if len(y) >= 400 and (y == 1).sum() >= 30:
            return w["X"], y, "recent production traffic"
        Xb, yb = benchmark_dataset()
        return Xb, yb, "benchmark"

    # ------------------------------------------------------------------ release import
    def import_bundled_model(self) -> None:
        model, meta = load_bundle(self.s.bundle_dir)
        if self.registry.exists_source(model.source):
            log.info("bundled model %s already registered", model.source, extra={"event": "bundle_known"})
            return
        champion = self.registry.load_champion()
        if champion is None:
            v = self.registry.register(model, decision={"promote": True, "reason": "initial deployment"})
            self.registry.promote(v, "initial deployment (no previous champion)")
            return
        X, y, name = self.evaluation_set()
        m_new, m_champ = evaluate(model, X, y), evaluate(champion, X, y)
        decision = gate.decide(m_new, m_champ, self.s.promotion_min_delta, sanity=model.metrics.get("benchmark"))
        model.metrics = {
            **model.metrics,
            "evaluation": {"set": name, "challenger": m_new, "champion": m_champ, "champion_version": champion.version},
        }
        v = self.registry.register(model, decision=decision.as_dict())
        reason = f"release {meta.get('bundle_id')} vs v{champion.version} on {name}: {decision.reason}"
        if decision.promote:
            self.registry.promote(v, reason)
        else:
            self.registry.reject(v, reason)

    # ------------------------------------------------------------------ one monitoring cycle
    def cycle(self) -> dict | None:
        self.cycles += 1
        if self.cycles % 20 == 0:
            analytics.purge_old(self.engine)
        champion = self.registry.load_champion()
        if champion is None:
            self.import_bundled_model()
            return None
        manual = get_control(self.engine, "retrain_requested")
        w = analytics.window_features(self.engine, self.s.drift_window_s, limit=4000)
        X = w["X"]
        if len(X) < self.s.drift_min_samples and not manual:
            log.info("drift check skipped: %s samples", len(X), extra={"event": "drift_check_skipped", "n_samples": len(X)})
            return None

        report = compute_drift(champion.reference, X, self.s.drift_psi_threshold) if len(X) else None
        mask = (w["labels"] >= 0) & (w["versions"] == champion.version)
        perf = analytics.performance(list(zip(w["preds"][mask], w["labels"][mask])))
        decayed = perf["frauds"] >= 25 and perf["recall"] is not None and perf["recall"] < RECALL_FLOOR

        if report is not None:
            with self.engine.begin() as conn:
                conn.execute(insert(drift_reports).values(
                    ts=utcnow(), model_version=champion.version, n_samples=report["n_samples"],
                    max_psi=report["max_psi"], drifted=report["drifted"], psi=report["psi"], performance=perf,
                ))
            log.info(
                "drift check: max PSI %.3f, drifted=%s, recall=%s", report["max_psi"], report["drifted"], perf["recall"],
                extra={"event": "drift_check", "model_version": champion.version, "max_psi": report["max_psi"],
                       "drifted": report["drifted"], "drifted_features": report["drifted_features"],
                       "live_recall": perf["recall"], "live_precision": perf["precision"],
                       "n_samples": report["n_samples"],
                       **{f"psi_{k}": v for k, v in report["psi"].items()}},
            )

        trigger = "manual" if manual else ("data_drift" if report and report["drifted"] else
                                           ("performance_decay" if decayed else None))
        if trigger in ("data_drift", "performance_decay") and not self.alerting:
            top = ", ".join(f"{f} PSI={report['psi'][f]:.2f}" for f in report["drifted_features"][:3]) if report else ""
            msg = (f"Data drift detected on {len(report['drifted_features'])} features ({top})"
                   if trigger == "data_drift" else f"Performance decay: live recall {perf['recall']:.0%} < {RECALL_FLOOR:.0%}")
            record_event(self.engine, "drift_detected", msg, {"trigger": trigger, "report": report, "performance": perf})
        self.alerting = trigger in ("data_drift", "performance_decay")

        if trigger is None:
            return report
        if trigger != "manual":
            wait = self.s.retrain_cooldown_s - (time.time() - self.last_retrain)
            if wait > 0:
                log.info("retrain cooldown %.0fs", wait, extra={"event": "retrain_cooldown", "trigger": trigger})
                return report
        if manual:
            clear_control(self.engine, "retrain_requested")
        self.retrain(champion, trigger)
        return report

    # ------------------------------------------------------------------ retraining
    def retrain(self, champion: FraudModel, trigger: str) -> int | None:
        t0 = time.time()
        recent = analytics.window_features(self.engine, RETRAIN_WINDOW_S, limit=30000, labelled_only=True)
        Xr, yr, age = recent["X"], recent["labels"], recent["age_s"]
        current = age <= self.s.drift_window_s  # traffic that reflects today's behaviour
        n_fraud = int((yr[current] == 1).sum())
        # evidence of a *new* pattern = fraud the champion let through
        n_missed = int(((yr == 1) & ~recent["preds"] & current).sum())
        need_missed = 0 if trigger == "manual" else self.s.retrain_min_frauds // 2
        if n_fraud < self.s.retrain_min_frauds or n_missed < need_missed:
            if not self.waiting_for_labels:
                record_event(self.engine, "retrain_waiting",
                             f"Collecting evidence before retraining: {n_fraud}/{self.s.retrain_min_frauds} labelled "
                             f"frauds, {n_missed}/{need_missed} missed by the champion",
                             {"trigger": trigger, "frauds": n_fraud, "missed": n_missed})
            self.waiting_for_labels = True
            self.last_retrain = time.time() - self.s.retrain_cooldown_s + 15  # re-check in ~15 s
            return None
        self.waiting_for_labels = False
        record_event(self.engine, "retrain_started",
                     f"Retraining challenger ({trigger.replace('_', ' ')}) on {len(yr)} labelled transactions "
                     f"({int(current.sum())} from current traffic)",
                     {"trigger": trigger, "rows": int(len(yr)), "frauds": int((yr == 1).sum())})

        # hold-out = 30 % of *current* traffic, so both models are judged on today's distribution
        cur_idx = np.flatnonzero(current)
        _, ho = train_test_split(cur_idx, test_size=0.3, stratify=yr[cur_idx], random_state=int(self.rng.integers(1e6)))
        tr = np.setdiff1d(np.arange(len(yr)), ho)
        Xh, yh = generate(20_000, "normal", rng=self.rng)  # historical snapshot keeps old patterns alive
        recency = np.select([age[tr] <= 90, age[tr] <= self.s.drift_window_s], [8.0, 4.0], 1.5)
        X_train = np.vstack([Xh, Xr[tr]])
        y_train = np.concatenate([yh, yr[tr]])
        weights = np.concatenate([np.ones(len(yh)), recency])
        reference = analytics.window_features(self.engine, 90, limit=4000)["X"]  # what traffic looks like *now*
        challenger = train_model(
            X_train, y_train, sample_weight=weights,
            reference_X=reference if len(reference) >= 200 else Xr[current],
            source=f"retrain:{trigger}",
        )
        Xb, yb = benchmark_dataset()
        m_bench = evaluate(challenger, Xb, yb)
        m_new, m_champ = evaluate(challenger, Xr[ho], yr[ho]), evaluate(champion, Xr[ho], yr[ho])
        decision = gate.decide(m_new, m_champ, self.s.promotion_min_delta, sanity=m_bench)
        challenger.metrics = {
            "benchmark": m_bench,
            "evaluation": {"set": "recent production hold-out", "challenger": m_new, "champion": m_champ,
                           "champion_version": champion.version},
        }
        challenger.training_summary.update(
            {"trigger": trigger, "duration_s": round(time.time() - t0, 2),
             "data": f"{len(yh)} historical + {len(tr)} recent labelled rows"}
        )
        v = self.registry.register(challenger, decision=decision.as_dict())
        if decision.promote:
            self.registry.promote(v, f"challenger beat v{champion.version} - {decision.reason}")
        else:
            self.registry.reject(v, f"kept v{champion.version} - {decision.reason}")
        log.info(
            "retraining finished", extra={
                "event": "retrain_finished", "trigger": trigger, "challenger_version": v,
                "champion_version": champion.version, "promoted": decision.promote,
                "challenger_pr_auc": m_new["pr_auc"], "champion_pr_auc": m_champ["pr_auc"],
                "challenger_recall": m_new["recall"], "champion_recall": m_champ["recall"],
                "duration_s": round(time.time() - t0, 2)}
        )
        self.last_retrain = time.time()
        self.alerting = False
        return v


def main() -> None:
    settings = get_settings()
    setup_logging(settings, "kavora-monitor")
    store = SecretStore(settings)
    engine = make_engine(resolve_database_url(settings, store))
    init_db(engine)
    monitor = Monitor(settings, engine, ModelRegistry(engine))
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    log.info("monitor started", extra={"event": "startup", "features": FEATURES})
    try:
        monitor.import_bundled_model()
    except Exception:
        log.exception("bundled model import failed", extra={"event": "bundle_import_error"})
    while not stop["flag"]:
        started = time.time()
        try:
            monitor.cycle()
        except Exception:
            log.exception("monitor cycle failed", extra={"event": "monitor_error"})
        time.sleep(max(1.0, settings.monitor_interval_s - (time.time() - started)))


if __name__ == "__main__":
    main()
