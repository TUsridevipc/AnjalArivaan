"""Gmail sync port + adapters.

Why a second port (``GmailSyncPort``) alongside :class:`GoogleMailClient`?
------------------------------------------------------------------------
The existing ``GoogleMailClient`` protocol is stateful per account_id and is
oriented around push-webhook reconciliation (``history_list``) and outbound
ops (``forward``, ``update_signature``, ``set_vacation``). Initial inbox
sync is a different concern — pull N most-recent INBOX messages given an
OAuth refresh token. Folding it into ``GoogleMailClient`` forces every
existing stub and test to grow new methods; carving a tiny port keeps
interface segregation clean and lets us swap real/stub independently.

The real adapter uses ``google-api-python-client`` (already in
``requirements.txt``). Parsing of the Gmail payload is careful about:

- base64url bodies with missing padding (``+"="*(-len(data)%4)``),
- multipart messages: a depth-first walk picks the first ``text/plain`` and
  first ``text/html`` part encountered,
- quoted-printable vs 7bit: Gmail's API decodes these on the way out, so we
  only have to base64-decode the ``body.data`` field,
- ``internalDate`` (ms since epoch) for ``received_at`` — more reliable than
  the ``Date:`` header which is sender-controlled.

All network errors surface as :class:`IntegrationError` so the service layer
can present a coherent 502 to the UI without swallowing details in logs.

Sending
-------
:meth:`GmailSyncPort.send_message` builds an RFC 822 MIME payload (plain +
HTML alternative) and calls ``users.messages.send``. When ``in_reply_to``
is provided we set ``In-Reply-To`` and ``References`` headers so Gmail
threads the reply correctly; passing ``thread_id`` also attaches the sent
message to the existing thread server-side.
"""
from __future__ import annotations

import base64
import logging
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid
from typing import Any, Iterable, Protocol

from app.core.config import settings
from app.core.exceptions import IntegrationError
from app.integrations.google.base import GmailMessage

logger = logging.getLogger(__name__)

# Standard Gmail endpoint for refreshing access tokens via a refresh token.
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"

# Scopes embedded in the credentials we build. Must be a subset of the
# scopes the user consented to at link time; we request gmail.modify so the
# same credentials can later mark as read, apply labels, etc., and
# gmail.send so the composer can deliver replies/forwards.
_GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
)


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


class SendResult:
    """Return value of :meth:`GmailSyncPort.send_message`.

    Lightweight DTO so service-layer code doesn't import Gmail-specific
    dicts. ``message_id`` is Gmail's internal id (``Message.id``),
    ``thread_id`` is the canonical thread id the message landed in.
    """

    __slots__ = ("message_id", "thread_id")

    def __init__(self, message_id: str, thread_id: str) -> None:
        self.message_id = message_id
        self.thread_id = thread_id


class GmailSyncPort(Protocol):
    """Stateless Gmail reader — caller supplies the refresh token each call.

    Keeping the port stateless (vs. constructed-per-account) means a single
    process-wide adapter can serve every linked account, and tests can swap
    it with an in-memory fake without threading account IDs through mocks.
    """

    def list_inbox_ids(self, refresh_token: str, *, max_results: int = 25) -> list[str]: ...

    def fetch_message(self, refresh_token: str, msg_id: str) -> GmailMessage: ...

    def send_message(
        self,
        refresh_token: str,
        *,
        from_address: str,
        to: list[str],
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        subject: str,
        body_text: str,
        body_html: str | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        thread_id: str | None = None,
    ) -> SendResult: ...


# ---------------------------------------------------------------------------
# Stub — used in tests and when GOOGLE_CLIENT_ID is blank.
# ---------------------------------------------------------------------------


