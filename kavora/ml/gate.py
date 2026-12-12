"""Champion / challenger promotion gate.

A challenger replaces the production champion only if it is *strictly better*
on the same evaluation data by at least ``min_delta`` PR-AUC (the right metric
for a heavily imbalanced problem like fraud), and it never falls below the
absolute quality floor.
"""
from __future__ import annotations

from dataclasses import dataclass

PRIMARY_METRIC = "pr_auc"
ABSOLUTE_MIN = {"pr_auc": 0.70, "recall": 0.50}


@dataclass
class GateDecision:
    promote: bool
    reason: str
    challenger_score: float | None
    champion_score: float | None

    def as_dict(self) -> dict:
        return {
            "promote": self.promote,
            "reason": self.reason,
            "metric": PRIMARY_METRIC,
            "challenger": self.challenger_score,
            "champion": self.champion_score,
        }


def meets_absolute_minimum(metrics: dict) -> tuple[bool, str]:
    for key, floor in ABSOLUTE_MIN.items():
        value = metrics.get(key)
        if value is None or value < floor:
            return False, f"{key}={value} below minimum {floor}"
    return True, "meets minimum quality bar"


def decide(
    challenger: dict, champion: dict | None, min_delta: float = 0.005, sanity: dict | None = None
) -> GateDecision:
    """Compare two models evaluated on the *same* data.

    ``sanity`` optionally holds the challenger's metrics on the fixed benchmark;
    the absolute quality floor is checked there so a small, noisy production
    hold-out can never block (or wave through) a model on its own.
    """
    ok, why = meets_absolute_minimum(sanity if sanity is not None else challenger)
    ch = challenger.get(PRIMARY_METRIC)
    if not ok:
        return GateDecision(False, f"rejected: {why}", ch, champion.get(PRIMARY_METRIC) if champion else None)
    if champion is None or champion.get(PRIMARY_METRIC) is None:
        return GateDecision(True, "promoted: no current champion", ch, None)
    cp = champion[PRIMARY_METRIC]
    delta = ch - cp
    if delta >= min_delta:
        return GateDecision(True, f"promoted: {PRIMARY_METRIC} {ch:.4f} vs {cp:.4f} (+{delta:.4f})", ch, cp)
    return GateDecision(
        False,
        f"rejected: {PRIMARY_METRIC} {ch:.4f} vs champion {cp:.4f} (delta {delta:+.4f} < required +{min_delta})",
        ch,
        cp,
    )
