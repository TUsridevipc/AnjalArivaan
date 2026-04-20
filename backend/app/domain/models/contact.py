"""Contacts, signatures, out-of-office (PRD §3.10)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Contact(Base):
    """Per-account contact, two-way synced with Google People API (PRD §3.10).

    ``google_resource_name`` + ``google_etag`` are the People API coordinates.
    We store them together because updates require BOTH: the resource name
    picks the row, the etag provides optimistic concurrency — an update
    with a stale etag is rejected by Google (HTTP 412).

    Rows that originate locally (no People API push yet) have
    ``google_resource_name IS NULL``. The service layer treats that as
    "needs push on next sync" rather than "orphaned".
    """

    __tablename__ = "contact"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_account_id: Mapped[int] = mapped_column(
        ForeignKey("linked_account.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    emails: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    phones: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    org: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str | None] = mapped_column(String(128))
    note: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    google_resource_name: Mapped[str | None] = mapped_column(
        String(255), unique=False, index=True
    )
    google_etag: Mapped[str | None] = mapped_column(String(255))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class SignatureTemplate(Base):
    """Gmail signature pushed via settings.basic scope (PRD §3.10)."""

    __tablename__ = "signature_template"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_account_id: Mapped[int] = mapped_column(
        ForeignKey("linked_account.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    html: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class OutOfOffice(Base):
    """OOO with delegate routing (PRD §3.10)."""

    __tablename__ = "out_of_office"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_account_id: Mapped[int] = mapped_column(
        ForeignKey("linked_account.id"), nullable=False, index=True
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    delegate_user_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id"))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
