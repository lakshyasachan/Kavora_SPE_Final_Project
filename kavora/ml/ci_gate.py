"""CI model-quality gate (run by Jenkins on the freshly built image).

1. The model baked into the image must clear the absolute quality floor on the
   fixed benchmark - otherwise the build FAILS and nothing is deployed.
2. It is compared with the model currently serving production (fetched from
   the live API). The report says whether it will replace the champion; the
   final decision is re-checked in-cluster against live labelled traffic by the
   monitor, so a release can never downgrade production.

    python -m kavora.ml.ci_gate --champion-url http://<node-ip>:30080 --report /tmp/gate.json
"""
from __future__ import annotations

import argparse
import json
import sys

import httpx

from kavora.ml.gate import ABSOLUTE_MIN, PRIMARY_METRIC, decide, meets_absolute_minimum
from kavora.ml.train import load_bundle


def fetch_champion(url: str | None) -> dict | None:
    if not url:
        return None
    try:
        r = httpx.get(f"{url.rstrip('/')}/api/v1/models/champion", timeout=5)
        return r.json() if r.status_code == 200 else None
    except httpx.HTTPError as exc:
        print(f"[gate] production API not reachable ({exc}); comparing against the quality floor only")
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle", default="models/bundled")
    parser.add_argument("--champion-url", default=None)
    parser.add_argument("--min-delta", type=float, default=0.005)
    parser.add_argument("--report", default="gate-report.json")
    args = parser.parse_args()

    model, meta = load_bundle(args.bundle)
    candidate = model.metrics["benchmark"]
    ok, why = meets_absolute_minimum(candidate)
    champion = fetch_champion(args.champion_url)
    champ_metrics = (champion or {}).get("metrics", {}).get("benchmark")
    decision = decide(candidate, champ_metrics, args.min_delta)

    line = "-" * 64
    print(line)
    print(f" KAVORA MODEL QUALITY GATE   candidate bundle {meta.get('bundle_id')}")
    print(line)
    print(f" {'metric':<12}{'candidate':>12}{'champion':>12}{'floor':>10}")
    for key in ("pr_auc", "roc_auc", "precision", "recall", "f1"):
        champ_v = champ_metrics.get(key) if champ_metrics else None
        floor = ABSOLUTE_MIN.get(key, "")
        print(f" {key:<12}{candidate.get(key)!s:>12}{champ_v!s:>12}{floor!s:>10}")
    print(line)
    print(f" quality floor : {'PASS' if ok else 'FAIL'} ({why})")
    if champion:
        print(f" vs champion v{champion['version']}: {decision.reason}")
        print(" -> " + ("candidate will be PROMOTED after deploy" if decision.promote
                        else "candidate is NOT better: production keeps the current champion"))
    else:
        print(" no production champion yet -> candidate becomes the first champion")
    print(line)

    report = {
        "bundle_id": meta.get("bundle_id"),
        "metric": PRIMARY_METRIC,
        "candidate": candidate,
        "champion_version": champion.get("version") if champion else None,
        "champion": champ_metrics,
        "quality_floor_passed": ok,
        "expected_promotion": decision.promote if champion else True,
        "reason": decision.reason,
    }
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
