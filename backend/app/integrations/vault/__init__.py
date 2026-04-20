"""SecretStore abstraction — DB-backed, Fernet-encrypted by default.

The package is named ``vault`` historically; today the default adapter is
``DbSecretStore`` (see ``db.py``). The Protocol lives in ``base.py``.
"""
from app.integrations.vault.base import SecretStore
from app.integrations.vault.db import DbSecretStore
from app.integrations.vault.factory import get_secret_store, reset_secret_store
from app.integrations.vault.stub import InMemorySecretStore

__all__ = [
    "SecretStore",
    "DbSecretStore",
    "InMemorySecretStore",
    "get_secret_store",
    "reset_secret_store",
]
