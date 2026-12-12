import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def bundle_dir(tmp_path_factory):
    """Train a small bundled model once for the whole test session."""
    from kavora.ml.train import train_bundle

    out = tmp_path_factory.mktemp("bundle")
    train_bundle(str(out), rows=15_000, seed=7)
    return str(out)


@pytest.fixture()
def api_env(tmp_path, bundle_dir, monkeypatch):
    monkeypatch.setenv("KAVORA_DB_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("VAULT_AUTH_METHOD", "none")
    monkeypatch.setenv("MODEL_BUNDLE_DIR", bundle_dir)
    monkeypatch.setenv("ADMIN_TOKEN", "test-token")
    monkeypatch.setenv("MODEL_POLL_SECONDS", "0.2")
    monkeypatch.delenv("LOGSTASH_HOST", raising=False)
    from kavora.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    os.environ.pop("KAVORA_DB_URL", None)
