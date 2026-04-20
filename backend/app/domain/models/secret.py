"""Encrypted secret-at-rest row (replaces HashiCorp Vault for dev/MVP).

Each row stores a Fernet-encrypted JSON blob keyed by an opaque `path`
(e.g. ``oauth/{user_id}/{google_email}``). Callers go through the
``SecretStore`` Protocol — they never touch this model directly.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Secret(Base):
    """A single encrypted secret blob, addressed by a logical path."""

    __tablename__ = "secrets"

    # Logical path (PK). Mirrors the Vault KV path we previously used, so
    # existing `LinkedAccount.vault_ref` values remain valid pointers.
    path: Mapped[str] = mapped_column(String(512), primary_key=True)

    # Fernet ciphertext of a JSON-encoded dict. Fernet handles its own nonce,
    # timestamp, and MAC — we just store the token as bytes.
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
