"""Train the baseline model that ships inside the Docker image.

    python -m kavora.ml.train --out models/bundled
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import joblib

from kavora.ml.data import benchmark_dataset, reference_dataset
from kavora.ml.model import FraudModel, evaluate, train_model


def train_bundle(out_dir: str, rows: int = 60_000, seed: int = 42) -> dict:
    t0 = time.time()
    X, y = reference_dataset(rows, seed)
    model = train_model(X, y, seed=seed, source="bundled")
    Xb, yb = benchmark_dataset()
    model.metrics = {"benchmark": evaluate(model, Xb, yb)}
    model.training_summary["duration_s"] = round(time.time() - t0, 2)
    model.training_summary["data"] = f"reference snapshot ({rows} rows, seed {seed})"

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, out / "model.joblib", compress=3)
    meta = {
        "bundle_id": f"{os.getenv('GIT_COMMIT', 'dev')[:8]}-{os.getenv('BUILD_NUMBER', 'local')}",
        **model.summary(),
    }
    (out / "metadata.json").write_text(json.dumps(meta, indent=2))
    return meta


def load_bundle(bundle_dir: str) -> tuple[FraudModel, dict]:
    path = Path(bundle_dir)
    model: FraudModel = joblib.load(path / "model.joblib")
    meta = json.loads((path / "metadata.json").read_text())
    model.source = f"bundled:{meta.get('bundle_id', 'unknown')}"
    return model, meta


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="models/bundled")
    parser.add_argument("--rows", type=int, default=60_000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    meta = train_bundle(args.out, args.rows, args.seed)
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
