"""Factory for SecretStore implementations.

The name ``vault`` is preserved for backwards compatibility, but the default
backend is now the DB-backed, Fernet-encrypted ``DbSecretStore``. HashiCorp
Vault can be reintroduced later without any service-layer changes — just
add a new adapter and register it here.
"""
from app.core.config import settings
from app.integrations.vault.base import SecretStore
from app.integrations.vault.db import DbSecretStore
from app.integrations.vault.stub import InMemorySecretStore

_singleton: SecretStore | None = None


def get_secret_store() -> SecretStore:
    """Return a process-wide ``SecretStore``. Chosen by ``SECRET_STORE_PROVIDER``."""
    global _singleton
    if _singleton is None:
        if settings.SECRET_STORE_PROVIDER == "memory":
            _singleton = InMemorySecretStore()
        else:
            _singleton = DbSecretStore()
    return _singleton


def reset_secret_store() -> None:
    """Test hook — drop the cached singleton so the next call rebuilds it."""
    global _singleton
    _singleton = None
