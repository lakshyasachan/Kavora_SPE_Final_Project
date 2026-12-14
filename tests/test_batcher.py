import asyncio

import numpy as np

from kavora.batcher import MicroBatcher
from kavora.ml.data import generate
from kavora.ml.model import train_model


class _Service:
    def __init__(self, model):
        self.model = model


def test_batched_scores_match_single_row_scores():
    X, y = generate(4_000, "normal", seed=11)
    model = train_model(X, y, seed=11)
    batcher = MicroBatcher(_Service(model), max_batch=16, max_wait_ms=20)
    batcher.start()

    async def run():
        return await asyncio.gather(*(batcher.score(X[i]) for i in range(50)))

    results = asyncio.run(run())
    batcher.stop()
    expected = model.predict_proba(X[:50])
    assert np.allclose([p for p, _ in results], expected)
    assert all(m is model for _, m in results)
    assert batcher.rows == 50
    assert batcher.batches < 50, "concurrent requests should share inference calls"
