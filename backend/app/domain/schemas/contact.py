"""Contact / signature / OOO DTOs.

The contact schemas expose BOTH the canonical multi-value shape (``emails``,
``phones``, ``tags``) that mirrors the People API, AND the
single-value convenience fields the current frontend renders (``email``,
``phone_e164``, ``organization``, ``relationship``). The single-value
fields are computed from the first entry in the canonical list — that's a
pragmatic compromise while the UI catches up; new UI work should consume
the canonical arrays.
"""
from datetime import datetime

from pydantic import BaseModel, Field, computed_field

from app.domain.schemas.common import ORMModel


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------


class ContactCreate(BaseModel):
    """Input for ``POST /contacts``.

    Accepts both the canonical arrays AND the simpler single-value fields
    the existing UI sends; ``__post_init__``-style coalescing happens in
    :meth:`normalize` so services see a single canonical shape.
    """

    # Canonical shape
    name: str | None = None
    emails: list[str] = []
    phones: list[str] = []
    org: str | None = None
    title: str | None = None
    note: str | None = None
    tags: list[str] = []

    # Convenience shape — FE-compatible aliases
    display_name: str | None = None
    email: str | None = None
    phone_e164: str | None = None
    organization: str | None = None
    relationship: str | None = None

    def normalize(self) -> "ContactCreate":
        """Fold convenience fields into the canonical arrays. Idempotent."""
        name = self.name or self.display_name
        emails = list(self.emails)
        if self.email and self.email not in emails:
            emails.insert(0, self.email)
        phones = list(self.phones)
        if self.phone_e164 and self.phone_e164 not in phones:
            phones.insert(0, self.phone_e164)
        org = self.org or self.organization
        tags = list(self.tags)
        if self.relationship and self.relationship not in tags:
            tags.insert(0, self.relationship)
        return ContactCreate(
            name=name or (emails[0] if emails else ""),
            emails=emails,
            phones=phones,
            org=org,
            title=self.title,
            note=self.note,
            tags=tags,
        )


class ContactUpdate(BaseModel):
    """Partial update body for ``PATCH /contacts/{id}``.

    All fields optional; ``None`` means "don't touch". The service merges
    provided fields onto the existing row before pushing to Google.
    """

    name: str | None = None
    emails: list[str] | None = None
    phones: list[str] | None = None
    org: str | None = None
    title: str | None = None
    note: str | None = None
    tags: list[str] | None = None

    # Convenience aliases (same semantics as ContactCreate)
    display_name: str | None = None
    email: str | None = None
    phone_e164: str | None = None
    organization: str | None = None
    relationship: str | None = None


class ContactOut(ORMModel):
    """Output model. Exposes canonical arrays + FE-compatible aliases."""

    id: int
    owner_account_id: int
    name: str
    emails: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)
    org: str | None = None
    title: str | None = None
    note: str | None = None
    tags: list[str] = Field(default_factory=list)
    google_resource_name: str | None = None
    google_etag: str | None = None
    last_synced_at: datetime | None = None
    updated_at: datetime

    # --- FE-compatible computed fields -------------------------------------

    @computed_field  # type: ignore[prop-decorator]
    @property
    def display_name(self) -> str:
        return self.name

    @computed_field  # type: ignore[prop-decorator]
    @property
    def email(self) -> str:
        return self.emails[0] if self.emails else ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def phone_e164(self) -> str | None:
        return self.phones[0] if self.phones else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def organization(self) -> str | None:
        return self.org

    @computed_field  # type: ignore[prop-decorator]
    @property
    def relationship(self) -> str | None:
        return self.tags[0] if self.tags else None


class ContactSyncResult(BaseModel):
    """Summary returned by ``POST /contacts/sync``."""

    fetched: int  # how many rows Google returned
    created: int  # new local rows
    updated: int  # existing rows whose fields changed
    unchanged: int  # skipped — no-op
    errors: int  # per-row ingest failures


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------


class SignatureCreate(BaseModel):
    name: str
    html: str
    is_default: bool = False


class SignatureOut(ORMModel):
    id: int
    owner_account_id: int
    name: str
    html: str
    is_default: bool


# ---------------------------------------------------------------------------
# Out of office
# ---------------------------------------------------------------------------


class OutOfOfficeCreate(BaseModel):
    message: str
    delegate_user_id: int | None = None
    starts_at: datetime
    ends_at: datetime


class OutOfOfficeOut(ORMModel):
    id: int
    owner_account_id: int
    message: str
    delegate_user_id: int | None
    starts_at: datetime
    ends_at: datetime
    active: bool
