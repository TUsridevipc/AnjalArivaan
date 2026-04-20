"""Mail sync and ingestion (PRD §3.2, §4.1)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.exc import SQLAlchemyError

from app.core.events import DomainEvent, Events, bus
from app.core.exceptions import IntegrationError, NotFoundError
from app.domain.models.mail import MailMessage
from app.domain.models.user import AccountStatus, LinkedAccount
from app.domain.schemas.mail import MailIngestPayload
from app.integrations.google.base import GmailMessage
from app.integrations.google.gmail_sync import GmailSyncPort
from app.integrations.vault.base import SecretStore
from app.repositories.mail import MailMessageRepository
from app.repositories.user import LinkedAccountRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncResult:
    """Per-account summary of a :meth:`MailService.sync_inbox` run."""

    fetched: int      # how many message ids Gmail returned
    ingested: int     # how many were new (not already in DB)
    skipped: int      # how many were already present (idempotent dedupe)
    errors: int       # per-message fetch/ingest failures — do not abort the whole run


class MailService:
    """Ingests Gmail push notifications and writes normalized records.

    The three secondary dependencies (``accounts``, ``secrets``, ``gmail``)
    are only needed by :meth:`sync_inbox`; they default to ``None`` so
    existing callers (webhook endpoint, tests) that only use :meth:`ingest`
    / :meth:`list_inbox` don't have to thread them through. Tests for the
    sync path wire all four.
    """

    def __init__(
        self,
        mail_repo: MailMessageRepository,
        *,
        accounts: LinkedAccountRepository | None = None,
        secrets: SecretStore | None = None,
        gmail: GmailSyncPort | None = None,
    ) -> None:
        self.mail_repo = mail_repo
        self.accounts = accounts
        self.secrets = secrets
        self.gmail = gmail

    # ---- Ingest -----------------------------------------------------------

    async def ingest(self, account_id: int, payload: MailIngestPayload) -> MailMessage:
        existing = self.mail_repo.get_by_gmail_id(payload.gmail_msg_id)
        if existing:
            return existing  # idempotent (PRD §10.3)
        mail = MailMessage(
            owner_account_id=account_id,
            gmail_msg_id=payload.gmail_msg_id,
            thread_id=payload.thread_id,
            from_address=payload.from_address.lower(),
            to_addresses=[a.lower() for a in payload.to_addresses],
            cc_addresses=[a.lower() for a in payload.cc_addresses],
            subject=payload.subject,
            snippet=payload.snippet,
            body_text=payload.body_text,
            body_html=payload.body_html,
            received_at=payload.received_at,
            labels=payload.labels,
            has_attachment=payload.has_attachment,
        )
        self.mail_repo.add(mail)
        self.mail_repo.commit()
        await bus.publish(
            DomainEvent(
                name=Events.MAIL_RECEIVED,
                payload={"mail_id": mail.id, "from": mail.from_address, "subject": mail.subject},
                account_id=account_id,
            )
        )
        return mail

    def get_thread(self, account_id: int, thread_id: str) -> list[MailMessage]:
        return self.mail_repo.list_thread(account_id, thread_id)

    def list_inbox(
        self, account_id: int, limit: int = 50, offset: int = 0
    ) -> list[MailMessage]:
        return list(self.mail_repo.list_for_account(account_id, limit=limit, offset=offset))

    # ---- Send -------------------------------------------------------------

    @dataclass(frozen=True)
    class SentMessage:
        """Summary returned from :meth:`MailService.send_message`.

        Kept as a nested dataclass so the service's public surface stays
        framework-agnostic (no Pydantic leakage into domain code).
        """

        message_id: str
        thread_id: str

    async def send_message(
        self,
        account_id: int,
        *,
        to: list[str],
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        subject: str,
        body_text: str = "",
        body_html: str | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
        thread_id: str | None = None,
    ) -> "MailService.SentMessage":
        """Send a message via the linked account's Gmail mailbox.

        The ``from_address`` is always the ``google_email`` of the
        LinkedAccount — Gmail's API enforces this anyway (you can't send
        as an arbitrary From without ``gmail.settings.basic`` +
        ``sendAs`` config). We look up the account, resolve the refresh
        token, and delegate to the Gmail adapter.

        Not recorded locally as a ``MailMessage`` — the next sync pass
        will pick up the sent message from Gmail and ingest it
        idempotently via the existing path. Keeping a single source of
        truth avoids double-display in the UI.
        """
        if not (self.accounts and self.secrets and self.gmail):
            raise IntegrationError(
                "MailService was constructed without send dependencies. "
                "Wire accounts / secrets / gmail via dependency injection.",
                code="mail_send_not_wired",
            )
        acct = self._load_active_account(account_id)
        refresh_token = self._load_refresh_token(acct)
        try:
            result = self.gmail.send_message(
                refresh_token,
                from_address=acct.google_email,
                to=to,
                cc=cc or [],
                bcc=bcc or [],
                subject=subject,
                body_text=body_text,
                body_html=body_html,
                in_reply_to=in_reply_to,
                references=references or [],
                thread_id=thread_id,
            )
        except IntegrationError:
            raise
        except Exception as e:  # noqa: BLE001 — surface as 502, not 500
            logger.exception("gmail_send_failed", extra={"account_id": account_id})
            raise IntegrationError(
                f"Gmail send failed: {e}", code="gmail_send_failed"
            ) from e
        logger.info(
            "mail_sent",
            extra={
                "account_id": account_id,
                "to_count": len(to),
                "has_html": bool(body_html),
                "threaded": bool(thread_id),
            },
        )
        return MailService.SentMessage(
            message_id=result.message_id, thread_id=result.thread_id
        )

    # ---- Sync -------------------------------------------------------------

    async def sync_inbox(self, account_id: int, *, max_results: int = 25) -> SyncResult:
        """Pull the latest ``max_results`` Gmail INBOX messages for an account.

        Flow:

        1. Load the linked account + its refresh_token from the secret store.
        2. Ask the Gmail adapter for recent message IDs.
        3. For each ID: fetch the full payload, convert to ``MailIngestPayload``,
           and call :meth:`ingest` (idempotent on ``gmail_msg_id``).
        4. Stamp ``last_sync_at`` and commit.

        Per-message failures are captured in ``SyncResult.errors`` so a
        single bad message doesn't abort the whole run — the user would
        rather see 24 of 25 messages than zero.

        Error discipline
        ----------------
        Any unexpected failure (ImportError from google-api-python-client,
        Pydantic ``ValidationError`` on malformed Gmail payloads, stray
        ``AttributeError``s, DB connectivity blips, etc.) is wrapped into
        :class:`IntegrationError` so the HTTP layer renders a structured
        502 with a short ``code``, never a bare 500 "Internal Server
        Error". The original exception is chained via ``from`` so the
        stack trace still lands in the server log.
        """
        logger.info(
            "sync_inbox_start",
            extra={"account_id": account_id, "max_results": max_results},
        )
        if not (self.accounts and self.secrets and self.gmail):
            raise IntegrationError(
                "MailService was constructed without sync dependencies. "
                "Wire accounts / secrets / gmail via dependency injection.",
                code="mail_sync_not_wired",
            )

        acct = self._load_active_account(account_id)
        refresh_token = self._load_refresh_token(acct)

        try:
            msg_ids = self.gmail.list_inbox_ids(refresh_token, max_results=max_results)
        except IntegrationError:
            raise
        except Exception as e:  # noqa: BLE001 — surface as 502, not 500
            logger.exception("gmail_list_failed", extra={"account_id": account_id})
            raise IntegrationError(
                f"Gmail list_inbox_ids failed: {e}", code="gmail_list_failed"
            ) from e

        ingested = skipped = errors = 0
        for msg_id in msg_ids:
            outcome = await self._process_one_message(
                account_id=account_id, msg_id=msg_id, refresh_token=refresh_token
            )
            if outcome == "ingested":
                ingested += 1
            elif outcome == "skipped":
                skipped += 1
            else:
                errors += 1

        # Stamp last_sync_at even on partial failures — the attempt happened.
        # Wrap in its own try so a late-stage commit error doesn't mask the
        # aggregate counts the UI is about to show.
        try:
            acct.last_sync_at = datetime.now(timezone.utc)
            self.accounts.commit()
        except Exception as e:  # noqa: BLE001
            logger.exception(
                "last_sync_at_commit_failed", extra={"account_id": account_id}
            )
            raise IntegrationError(
                f"Could not persist last_sync_at: {e}",
                code="sync_commit_failed",
            ) from e

        logger.info(
            "sync_inbox_done",
            extra={
                "account_id": account_id,
                "fetched": len(msg_ids),
                "ingested": ingested,
                "skipped": skipped,
                "errors": errors,
            },
        )
        return SyncResult(
            fetched=len(msg_ids), ingested=ingested, skipped=skipped, errors=errors
        )

    async def _process_one_message(
        self, *, account_id: int, msg_id: str, refresh_token: str
    ) -> str:
        """Fetch + ingest one message. Returns ``"ingested"`` / ``"skipped"`` /
        ``"error"``. Never raises — per-message failures are counted, not fatal.
        """
        try:
            gmsg = self.gmail.fetch_message(refresh_token, msg_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "gmail_fetch_failed",
                extra={"account_id": account_id, "msg_id": msg_id, "err": str(e)},
            )
            return "error"

        try:
            payload = _gmail_message_to_payload(gmsg)
        except Exception as e:  # noqa: BLE001 — Pydantic ValidationError, AttributeError
            logger.warning(
                "gmail_payload_invalid",
                extra={"account_id": account_id, "msg_id": msg_id, "err": str(e)},
            )
            return "error"

        try:
            before = self.mail_repo.get_by_gmail_id(payload.gmail_msg_id) is not None
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "mail_lookup_failed",
                extra={"account_id": account_id, "msg_id": msg_id, "err": str(e)},
            )
            return "error"

        try:
            await self.ingest(account_id, payload)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "mail_ingest_failed",
                extra={"account_id": account_id, "msg_id": msg_id, "err": str(e)},
            )
            return "error"

        return "skipped" if before else "ingested"

    # ---- private helpers --------------------------------------------------

    def _load_active_account(self, account_id: int) -> LinkedAccount:
        assert self.accounts is not None  # sync dependencies checked by caller
        # Wrap the ORM load: schema drift (a model column missing from the
        # live DB after a skipped migration) surfaces here as a
        # ``sqlalchemy.exc.ProgrammingError``. Without this wrap it escapes
        # as a bare 500 with a raw stack trace — the route layer has no
        # handler for ``SQLAlchemyError``. Convert to a structured 502 so
        # the UI error boundary can render it and ops can alert on the code.
        try:
            acct = self.accounts.get(account_id)
        except SQLAlchemyError as e:
            logger.exception(
                "account_load_failed", extra={"account_id": account_id}
            )
            raise IntegrationError(
                f"Could not load LinkedAccount {account_id} from the database. "
                "This usually means a pending migration hasn't been applied — "
                "run `alembic upgrade head`.",
                code="account_load_failed",
            ) from e
        if not acct:
            raise NotFoundError(f"LinkedAccount {account_id} not found")
        if acct.status != AccountStatus.ACTIVE:
            raise IntegrationError(
                f"Account {acct.google_email} is {acct.status.value}; relink it to sync.",
                code="account_not_active",
            )
        return acct

    def _load_refresh_token(self, acct: LinkedAccount) -> str:
        assert self.secrets is not None
        data = self.secrets.read(acct.vault_ref)
        token = (data or {}).get("refresh_token") if data else None
        if not token:
            raise IntegrationError(
                f"No refresh token on file for {acct.google_email}; relink the account.",
                code="missing_refresh_token",
            )
        return token


# ---------------------------------------------------------------------------
# Module helpers
# ---------------------------------------------------------------------------


def _gmail_message_to_payload(m: GmailMessage) -> MailIngestPayload:
    """Adapt the integration DTO to the domain ingest DTO."""
    return MailIngestPayload(
        gmail_msg_id=m.id,
        thread_id=m.thread_id,
        from_address=m.from_address,
        to_addresses=m.to_addresses,
        cc_addresses=m.cc_addresses,
        subject=m.subject,
        snippet=m.snippet,
        body_text=m.body_text,
        body_html=m.body_html,
        received_at=m.received_at,
        labels=m.labels,
        has_attachment=m.has_attachment,
    )
