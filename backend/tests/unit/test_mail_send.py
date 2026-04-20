"""Tests for MailService.send_message and the RFC 822 builder.

Layered the same way as ``test_mail_sync``: a hand-rolled fake
``GmailSyncPort`` captures what would have been sent, and we assert on
the captured payloads. The real adapter's wire format for the MIME
payload is exercised directly in ``test_rfc822_builder``.
"""
from __future__ import annotations

import base64

import pytest

from app.core.exceptions import IntegrationError
from app.domain.models.user import AccountStatus, LinkedAccount
from app.integrations.google.gmail_sync import (
    GmailSyncPort,
    SendResult,
    _build_rfc822,
)
from app.integrations.vault.stub import InMemorySecretStore
from app.repositories.mail import MailMessageRepository
from app.repositories.user import LinkedAccountRepository
from app.services.mail_service import MailService


# ---------------------------------------------------------------------------
# Fake Gmail — captures send calls.
# ---------------------------------------------------------------------------


class _FakeGmailSend(GmailSyncPort):
    """Only implements ``send_message`` (plus no-op readers) — we never
    exercise list/fetch paths in these tests."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def list_inbox_ids(self, refresh_token, *, max_results=25):  # pragma: no cover
        return []

    def fetch_message(self, refresh_token, msg_id):  # pragma: no cover
        raise NotImplementedError

    def send_message(
        self,
        refresh_token,
        *,
        from_address,
        to,
        cc=None,
        bcc=None,
        subject,
        body_text,
        body_html=None,
        in_reply_to=None,
        references=None,
        thread_id=None,
    ):
        self.sent.append(
            {
                "refresh_token": refresh_token,
                "from": from_address,
                "to": to,
                "cc": cc or [],
                "bcc": bcc or [],
                "subject": subject,
                "body_text": body_text,
                "body_html": body_html,
                "in_reply_to": in_reply_to,
                "references": references or [],
                "thread_id": thread_id,
            }
        )
        return SendResult(
            message_id=f"sent_{len(self.sent):03d}",
            thread_id=thread_id or f"sent_{len(self.sent):03d}",
        )


@pytest.fixture
def linked_account(db, sample_user) -> LinkedAccount:
    acct = LinkedAccount(
        app_user_id=sample_user.id,
        google_email="vc@takshashilauniv.ac.in",
        workspace_domain="takshashilauniv.ac.in",
        scopes=[
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.send",
        ],
        vault_ref=f"oauth/{sample_user.id}/send-tests",
        status=AccountStatus.ACTIVE,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return acct


@pytest.fixture
def wired_send(db, linked_account):
    secrets = InMemorySecretStore()
    secrets.write(
        linked_account.vault_ref,
        {"refresh_token": "rt_send_xyz", "scopes": linked_account.scopes},
    )
    gmail = _FakeGmailSend()
    svc = MailService(
        MailMessageRepository(db),
        accounts=LinkedAccountRepository(db),
        secrets=secrets,
        gmail=gmail,
    )
    return svc, gmail, linked_account


# ---------------------------------------------------------------------------
# Service tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_message_happy_path(wired_send):
    svc, gmail, acct = wired_send
    result = await svc.send_message(
        acct.id,
        to=["dean@takshashilauniv.ac.in"],
        subject="Meeting tomorrow",
        body_text="Shall we meet at 10?",
    )
    assert result.message_id.startswith("sent_")
    assert gmail.sent[0]["from"] == "vc@takshashilauniv.ac.in"
    assert gmail.sent[0]["to"] == ["dean@takshashilauniv.ac.in"]
    assert gmail.sent[0]["subject"] == "Meeting tomorrow"
    # Refresh token must come from the vault, never from the caller.
    assert gmail.sent[0]["refresh_token"] == "rt_send_xyz"


@pytest.mark.asyncio
async def test_send_threaded_reply_passes_headers(wired_send):
    svc, gmail, acct = wired_send
    await svc.send_message(
        acct.id,
        to=["secretary@ugc.gov.in"],
        subject="Re: AQAR Reminder",
        body_text="Acknowledged.",
        in_reply_to="<abc@mail.gmail.com>",
        references=["<abc@mail.gmail.com>"],
        thread_id="th_ugc_42",
    )
    sent = gmail.sent[0]
    assert sent["thread_id"] == "th_ugc_42"
    assert sent["in_reply_to"] == "<abc@mail.gmail.com>"
    assert "<abc@mail.gmail.com>" in sent["references"]


@pytest.mark.asyncio
async def test_send_requires_dependencies(db):
    """Service constructed without gmail/accounts/secrets must refuse."""
    bare = MailService(MailMessageRepository(db))
    with pytest.raises(IntegrationError) as ei:
        await bare.send_message(
            account_id=1, to=["x@example.com"], subject="hi", body_text=""
        )
    assert ei.value.code == "mail_send_not_wired"


@pytest.mark.asyncio
async def test_send_wraps_unexpected_errors_as_integration_error(wired_send):
    """A non-Integration exception from the adapter should become a 502."""
    svc, gmail, acct = wired_send

    def boom(*a, **kw):
        raise RuntimeError("connection reset by peer")

    gmail.send_message = boom  # type: ignore[assignment]
    with pytest.raises(IntegrationError) as ei:
        await svc.send_message(
            acct.id, to=["x@example.com"], subject="", body_text=""
        )
    assert ei.value.code == "gmail_send_failed"


# ---------------------------------------------------------------------------
# RFC 822 builder tests — pure function, no DB.
# ---------------------------------------------------------------------------


def _decode_raw(raw: str) -> str:
    """Reverse the base64url encoding the adapter applies before send()."""
    padded = raw + "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def test_rfc822_has_required_headers():
    raw = _build_rfc822(
        from_address="vc@tu.ac.in",
        to=["dean@tu.ac.in"],
        cc=["registrar@tu.ac.in"],
        bcc=[],
        subject="Test",
        body_text="Hello",
        body_html=None,
        in_reply_to=None,
        references=[],
    )
    mime = _decode_raw(raw)
    assert "From: vc@tu.ac.in" in mime
    assert "To: dean@tu.ac.in" in mime
    assert "Cc: registrar@tu.ac.in" in mime
    assert "Subject: Test" in mime
    assert "Message-ID:" in mime


def test_rfc822_multipart_alternative_when_html_provided():
    raw = _build_rfc822(
        from_address="a@tu.ac.in",
        to=["b@tu.ac.in"],
        cc=[],
        bcc=[],
        subject="H",
        body_text="plain",
        body_html="<p>fancy</p>",
        in_reply_to=None,
        references=[],
    )
    mime = _decode_raw(raw)
    assert "multipart/alternative" in mime
    assert "plain" in mime
    assert "<p>fancy</p>" in mime


def test_rfc822_threading_headers():
    raw = _build_rfc822(
        from_address="a@tu.ac.in",
        to=["b@tu.ac.in"],
        cc=[],
        bcc=[],
        subject="Re: x",
        body_text="ok",
        body_html=None,
        in_reply_to="<abc@mail.gmail.com>",
        references=["<first@mail.gmail.com>"],
    )
    mime = _decode_raw(raw)
    assert "In-Reply-To: <abc@mail.gmail.com>" in mime
    # References should include BOTH the prior chain AND the in-reply-to.
    assert "<first@mail.gmail.com>" in mime
    assert "<abc@mail.gmail.com>" in mime.split("References:")[1].splitlines()[0]


# ---------------------------------------------------------------------------
# Schema validation — empty ``to`` is rejected at the edge.
# ---------------------------------------------------------------------------


def test_mail_send_request_rejects_empty_to():
    from pydantic import ValidationError

    from app.domain.schemas.mail import MailSendRequest

    with pytest.raises(ValidationError):
        MailSendRequest(to=[], subject="x", body_text="y")
