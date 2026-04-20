"""Gmail sync pipeline tests.

These use a hand-rolled in-memory ``GmailSyncPort`` fake so the service
layer is exercised without the ``googleapiclient`` dependency — the real
adapter's wire format is verified separately by ``test_gmail_parser``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from app.domain.models.user import AccountStatus, LinkedAccount
from app.integrations.google.base import GmailMessage
from app.integrations.google.gmail_sync import GmailSyncPort, _parse_gmail_message
from app.integrations.vault.stub import InMemorySecretStore
from app.repositories.mail import MailMessageRepository
from app.repositories.user import LinkedAccountRepository
from app.services.mail_service import MailService


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeGmail(GmailSyncPort):
    """In-memory Gmail double. Records which tokens were used so we can
    assert that the service actually pulled the refresh_token from the
    secret store (rather than, say, passing the vault_ref by accident)."""

    def __init__(self, messages: list[GmailMessage]) -> None:
        self._messages = {m.id: m for m in messages}
        self.tokens_seen: list[str] = []

    def list_inbox_ids(self, refresh_token: str, *, max_results: int = 25) -> list[str]:
        self.tokens_seen.append(refresh_token)
        return list(self._messages.keys())[:max_results]

    def fetch_message(self, refresh_token: str, msg_id: str) -> GmailMessage:
        self.tokens_seen.append(refresh_token)
        return self._messages[msg_id]


def _gmsg(msg_id: str, *, thread_id: str = "t1", subject: str = "Hello") -> GmailMessage:
    return GmailMessage(
        id=msg_id,
        thread_id=thread_id,
        from_address="sender@example.com",
        to_addresses=["vc@takshashilauniv.ac.in"],
        cc_addresses=[],
        subject=subject,
        snippet="Snippet…",
        body_text="Body",
        body_html="<p>Body</p>",
        received_at=datetime.now(timezone.utc),
        labels=["INBOX"],
    )


@pytest.fixture
def linked_account(db, sample_user) -> LinkedAccount:
    acct = LinkedAccount(
        app_user_id=sample_user.id,
        google_email="vc@takshashilauniv.ac.in",
        workspace_domain="takshashilauniv.ac.in",
        scopes=["https://www.googleapis.com/auth/gmail.modify"],
        vault_ref=f"oauth/{sample_user.id}/vc@takshashilauniv.ac.in",
        status=AccountStatus.ACTIVE,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return acct


@pytest.fixture
def wired_service(db, linked_account):
    """Assemble a ``MailService`` with all sync dependencies."""
    secrets = InMemorySecretStore()
    secrets.write(
        linked_account.vault_ref,
        {
            "refresh_token": "rt_test_123",
            "scopes": linked_account.scopes,
            "google_email": linked_account.google_email,
        },
    )
    gmail = _FakeGmail([_gmsg("g1"), _gmsg("g2", thread_id="t2")])
    svc = MailService(
        MailMessageRepository(db),
        accounts=LinkedAccountRepository(db),
        secrets=secrets,
        gmail=gmail,
    )
    return svc, gmail, linked_account


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_inbox_ingests_new_messages(wired_service):
    svc, gmail, acct = wired_service
    result = await svc.sync_inbox(acct.id, max_results=10)

    assert result.fetched == 2
    assert result.ingested == 2
    assert result.skipped == 0
    assert result.errors == 0

    # The refresh_token from the secret store must reach the Gmail client,
    # unchanged, without exposing the vault_ref.
    assert gmail.tokens_seen
    assert all(t == "rt_test_123" for t in gmail.tokens_seen)

    stored = svc.list_inbox(acct.id)
    assert {m.gmail_msg_id for m in stored} == {"g1", "g2"}


@pytest.mark.asyncio
async def test_sync_is_idempotent(wired_service):
    svc, _gmail, acct = wired_service
    r1 = await svc.sync_inbox(acct.id)
    r2 = await svc.sync_inbox(acct.id)

    assert r1.ingested == 2
    assert r2.ingested == 0
    assert r2.skipped == 2
    assert len(svc.list_inbox(acct.id)) == 2


@pytest.mark.asyncio
async def test_sync_stamps_last_sync_at(wired_service, db):
    svc, _gmail, acct = wired_service
    assert acct.last_sync_at is None
    await svc.sync_inbox(acct.id)
    db.refresh(acct)
    assert acct.last_sync_at is not None
    assert acct.last_sync_at.tzinfo is not None  # tz-aware


# ---------------------------------------------------------------------------
# Error paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_without_dependencies_raises(db):
    """Bare :class:`MailService` (no sync deps wired) must refuse to sync."""
    svc = MailService(MailMessageRepository(db))
    from app.core.exceptions import IntegrationError

    with pytest.raises(IntegrationError) as exc:
        await svc.sync_inbox(account_id=1)
    assert exc.value.code == "mail_sync_not_wired"


@pytest.mark.asyncio
async def test_sync_on_revoked_account_raises(db, wired_service):
    svc, _gmail, acct = wired_service
    acct.status = AccountStatus.REVOKED
    db.commit()

    from app.core.exceptions import IntegrationError

    with pytest.raises(IntegrationError) as exc:
        await svc.sync_inbox(acct.id)
    assert exc.value.code == "account_not_active"


@pytest.mark.asyncio
async def test_sync_wraps_sqlalchemy_error_on_account_load(wired_service):
    """Schema drift (e.g. an ORM column missing in the live DB) must surface
    as a structured ``IntegrationError``, not a raw 500 with a SQLAlchemy
    ``ProgrammingError`` stack trace. Regression guard for the
    ``contacts_synced_at`` incident.
    """
    from sqlalchemy.exc import ProgrammingError

    from app.core.exceptions import IntegrationError

    svc, _gmail, acct = wired_service

    def _boom(_account_id: int):
        raise ProgrammingError(
            "SELECT linked_account...",
            params=None,
            orig=Exception("column linked_account.contacts_synced_at does not exist"),
        )

    # Simulate a Postgres-side failure at the repository layer — the
    # service must catch SQLAlchemyError and wrap it.
    svc.accounts.get = _boom  # type: ignore[method-assign]

    with pytest.raises(IntegrationError) as exc:
        await svc.sync_inbox(acct.id)
    assert exc.value.code == "account_load_failed"


@pytest.mark.asyncio
async def test_sync_without_refresh_token_raises(db, sample_user):
    # Account exists but the secret store is empty — e.g. a bug wiped the row.
    acct = LinkedAccount(
        app_user_id=sample_user.id,
        google_email="other@takshashilauniv.ac.in",
        workspace_domain="takshashilauniv.ac.in",
        scopes=[],
        vault_ref="oauth/missing/other@takshashilauniv.ac.in",
        status=AccountStatus.ACTIVE,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)

    svc = MailService(
        MailMessageRepository(db),
        accounts=LinkedAccountRepository(db),
        secrets=InMemorySecretStore(),  # nothing written
        gmail=_FakeGmail([]),
    )

    from app.core.exceptions import IntegrationError

    with pytest.raises(IntegrationError) as exc:
        await svc.sync_inbox(acct.id)
    assert exc.value.code == "missing_refresh_token"


@pytest.mark.asyncio
async def test_sync_continues_past_single_message_failure(wired_service):
    """A bad message fetch must not abort the whole run — users would rather
    see N-1 messages than zero."""
    svc, gmail, acct = wired_service

    original_fetch = gmail.fetch_message

    def flaky(refresh_token, msg_id):
        if msg_id == "g1":
            raise RuntimeError("transient Gmail glitch")
        return original_fetch(refresh_token, msg_id)

    gmail.fetch_message = flaky  # type: ignore[assignment]

    result = await svc.sync_inbox(acct.id)
    assert result.fetched == 2
    assert result.ingested == 1
    assert result.errors == 1


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def test_factory_returns_stub_when_unconfigured(monkeypatch):
    from app.core.config import settings
    from app.integrations.google.factory import get_gmail_sync, reset_gmail_sync
    from app.integrations.google.gmail_sync import StubGmailSync

    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "")
    reset_gmail_sync()
    assert isinstance(get_gmail_sync(), StubGmailSync)
    reset_gmail_sync()


def test_factory_returns_real_when_configured(monkeypatch):
    from app.core.config import settings
    from app.integrations.google.factory import get_gmail_sync, reset_gmail_sync
    from app.integrations.google.gmail_sync import RealGmailSync

    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "test-id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "test-secret")
    reset_gmail_sync()
    assert isinstance(get_gmail_sync(), RealGmailSync)
    reset_gmail_sync()


# ---------------------------------------------------------------------------
# Parser — exercises the real adapter's payload decoder without the network.
# ---------------------------------------------------------------------------


def test_parse_gmail_message_extracts_bodies_and_addresses():
    import base64

    def b64(text: str) -> str:
        return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")

    raw: dict[str, Any] = {
        "id": "real_msg_1",
        "threadId": "real_thr_1",
        "snippet": "Hello from Gmail",
        "internalDate": "1713513600000",  # 2024-04-19 08:00:00 UTC
        "labelIds": ["INBOX", "UNREAD"],
        "payload": {
            "headers": [
                {"name": "From", "value": "Sender <sender@example.com>"},
                {"name": "To", "value": "VC <vc@takshashilauniv.ac.in>, dean@takshashilauniv.ac.in"},
                {"name": "Cc", "value": "registrar@takshashilauniv.ac.in"},
                {"name": "Subject", "value": "Test"},
            ],
            "mimeType": "multipart/alternative",
            "parts": [
                {
                    "mimeType": "text/plain",
                    "body": {"data": b64("Plain body")},
                },
                {
                    "mimeType": "text/html",
                    "body": {"data": b64("<p>HTML body</p>")},
                },
            ],
        },
    }
    out = _parse_gmail_message(raw)
    assert out.id == "real_msg_1"
    assert out.thread_id == "real_thr_1"
    assert out.from_address == "sender@example.com"
    assert out.to_addresses == [
        "vc@takshashilauniv.ac.in",
        "dean@takshashilauniv.ac.in",
    ]
    assert out.cc_addresses == ["registrar@takshashilauniv.ac.in"]
    assert out.subject == "Test"
    assert out.body_text == "Plain body"
    assert out.body_html == "<p>HTML body</p>"
    assert out.labels == ["INBOX", "UNREAD"]
    assert not out.has_attachment


def test_parse_gmail_message_flags_attachments():
    raw = {
        "id": "m1",
        "threadId": "t1",
        "snippet": "with attachment",
        "internalDate": "1700000000000",
        "labelIds": ["INBOX"],
        "payload": {
            "headers": [{"name": "From", "value": "x@y.com"}, {"name": "To", "value": "a@b.com"}],
            "mimeType": "multipart/mixed",
            "parts": [
                {"mimeType": "text/plain", "body": {"data": ""}},
                {
                    "mimeType": "application/pdf",
                    "filename": "report.pdf",
                    "body": {"attachmentId": "att-1", "size": 1234},
                },
            ],
        },
    }
    out = _parse_gmail_message(raw)
    assert out.has_attachment
    assert out.attachments == [
        {
            "filename": "report.pdf",
            "mime_type": "application/pdf",
            "size": 1234,
            "attachment_id": "att-1",
        }
    ]
