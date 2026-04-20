"""Contacts, signature, OOO services (PRD §3.10).

:class:`ContactsService` supports full two-way sync with the Google People
API. Design mirrors :class:`app.services.mail_service.MailService`:

- A port (``GoogleContactsPort``) is injected — real or stub is picked by
  :func:`app.integrations.google.contacts_factory.get_google_contacts`.
- Per-row failures during ``sync_from_google`` are counted, never fatal —
  the user would rather see 99 of 100 contacts than zero.
- ``push_*`` mutations are fire-and-log: the local write commits first,
  then we call Google; if Google fails we surface a structured 502 and
  the local row is left with ``google_resource_name IS NULL`` so the next
  sync can backfill it.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from app.core.exceptions import (
    AuthorizationError,
    IntegrationError,
    NotFoundError,
)
from app.domain.models.contact import Contact, OutOfOffice, SignatureTemplate
from app.domain.models.user import AccountStatus, LinkedAccount
from app.domain.schemas.contact import (
    ContactCreate,
    ContactUpdate,
    OutOfOfficeCreate,
    SignatureCreate,
)
from app.integrations.google.base import GoogleMailClient
from app.integrations.google.contacts_sync import (
    GoogleContact,
    GoogleContactsPort,
)
from app.integrations.vault.base import SecretStore
from app.repositories.contact import (
    ContactRepository,
    OutOfOfficeRepository,
    SignatureRepository,
)
from app.repositories.user import LinkedAccountRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ContactSyncSummary:
    """Per-account summary of a :meth:`ContactsService.sync_from_google` run."""

    fetched: int
    created: int
    updated: int
    unchanged: int
    errors: int


class ContactsService:
    """Two-way Google People API sync + local CRUD.

    ``accounts`` / ``secrets`` / ``google`` are optional so existing callers
    that only use :meth:`list` / :meth:`create` (with no push) don't have to
    thread them through. Sync-capable wiring must provide all four.
    """

    def __init__(
        self,
        repo: ContactRepository,
        *,
        accounts: LinkedAccountRepository | None = None,
        secrets: SecretStore | None = None,
        google: GoogleContactsPort | None = None,
    ) -> None:
        self.repo = repo
        self.accounts = accounts
        self.secrets = secrets
        self.google = google

    # ---- Local reads -----------------------------------------------------

    def list(
        self, account_id: int, limit: int = 200, offset: int = 0
    ) -> list[Contact]:
        return list(
            self.repo.list_for_account(account_id, limit=limit, offset=offset)
        )

    def get(self, account_id: int, contact_id: int) -> Contact:
        c = self.repo.get(contact_id)
        if not c or c.owner_account_id != account_id:
            raise NotFoundError(f"Contact {contact_id} not found")
        return c

    # ---- Local create / update / delete + push to Google -----------------

    def create(self, account_id: int, payload: ContactCreate) -> Contact:
        """Create a local contact. If Google sync is wired, push to Google and
        stamp the returned ``resource_name`` + ``etag`` on the local row so
        subsequent updates can round-trip.
        """
        data = payload.normalize()
        c = Contact(
            owner_account_id=account_id,
            name=data.name or "",
            emails=list(data.emails),
            phones=list(data.phones),
            org=data.org,
            title=data.title,
            note=data.note,
            tags=list(data.tags),
        )
        self.repo.add(c)
        self.repo.commit()
        self.repo.db.refresh(c)

        if self._sync_wired():
            try:
                refresh_token = self._load_refresh_token(account_id)
                pushed = self.google.create_contact(  # type: ignore[union-attr]
                    refresh_token, _contact_to_google(c)
                )
                c.google_resource_name = pushed.resource_name
                c.google_etag = pushed.etag
                c.last_synced_at = datetime.now(timezone.utc)
                self.repo.commit()
            except IntegrationError:
                # Local row is safe; re-raise so the API returns 502 with a
                # structured code. Next sync_from_google will pick this up.
                raise
            except Exception as e:  # noqa: BLE001
                logger.exception(
                    "contact_push_create_failed", extra={"contact_id": c.id}
                )
                raise IntegrationError(
                    f"Could not push new contact to Google: {e}",
                    code="contacts_push_failed",
                ) from e
        return c

    def update(
        self, account_id: int, contact_id: int, payload: ContactUpdate
    ) -> Contact:
        """Partial-update a local contact + mirror the change to Google.

        Fields left ``None`` on the payload are preserved as-is.
        """
        c = self.get(account_id, contact_id)
        merged = _merge_update(c, payload)

        c.name = merged["name"]
        c.emails = merged["emails"]
        c.phones = merged["phones"]
        c.org = merged["org"]
        c.title = merged["title"]
        c.note = merged["note"]
        c.tags = merged["tags"]
        self.repo.commit()

        if self._sync_wired() and c.google_resource_name and c.google_etag:
            try:
                refresh_token = self._load_refresh_token(account_id)
                pushed = self.google.update_contact(  # type: ignore[union-attr]
                    refresh_token, _contact_to_google(c)
                )
                c.google_etag = pushed.etag
                c.last_synced_at = datetime.now(timezone.utc)
                self.repo.commit()
            except IntegrationError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.exception(
                    "contact_push_update_failed", extra={"contact_id": c.id}
                )
                raise IntegrationError(
                    f"Could not push updated contact to Google: {e}",
                    code="contacts_push_failed",
                ) from e
        return c

    def delete(self, account_id: int, contact_id: int) -> None:
        """Delete a local contact + mirror the deletion to Google (if linked).

        Order is Google-first — if Google rejects, we don't drop the local
        row. The user can retry and we stay consistent.
        """
        c = self.get(account_id, contact_id)

        if self._sync_wired() and c.google_resource_name:
            try:
                refresh_token = self._load_refresh_token(account_id)
                self.google.delete_contact(  # type: ignore[union-attr]
                    refresh_token, c.google_resource_name
                )
            except IntegrationError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.exception(
                    "contact_push_delete_failed", extra={"contact_id": c.id}
                )
                raise IntegrationError(
                    f"Could not delete contact at Google: {e}",
                    code="contacts_push_failed",
                ) from e

        self.repo.db.delete(c)
        self.repo.commit()

    # ---- Sync from Google ------------------------------------------------

    def sync_from_google(
        self, account_id: int, *, max_results: int = 250
    ) -> ContactSyncSummary:
        """Pull all contacts for the linked account from the People API.

        Upsert by ``google_resource_name`` — a row with that key is updated
        in place, anything else is created. Per-row failures are counted.
        """
        logger.info(
            "contacts_sync_start",
            extra={"account_id": account_id, "max_results": max_results},
        )
        if not self._sync_wired():
            raise IntegrationError(
                "ContactsService was constructed without sync dependencies. "
                "Wire accounts / secrets / google via dependency injection.",
                code="contacts_sync_not_wired",
            )

        acct = self._load_active_account(account_id)
        refresh_token = self._load_refresh_token(account_id)

        try:
            rows = self.google.list_contacts(  # type: ignore[union-attr]
                refresh_token, max_results=max_results
            )
        except IntegrationError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.exception(
                "contacts_list_failed_unexpected", extra={"account_id": account_id}
            )
            raise IntegrationError(
                f"People API list failed: {e}", code="contacts_list_failed"
            ) from e

        created = updated = unchanged = errors = 0
        for g in rows:
            try:
                outcome = self._upsert_one(account_id, g)
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "contacts_upsert_failed",
                    extra={
                        "account_id": account_id,
                        "resource_name": g.resource_name,
                        "err": str(e),
                    },
                )
                errors += 1
                continue
            if outcome == "created":
                created += 1
            elif outcome == "updated":
                updated += 1
            else:
                unchanged += 1

        try:
            acct.contacts_synced_at = datetime.now(timezone.utc)
            self.accounts.commit()  # type: ignore[union-attr]
        except Exception as e:  # noqa: BLE001
            logger.exception(
                "contacts_last_synced_commit_failed",
                extra={"account_id": account_id},
            )
            raise IntegrationError(
                f"Could not persist contacts_synced_at: {e}",
                code="contacts_commit_failed",
            ) from e

        summary = ContactSyncSummary(
            fetched=len(rows),
            created=created,
            updated=updated,
            unchanged=unchanged,
            errors=errors,
        )
        # NOTE: do NOT splat summary.__dict__ into `extra` — `created` collides
        # with LogRecord's reserved attribute and raises KeyError at log time.
        logger.info(
            "contacts_sync_done",
            extra={
                "account_id": account_id,
                "fetched": summary.fetched,
                "created_count": summary.created,
                "updated_count": summary.updated,
                "unchanged_count": summary.unchanged,
                "errors_count": summary.errors,
            },
        )
        return summary

    # ---- private helpers --------------------------------------------------

    def _sync_wired(self) -> bool:
        return bool(self.accounts and self.secrets and self.google)

    def _upsert_one(self, account_id: int, g: GoogleContact) -> str:
        existing = self.repo.get_by_resource_name(account_id, g.resource_name)
        if existing is None:
            row = Contact(
                owner_account_id=account_id,
                name=g.display_name,
                emails=list(g.emails),
                phones=list(g.phones),
                org=g.organization,
                title=g.title,
                note=g.note,
                tags=list(g.group_resource_names),
                google_resource_name=g.resource_name,
                google_etag=g.etag,
                last_synced_at=datetime.now(timezone.utc),
            )
            self.repo.add(row)
            self.repo.commit()
            return "created"

        if existing.google_etag == g.etag:
            return "unchanged"

        existing.name = g.display_name
        existing.emails = list(g.emails)
        existing.phones = list(g.phones)
        existing.org = g.organization
        existing.title = g.title
        existing.note = g.note
        existing.tags = list(g.group_resource_names)
        existing.google_etag = g.etag
        existing.last_synced_at = datetime.now(timezone.utc)
        self.repo.commit()
        return "updated"

    def _load_active_account(self, account_id: int) -> LinkedAccount:
        assert self.accounts is not None
        acct = self.accounts.get(account_id)
        if not acct:
            raise NotFoundError(f"LinkedAccount {account_id} not found")
        if acct.status != AccountStatus.ACTIVE:
            raise IntegrationError(
                f"Account {acct.google_email} is {acct.status.value}; relink it to sync.",
                code="account_not_active",
            )
        return acct

    def _load_refresh_token(self, account_id: int) -> str:
        assert self.accounts is not None and self.secrets is not None
        acct = self._load_active_account(account_id)
        data = self.secrets.read(acct.vault_ref)
        token = (data or {}).get("refresh_token") if data else None
        if not token:
            raise IntegrationError(
                f"No refresh token on file for {acct.google_email}; relink the account.",
                code="missing_refresh_token",
            )
        return token


# ---------------------------------------------------------------------------
# Module helpers — pure functions, trivial to unit test
# ---------------------------------------------------------------------------


def _contact_to_google(c: Contact) -> GoogleContact:
    """Adapt a persisted :class:`Contact` to the People API DTO."""
    return GoogleContact(
        resource_name=c.google_resource_name or "",
        etag=c.google_etag or "",
        display_name=c.name,
        emails=list(c.emails or []),
        phones=list(c.phones or []),
        organization=c.org,
        title=c.title,
        note=c.note,
        group_resource_names=list(c.tags or []),
    )


def _merge_update(c: Contact, payload: ContactUpdate) -> dict:
    """Apply a PATCH payload to a :class:`Contact`'s field snapshot.

    Canonical fields win when both the canonical and convenience aliases
    are set in the same request (e.g. ``name`` beats ``display_name``).
    ``None`` means "don't touch".
    """
    name = payload.name if payload.name is not None else payload.display_name
    emails = payload.emails
    if emails is None and payload.email is not None:
        emails = [payload.email] if payload.email else []
    phones = payload.phones
    if phones is None and payload.phone_e164 is not None:
        phones = [payload.phone_e164] if payload.phone_e164 else []
    org = payload.org if payload.org is not None else payload.organization
    tags = payload.tags
    if tags is None and payload.relationship is not None:
        tags = [payload.relationship] if payload.relationship else []

    return {
        "name": c.name if name is None else name,
        "emails": list(c.emails or []) if emails is None else list(emails),
        "phones": list(c.phones or []) if phones is None else list(phones),
        "org": c.org if org is None else org,
        "title": c.title if payload.title is None else payload.title,
        "note": c.note if payload.note is None else payload.note,
        "tags": list(c.tags or []) if tags is None else list(tags),
    }


# ---------------------------------------------------------------------------
# Signature + OOO services (unchanged)
# ---------------------------------------------------------------------------


class SignatureService:
    def __init__(
        self, repo: SignatureRepository, google_mail: GoogleMailClient
    ) -> None:
        self.repo = repo
        self.google_mail = google_mail

    def create(
        self, account_id: int, payload: SignatureCreate
    ) -> SignatureTemplate:
        s = SignatureTemplate(owner_account_id=account_id, **payload.model_dump())
        self.repo.add(s)
        self.repo.commit()
        return s

    async def set_default(
        self, account_id: int, signature_id: int
    ) -> SignatureTemplate:
        sig = self.repo.get_or_404(signature_id)
        if sig.owner_account_id != account_id:
            raise AuthorizationError("signature does not belong to this account")
        for existing in self.repo.list_for_account(account_id, limit=100):
            existing.is_default = existing.id == signature_id
        self.repo.commit()
        await self.google_mail.update_signature(account_id, sig.html)
        return sig


class OutOfOfficeService:
    def __init__(
        self, repo: OutOfOfficeRepository, google_mail: GoogleMailClient
    ) -> None:
        self.repo = repo
        self.google_mail = google_mail

    async def set_ooo(
        self, account_id: int, payload: OutOfOfficeCreate
    ) -> OutOfOffice:
        existing = self.repo.active_for_account(account_id)
        if existing:
            existing.active = False
        ooo = OutOfOffice(
            owner_account_id=account_id, active=True, **payload.model_dump()
        )
        self.repo.add(ooo)
        self.repo.commit()
        await self.google_mail.set_vacation(
            account_id, payload.message, payload.starts_at, payload.ends_at
        )
        return ooo

    def clear(self, account_id: int) -> None:
        existing = self.repo.active_for_account(account_id)
        if existing:
            existing.active = False
            existing.ends_at = datetime.now(timezone.utc)
            self.repo.commit()
