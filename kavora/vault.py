"""HashiCorp Vault client.

In Kubernetes the pod authenticates with its ServiceAccount token
(Vault "kubernetes" auth method) - no static secret is mounted into the
container. Locally a dev token can be used instead.
"""
from __future__ import annotations

import logging
import time

from kavora.config import Settings

log = logging.getLogger("kavora.vault")

SA_TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"


class VaultUnavailable(RuntimeError):
    pass


class SecretStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = None

    @property
    def enabled(self) -> bool:
        return self.settings.vault_auth_method != "none" and bool(self.settings.vault_addr)

    def _login(self):
        import hvac

        client = hvac.Client(url=self.settings.vault_addr, timeout=5)
        method = self.settings.vault_auth_method
        if method == "kubernetes":
            with open(SA_TOKEN_PATH, encoding="utf-8") as fh:
                jwt = fh.read().strip()
            hvac.api.auth_methods.Kubernetes(client.adapter).login(role=self.settings.vault_role, jwt=jwt)
        elif method == "token":
            client.token = self.settings.vault_token
        else:
            raise VaultUnavailable(f"unsupported VAULT_AUTH_METHOD={method}")
        if not client.is_authenticated():
            raise VaultUnavailable("vault authentication failed")
        log.info(
            "authenticated to vault",
            extra={"event": "vault_login", "auth_method": method, "vault_role": self.settings.vault_role},
        )
        return client

    def read(self, path: str, attempts: int = 30, delay: float = 2.0) -> dict:
        """Read a KV-v2 secret, retrying while Vault starts up."""
        if not self.enabled:
            return {}
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                if self._client is None:
                    self._client = self._login()
                resp = self._client.secrets.kv.v2.read_secret_version(
                    path=path, mount_point=self.settings.vault_mount, raise_on_deleted_version=True
                )
                log.info("secret loaded from vault", extra={"event": "vault_read", "secret_path": path})
                return resp["data"]["data"]
            except Exception as exc:  # network errors, sealed vault, missing secret...
                last_error = exc
                self._client = None
                log.warning(
                    "vault not ready (%s/%s): %s", attempt, attempts, exc, extra={"event": "vault_retry"}
                )
                time.sleep(delay)
        raise VaultUnavailable(f"could not read {path} from vault: {last_error}")


def resolve_database_url(settings: Settings, store: SecretStore) -> str:
    if settings.db_url:
        return settings.db_url
    if store.enabled:
        s = store.read(settings.vault_db_path)
        return (
            f"postgresql+psycopg2://{s['username']}:{s['password']}"
            f"@{s.get('host', 'postgres')}:{s.get('port', 5432)}/{s.get('dbname', 'kavora')}"
        )
    return "sqlite:///./kavora-local.db"


def resolve_admin_token(settings: Settings, store: SecretStore) -> str:
    if store.enabled:
        try:
            token = store.read(settings.vault_api_path).get("admin_token")
            if token:
                return token
        except VaultUnavailable:
            log.error("admin token unavailable from vault; admin API disabled")
            return ""
    return settings.admin_token or "local-admin-token"