class StubGmailSync(GmailSyncPort):
    """Returns a small fixed inbox so the UI is not empty in dev/demo mode.

    The fixture intentionally reads like something the VC would receive from
    UGC/NAAC so screenshots of the app look realistic without a real link.
    """

    def __init__(self) -> None:
        self._fixtures: list[GmailMessage] = [
            GmailMessage(
                id="stub_msg_001",
                thread_id="stub_thr_001",
                from_address="secretary@ugc.gov.in",
                to_addresses=["vc@takshashilauniv.ac.in"],
                cc_addresses=[],
                subject="[UGC] Submit AQAR by 30/04/2026",
                snippet="Kindly submit Annual Quality Assurance Report by the stipulated deadline.",
                body_text="Dear Sir,\n\nKindly submit the AQAR by 30/04/2026.\n\nRegards,\nUGC",
                body_html="<p>Dear Sir, Kindly submit the AQAR by 30/04/2026.</p>",
                received_at=datetime.now(timezone.utc),
                labels=["INBOX", "IMPORTANT"],
            ),
            GmailMessage(
                id="stub_msg_002",
                thread_id="stub_thr_002",
                from_address="naac@naac.gov.in",
                to_addresses=["vc@takshashilauniv.ac.in"],
                cc_addresses=[],
                subject="NAAC peer-team visit — schedule confirmation",
                snippet="Please confirm the proposed visit window for the peer-team assessment.",
                body_text="Please confirm the peer-team visit window.",
                body_html="<p>Please confirm the peer-team visit window.</p>",
                received_at=datetime.now(timezone.utc),
                labels=["INBOX"],
            ),
        ]

    def list_inbox_ids(self, refresh_token: str, *, max_results: int = 25) -> list[str]:
        return [m.id for m in self._fixtures[:max_results]]

    def fetch_message(self, refresh_token: str, msg_id: str) -> GmailMessage:
        for m in self._fixtures:
            if m.id == msg_id:
                return m
        raise IntegrationError(f"Stub has no message {msg_id!r}")

    # Captured outbox — tests assert on this to verify what would have been sent.
    sent: list[dict[str, Any]] = []

    def send_message(
        self,
        refresh_token: str,
        *,
        from_address: str,
        to: list[str],
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        subject: str,
        body_text: str,
        body_html: str | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        thread_id: str | None = None,
    ) -> SendResult:
        record = {
            "from": from_address,
            "to": list(to),
            "cc": list(cc or []),
            "bcc": list(bcc or []),
            "subject": subject,
            "body_text": body_text,
            "body_html": body_html,
            "in_reply_to": in_reply_to,
            "references": list(references or []),
            "thread_id": thread_id,
        }
        self.sent.append(record)
        fake_id = f"stub_sent_{len(self.sent):06d}"
        return SendResult(message_id=fake_id, thread_id=thread_id or fake_id)


# ---------------------------------------------------------------------------
# Real adapter
# ---------------------------------------------------------------------------


class RealGmailSync(GmailSyncPort):
    """Google-API-Python-Client adapter.

    Imports are done lazily inside methods so the module is importable in
    environments where ``google-api-python-client`` isn't installed (our
    unit tests use ``StubGmailSync`` exclusively).
    """

    def list_inbox_ids(self, refresh_token: str, *, max_results: int = 25) -> list[str]:
        service = self._build_service(refresh_token)
        try:
            res = (
                service.users()
                .messages()
                .list(userId="me", labelIds=["INBOX"], maxResults=max_results)
                .execute()
            )
        except Exception as e:  # googleapiclient.errors.HttpError et al.
            raise IntegrationError(f"Gmail list failed: {e}", code="gmail_list_failed") from e
        return [m["id"] for m in res.get("messages", [])]

    def fetch_message(self, refresh_token: str, msg_id: str) -> GmailMessage:
        service = self._build_service(refresh_token)
        try:
            msg = (
                service.users()
                .messages()
                .get(userId="me", id=msg_id, format="full")
                .execute()
            )
        except Exception as e:
            raise IntegrationError(f"Gmail get failed: {e}", code="gmail_get_failed") from e
        return _parse_gmail_message(msg)

    def send_message(
        self,
        refresh_token: str,
        *,
        from_address: str,
        to: list[str],
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        subject: str,
        body_text: str,
        body_html: str | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        thread_id: str | None = None,
    ) -> SendResult:
        service = self._build_service(refresh_token)
        raw = _build_rfc822(
            from_address=from_address,
            to=to,
            cc=cc or [],
            bcc=bcc or [],
            subject=subject,
            body_text=body_text,
            body_html=body_html,
            in_reply_to=in_reply_to,
            references=references or [],
        )
        body: dict[str, Any] = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        try:
            sent = (
                service.users().messages().send(userId="me", body=body).execute()
            )
        except Exception as e:
            raise IntegrationError(
                f"Gmail send failed: {e}", code="gmail_send_failed"
            ) from e
        return SendResult(
            message_id=sent.get("id", ""),
            thread_id=sent.get("threadId", thread_id or ""),
        )

    # ----- helpers --------------------------------------------------------

    @staticmethod
    def _build_service(refresh_token: str):
        """Construct a short-lived authenticated Gmail service.

        We build one per call rather than cache — the underlying HTTP client
        isn't thread-safe in all versions of google-api-python-client and
        the discovery document is cached by the library itself.
        """
        # Lazy imports: keeps tests fast and avoids forcing a google-auth
        # dependency on environments that only ever run the stub.
        from google.oauth2.credentials import Credentials  # type: ignore
        from googleapiclient.discovery import build  # type: ignore

        if not (settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET):
            raise IntegrationError(
                "Google OAuth client is not configured — cannot sync Gmail.",
                code="oauth_not_configured",
            )
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri=GOOGLE_TOKEN_URI,
            client_id=settings.GOOGLE_CLIENT_ID,
            client_secret=settings.GOOGLE_CLIENT_SECRET,
            scopes=list(_GMAIL_SCOPES),
        )
        return build("gmail", "v1", credentials=creds, cache_discovery=False)


# ---------------------------------------------------------------------------
# Gmail payload parsing helpers
# ---------------------------------------------------------------------------


