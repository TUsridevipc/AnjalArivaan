"""DB-backed ``SecretStore`` with Fernet encryption-at-rest.

Replaces HashiCorp Vault for dev/MVP. The Protocol surface is unchanged, so
callers (notably ``AccountService``) don't know they moved.

Design notes
------------
- **Encryption** — `cryptography.fernet.Fernet` (AES-128-CBC + HMAC-SHA256,
  urlsafe-base64 token). Fernet handles its own IV, MAC, and timestamp, so
  we just store the token as ``bytes``.
- **Key rotation** — supports a list of keys in ``SECRET_ENCRYPTION_KEY``
  (comma-separated). ``MultiFernet`` tries each in order on decrypt, encrypts
  with the first. To rotate: prepend the new key, redeploy, re-save each
  secret, then drop the old key.
- **Session ownership** — each call opens its own short DB session via
  ``session_scope``. This keeps the store usable from both the FastAPI
  request path (where a per-request session already exists) and background
  workers, without leaking session lifecycle into the Protocol.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import session_scope
from app.core.exceptions import IntegrationError
from app.domain.models.secret import Secret
from app.integrations.vault.base import SecretStore

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractContextManager[Session]]


def _build_fernet(key_material: str) -> MultiFernet:
    """Parse ``SECRET_ENCRYPTION_KEY`` (comma-separated) into a MultiFernet."""
    keys = [k.strip() for k in key_material.split(",") if k.strip()]
    if not keys:
        raise IntegrationError(
            "SECRET_ENCRYPTION_KEY is empty; cannot initialize DbSecretStore",
            code="secret_store_misconfigured",
        )
    try:
        fernets = [Fernet(k.encode()) for k in keys]
    except (ValueError, TypeError) as e:
        raise IntegrationError(
            "SECRET_ENCRYPTION_KEY is not a valid Fernet key "
            "(url-safe base64 of 32 bytes). "
            "Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())\"",
            code="secret_store_misconfigured",
        ) from e
    return MultiFernet(fernets)


class DbSecretStore(SecretStore):
    """Encrypted, DB-backed implementation of the SecretStore Protocol.

    Parameters
    ----------
    fernet:
        Pre-built MultiFernet (useful for tests). Defaults to one built from
        ``settings.SECRET_ENCRYPTION_KEY``.
    session_factory:
        A zero-arg callable returning a context-managed ``Session``. Defaults
        to :func:`app.core.database.session_scope`. Tests inject a factory
        bound to the in-memory test engine.
    """

    def __init__(
        self,
        fernet: MultiFernet | None = None,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self._fernet = fernet or _build_fernet(settings.SECRET_ENCRYPTION_KEY)
        self._session_factory: SessionFactory = session_factory or session_scope

    # ---- SecretStore surface ----------------------------------------------

    def write(self, path: str, data: dict) -> None:
        ciphertext = self._fernet.encrypt(json.dumps(data).encode("utf-8"))
        with self._session_factory() as db:
            # Upsert. On Postgres we use ON CONFLICT; on SQLite (tests) we
            # fall back to delete-then-insert semantics via the ORM.
            if db.bind.dialect.name == "postgresql":
                stmt = pg_insert(Secret).values(path=path, ciphertext=ciphertext)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["path"],
                    set_={"ciphertext": ciphertext},
                )
                db.execute(stmt)
            else:
                existing = db.get(Secret, path)
                if existing is None:
                    db.add(Secret(path=path, ciphertext=ciphertext))
                else:
                    existing.ciphertext = ciphertext

    def read(self, path: str) -> dict | None:
        with self._session_factory() as db:
            row = db.get(Secret, path)
            if row is None:
                return None
            try:
                plaintext = self._fernet.decrypt(row.ciphertext)
            except InvalidToken as e:
                # Either the key rotated without re-encrypting this row, or
                # the ciphertext is corrupted. Either way, fail loud — a
                # silent ``None`` would let callers treat a bad secret as
                # "not linked" and re-issue OAuth.
                logger.error("Failed to decrypt secret at path=%s", path)
                raise IntegrationError(
                    f"Secret at '{path}' could not be decrypted "
                    "(key rotation or corruption?)",
                    code="secret_decrypt_failed",
                ) from e
        return json.loads(plaintext.decode("utf-8"))

    def delete(self, path: str) -> None:
        with self._session_factory() as db:
            row = db.get(Secret, path)
            if row is not None:
                db.delete(row)
