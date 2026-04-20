"""Mail DTOs."""
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.domain.schemas.common import ORMModel


class MailMessageOut(ORMModel):
    """Wire contract for mail list/detail responses.

    Two fields use serialization aliases so the JSON matches what the
    frontend expects (``preview``, ``has_attachments``) without renaming
    the underlying ORM attributes (``snippet``, ``has_attachment``). We
    rely on FastAPI emitting ``by_alias=True`` (which it does for
    ``response_model``) — the serialization alias wins, the field name
    still maps to the ORM attribute via ``from_attributes=True``.
    """

    id: int
    owner_account_id: int
    gmail_msg_id: str
    thread_id: str
    from_address: str
    to_addresses: list[str]
    subject: str
    snippet: str = Field(serialization_alias="preview")
    # ``body_text`` / ``body_html`` are heavy fields we ship over the wire
    # so the right-hand thread pane can render the real email content.
    # We keep ``snippet`` for the list view to keep that response small.
    body_text: str = ""
    body_html: str = ""
    received_at: datetime
    labels: list[str]
    has_attachment: bool = Field(serialization_alias="has_attachments")
    is_urgent: bool
    urgency_score: float


class MailThreadOut(BaseModel):
    """Envelope for ``GET /mail/threads/{id}``.

    The frontend expects an object (not a bare list) so it can render a
    thread header (subject / participants / message count) in addition to
    the message stream. Shape mirrors ``MailThreadOut`` in
    ``frontend/src/types/api.ts``.
    """

    thread_id: str
    subject: str
    participants: list[str]
    message_count: int
    last_activity: datetime
    messages: list[MailMessageOut]


class MailSendRequest(BaseModel):
    """Payload for ``POST /mail/send``.

    ``thread_id`` + ``in_reply_to`` together give Gmail enough context to
    attach the new message to the original thread — we always pass both
    when replying so mail clients outside Gmail also thread correctly.
    ``body_html`` is optional: if omitted, the message goes out as
    ``text/plain`` only.
    """

    to: list[EmailStr]
    cc: list[EmailStr] = []
    bcc: list[EmailStr] = []
    subject: str = Field(default="", max_length=998)
    body_text: str = ""
    body_html: str | None = None
    # Optional threading metadata (set for Reply / Reply All / Forward).
    thread_id: str | None = None
    in_reply_to: str | None = Field(
        default=None,
        description="RFC 822 Message-Id of the message being replied to (incl. angle brackets).",
    )
    references: list[str] = []

    @field_validator("to")
    @classmethod
    def _non_empty_to(cls, v: list[EmailStr]) -> list[EmailStr]:
        # Gmail will 400 on missing recipient anyway — surface a cleaner
        # 422 at the edge so the UI can show a friendly "pick a recipient".
        if not v:
            raise ValueError("at least one recipient is required")
        return v


class MailSendResponse(BaseModel):
    """Response for ``POST /mail/send`` — the IDs Gmail assigned."""

    message_id: str
    thread_id: str


class SyncResultOut(BaseModel):
    """Response envelope for POST /mail/sync — mirrors :class:`MailService.SyncResult`."""

    fetched: int
    ingested: int
    skipped: int
    errors: int


class MailIngestPayload(BaseModel):
    """Gmail push-notification payload (translated to this shape by mail_service)."""

    gmail_msg_id: str
    thread_id: str
    from_address: str
    to_addresses: list[str]
    cc_addresses: list[str] = []
    subject: str = ""
    snippet: str = ""
    body_text: str = ""
    body_html: str = ""
    received_at: datetime
    labels: list[str] = []
    has_attachment: bool = False


class UrgencyRuleCreate(BaseModel):
    role_designation: str
    name: str
    sender_patterns: list[str] = []
    keyword_patterns: list[str] = []
    deadline_regex: str | None = None
    action_template: str = "urgent_gov_whatsapp_v1"
    priority: int = 100


class UrgencyRuleOut(ORMModel):
    id: int
    role_designation: str
    name: str
    sender_patterns: list[str]
    keyword_patterns: list[str]
    deadline_regex: str | None
    action_template: str
    priority: int
    enabled: bool