def _parse_gmail_message(msg: dict[str, Any]) -> GmailMessage:
    """Translate a Gmail ``messages.get`` response into a :class:`GmailMessage`."""
    payload = msg.get("payload", {}) or {}
    headers = _headers_as_dict(payload.get("headers", []))

    from_addr = _first_email(headers.get("from", ""))
    to_list = _emails(headers.get("to", ""))
    cc_list = _emails(headers.get("cc", ""))
    subject = headers.get("subject", "")

    # ``internalDate`` is the authoritative server-side receive time in ms.
    internal_date = msg.get("internalDate")
    if internal_date:
        received_at = datetime.fromtimestamp(int(internal_date) / 1000, tz=timezone.utc)
    else:
        received_at = datetime.now(timezone.utc)

    body_text, body_html = _extract_bodies(payload)
    has_attachment, attachments = _extract_attachments(payload)

    return GmailMessage(
        id=msg.get("id", ""),
        thread_id=msg.get("threadId", ""),
        from_address=from_addr,
        to_addresses=to_list,
        cc_addresses=cc_list,
        subject=subject,
        snippet=msg.get("snippet", ""),
        body_text=body_text,
        body_html=body_html,
        received_at=received_at,
        labels=list(msg.get("labelIds", [])),
        has_attachment=has_attachment,
        attachments=attachments,
    )


def _headers_as_dict(headers: Iterable[dict[str, str]]) -> dict[str, str]:
    """Case-insensitive flatten of Gmail header list. Duplicates: last wins."""
    out: dict[str, str] = {}
    for h in headers:
        name = h.get("name", "").lower()
        if name:
            out[name] = h.get("value", "")
    return out


def _emails(header_value: str) -> list[str]:
    """Parse an RFC-5322 address-list header into bare lowercased emails."""
    if not header_value:
        return []
    # ``getaddresses`` cleanly handles "Full Name <addr@host>, other@host".
    pairs = getaddresses([header_value])
    return [addr.lower() for _, addr in pairs if addr]


def _first_email(header_value: str) -> str:
    emails = _emails(header_value)
    return emails[0] if emails else ""


def _extract_bodies(payload: dict[str, Any]) -> tuple[str, str]:
    """Return ``(text, html)`` — first of each found in a DFS over parts."""
    text_out = ""
    html_out = ""

    def walk(part: dict[str, Any]) -> None:
        nonlocal text_out, html_out
        mime = part.get("mimeType", "") or ""
        body = part.get("body", {}) or {}
        data = body.get("data")
        if mime == "text/plain" and data and not text_out:
            text_out = _decode_b64url(data)
        elif mime == "text/html" and data and not html_out:
            html_out = _decode_b64url(data)
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(payload)
    return text_out, html_out


def _extract_attachments(payload: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    """Detect attachments by walking parts and collecting ones with a filename."""
    out: list[dict[str, Any]] = []

    def walk(part: dict[str, Any]) -> None:
        filename = part.get("filename")
        body = part.get("body", {}) or {}
        if filename and body.get("attachmentId"):
            out.append(
                {
                    "filename": filename,
                    "mime_type": part.get("mimeType", "application/octet-stream"),
                    "size": body.get("size", 0),
                    "attachment_id": body["attachmentId"],
                }
            )
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(payload)
    return (len(out) > 0), out


def _decode_b64url(data: str) -> str:
    """Decode Gmail's base64url-encoded body payload, tolerating missing padding."""
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001 — malformed body shouldn't crash sync
        logger.warning("gmail_body_decode_failed", extra={"err": str(e)})
        return ""


def _build_rfc822(
    *,
    from_address: str,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    body_text: str,
    body_html: str | None,
    in_reply_to: str | None,
    references: list[str],
) -> str:
    """Build an RFC 822 MIME message and return it base64url-encoded.

    Gmail's ``users.messages.send`` takes the full MIME payload in the
    ``raw`` field, base64url-encoded. ``EmailMessage`` gives us correct
    header folding / quoted-printable encoding for free. When both text
    and HTML bodies are provided we use ``add_alternative`` which emits a
    proper ``multipart/alternative``.

    Threading
    ---------
    ``In-Reply-To`` is the RFC 2822 Message-Id of the message being
    replied to, in angle brackets. ``References`` is the full chain;
    callers typically pass the previous ``References`` + the new
    ``In-Reply-To``. We pass both even if the caller only sets
    ``in_reply_to`` so Gmail threads the reply correctly in mail clients
    that don't use Gmail's ``threadId``.
    """
    msg = EmailMessage()
    msg["From"] = from_address
    if to:
        msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="takshashilauniv.ac.in")
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    # References always includes in_reply_to at the tail (RFC 5322 §3.6.4).
    ref_chain = list(references)
    if in_reply_to and in_reply_to not in ref_chain:
        ref_chain.append(in_reply_to)
    if ref_chain:
        msg["References"] = " ".join(ref_chain)
    # Plain text is always the base alternative; HTML is layered on top.
    msg.set_content(body_text or "")
    if body_html:
        msg.add_alternative(body_html, subtype="html")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
