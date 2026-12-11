"""Runtime configuration, read once from environment variables."""
from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from functools import lru_cache

from kavora import __version__


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    service_name: str
    app_version: str
    build_number: str
    git_commit: str
    pod_name: str

    # Database: an explicit URL wins, otherwise credentials come from Vault.
    db_url: str | None

    # HashiCorp Vault
    vault_addr: str | None
    vault_auth_method: str  # kubernetes | token | none
    vault_role: str
    vault_token: str | None
    vault_mount: str
    vault_db_path: str
    vault_api_path: str

    # Centralised logging (Logstash TCP json_lines input)
    logstash_host: str | None
    logstash_port: int
    log_level: str

    # Models
    bundle_dir: str
    model_poll_seconds: float

    # Fallback admin token for local development only
    admin_token: str | None

    # API worker threads for synchronous (CPU-bound) endpoints
    worker_threads: int

    # Monitor / MLOps loop
    monitor_interval_s: float
    drift_window_s: int
    drift_min_samples: int
    drift_psi_threshold: float
    retrain_cooldown_s: int
    retrain_min_frauds: int
    promotion_min_delta: float

    @property
    def build_id(self) -> str:
        return f"{self.git_commit}-{self.build_number}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        service_name=_env("KAVORA_SERVICE", "kavora-api"),
        app_version=_env("APP_VERSION", __version__),
        build_number=_env("BUILD_NUMBER", "local"),
        git_commit=_env("GIT_COMMIT", "dev")[:8],
        pod_name=_env("POD_NAME", socket.gethostname()),
        db_url=_env("KAVORA_DB_URL"),
        vault_addr=_env("VAULT_ADDR"),
        vault_auth_method=_env("VAULT_AUTH_METHOD", "none"),
        vault_role=_env("VAULT_ROLE", "kavora"),
        vault_token=_env("VAULT_TOKEN"),
        vault_mount=_env("VAULT_KV_MOUNT", "secret"),
        vault_db_path=_env("VAULT_DB_PATH", "kavora/database"),
        vault_api_path=_env("VAULT_API_PATH", "kavora/api"),
        logstash_host=_env("LOGSTASH_HOST"),
        logstash_port=int(_env("LOGSTASH_PORT", "5000")),
        log_level=_env("LOG_LEVEL", "INFO"),
        bundle_dir=_env("MODEL_BUNDLE_DIR", "models/bundled"),
        model_poll_seconds=float(_env("MODEL_POLL_SECONDS", "5")),
        admin_token=_env("ADMIN_TOKEN"),
        worker_threads=int(_env("WORKER_THREADS", "8")),
        monitor_interval_s=float(_env("MONITOR_INTERVAL_S", "15")),
        drift_window_s=int(_env("DRIFT_WINDOW_S", "180")),
        drift_min_samples=int(_env("DRIFT_MIN_SAMPLES", "300")),
        drift_psi_threshold=float(_env("DRIFT_PSI_THRESHOLD", "0.2")),
        retrain_cooldown_s=int(_env("RETRAIN_COOLDOWN_S", "90")),
        retrain_min_frauds=int(_env("RETRAIN_MIN_FRAUDS", "50")),
        promotion_min_delta=float(_env("PROMOTION_MIN_DELTA", "0.005")),
    )
