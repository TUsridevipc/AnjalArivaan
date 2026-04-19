"""Secret store port.

Implementations:

- :class:`app.integrations.vault.db.DbSecretStore` — Fernet-encrypted rows in
  Postgres (default).
- :class:`app.integrations.vault.stub.InMemorySecretStore` — tests only.
- HashiCorp Vault / AWS KMS / etc. — future adapters can be registered in
  :mod:`app.integrations.vault.factory` without touching callers.
"""
from typing import Protocol


class SecretStore(Protocol):
    """Opaque key/value store for per-account secrets (OAuth refresh tokens, …)."""

    def write(self, path: str, data: dict) -> None: ...
    def read(self, path: str) -> dict | None: ...
    def delete(self, path: str) -> None: ...
