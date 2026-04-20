"""Mail endpoints.

Routes deliberately match the frontend's expected URLs in
``frontend/src/lib/endpoints.ts`` (``mailApi``):

- ``GET  /mail``              — list recent messages (filter: ``is_urgent``, ``size``)
- ``GET  /mail/threads/{id}`` — fetch all messages in a thread
- ``POST /mail/sync``         — pull the latest N messages from Gmail (on demand)
- ``POST /mail/ingest``       — called by the Gmail push webhook / sync worker
- ``GET  /mail/inbox``        — legacy alias for ``GET /mail`` (kept for scripts)
- ``GET  /mail/thread/{id}``  — legacy alias for ``GET /mail/threads/{id}``
"""
from fastapi import APIRouter, Depends, Query

from app.api.deps import CurrentUser, get_account_service, get_mail_service
from app.domain.schemas.mail import (
    MailIngestPayload,
    MailMessageOut,
    MailSendRequest,
    MailSendResponse,
    MailThreadOut,
    SyncResultOut,
)
from app.services.account_service import AccountService
from app.services.mail_service import MailService

router = APIRouter()


def _list(
    account_id: int,
    is_urgent: bool | None,
    size: int,
    offset: int,
    user,
    acct_svc: AccountService,
    svc: MailService,
) -> list[MailMessageOut]:
    acct_svc.ensure_ownership(user.id, account_id)
    items = svc.list_inbox(account_id, limit=size, offset=offset)
    if is_urgent is not None:
        items = [m for m in items if m.is_urgent == is_urgent]
    return [MailMessageOut.model_validate(m) for m in items]


# Body fields are deliberately excluded from list responses — they can run
# to hundreds of KB per message (HTML emails with inline base64 images), and
# the list view only renders the snippet/preview anyway. The thread endpoint
# below ships the full body since that's what the right-pane reader needs.
_LIST_EXCLUDE = {"body_text", "body_html"}


@router.get("", response_model=list[MailMessageOut], response_model_exclude=_LIST_EXCLUDE)
def list_mail(
    account_id: int = Query(...),
    is_urgent: bool | None = Query(default=None),
    size: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: MailService = Depends(get_mail_service),
):
    """Frontend-facing list endpoint (``GET /api/v1/mail?account_id=...``)."""
    return _list(account_id, is_urgent, size, offset, user, acct_svc, svc)


@router.get(
    "/inbox",
    response_model=list[MailMessageOut],
    response_model_exclude=_LIST_EXCLUDE,
    include_in_schema=False,
)
def inbox(
    account_id: int = Query(...),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: MailService = Depends(get_mail_service),
):
    """Legacy alias — same semantics as ``GET /mail``."""
    return _list(account_id, None, limit, offset, user, acct_svc, svc)


def _build_thread_response(
    thread_id: str, messages: list
) -> MailThreadOut:
    """Assemble the thread envelope from the raw message list.

    We keep this as a free function so both the canonical and legacy
    routes reuse identical serialization logic (and so the logic is
    trivially unit-testable).
    """
    msg_outs = [MailMessageOut.model_validate(m) for m in messages]
    # Participants = union of from + to + cc across all messages, order-preserving.
    seen: dict[str, None] = {}
    for m in messages:
        if m.from_address:
            seen.setdefault(m.from_address, None)
        for addr in (m.to_addresses or []):
            seen.setdefault(addr, None)
        for addr in (getattr(m, "cc_addresses", []) or []):
            seen.setdefault(addr, None)
    last = max((m.received_at for m in messages), default=None)
    # Subject: first non-empty subject (threads typically share a subject,
    # but some Gmail threads have an empty subject on the first message).
    subject = next((m.subject for m in messages if m.subject), "")
    return MailThreadOut(
        thread_id=thread_id,
        subject=subject,
        participants=list(seen.keys()),
        message_count=len(messages),
        last_activity=last,  # type: ignore[arg-type]  # empty threads 404'd below
        messages=msg_outs,
    )


@router.get("/threads/{thread_id}", response_model=MailThreadOut)
def thread(
    thread_id: str,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: MailService = Depends(get_mail_service),
):
    acct_svc.ensure_ownership(user.id, account_id)
    messages = svc.get_thread(account_id, thread_id)
    if not messages:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="thread_not_found")
    return _build_thread_response(thread_id, messages)


@router.get("/thread/{thread_id}", response_model=MailThreadOut, include_in_schema=False)
def thread_legacy(
    thread_id: str,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: MailService = Depends(get_mail_service),
):
    """Legacy alias — use ``/threads/{id}``."""
    return thread(thread_id, account_id, user, acct_svc, svc)


@router.post("/send", response_model=MailSendResponse)
async def send_mail(
    payload: MailSendRequest,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: MailService = Depends(get_mail_service),
):
    """Send an email via the linked account's Gmail mailbox.

    Surfaces the composer's Reply / Reply All / Forward actions. We pass
    ``thread_id`` + ``in_reply_to`` straight through so Gmail threads the
    new message with the original conversation.
    """
    acct_svc.ensure_ownership(user.id, account_id)
    result = await svc.send_message(
        account_id,
        to=[str(addr) for addr in payload.to],
        cc=[str(addr) for addr in payload.cc],
        bcc=[str(addr) for addr in payload.bcc],
        subject=payload.subject,
        body_text=payload.body_text,
        body_html=payload.body_html,
        in_reply_to=payload.in_reply_to,
        references=payload.references,
        thread_id=payload.thread_id,
    )
    return MailSendResponse(message_id=result.message_id, thread_id=result.thread_id)


@router.post("/sync", response_model=SyncResultOut)
async def sync_mail(
    account_id: int = Query(...),
    max_results: int = Query(default=25, ge=1, le=100),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: MailService = Depends(get_mail_service),
):
    """Pull the latest messages from Gmail for a linked account.

    Surface for the "Sync now" button in the UI. Ownership-checked so a user
    can only sync their own linked accounts.
    """
    acct_svc.ensure_ownership(user.id, account_id)
    result = await svc.sync_inbox(account_id, max_results=max_results)
    return SyncResultOut(
        fetched=result.fetched,
        ingested=result.ingested,
        skipped=result.skipped,
        errors=result.errors,
    )


@router.post("/ingest", response_model=MailMessageOut)
async def ingest(
    payload: MailIngestPayload,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: MailService = Depends(get_mail_service),
):
    """Internal — called by the Gmail push webhook / sync worker."""
    acct_svc.ensure_ownership(user.id, account_id)
    mail = await svc.ingest(account_id, payload)
    return MailMessageOut.model_validate(mail)
