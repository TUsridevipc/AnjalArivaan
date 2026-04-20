"""Daily briefing generation (PRD §3.11, §4.5).

Aggregates: overnight urgent mail, today's meetings, pending tasks, and
approaching travel. Emits a flat list of ``BriefingItem`` rows tagged by
``kind`` so the UI can render a single prioritised timeline. A short
LLM-synthesised ``greeting`` leads the card; a deterministic fallback
kicks in if the model call fails.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.core.events import DomainEvent, Events, bus
from app.domain.models.task import TaskState
from app.domain.schemas.ai import BriefingItem, BriefingResponse
from app.integrations.llm.base import LLMClient, LLMMessage
from app.repositories.mail import MailMessageRepository
from app.repositories.meeting import MeetingRepository
from app.repositories.task import TaskRepository
from app.repositories.travel import TravelPlanRepository
from app.repositories.user import AppUserRepository

logger = logging.getLogger(__name__)

# How far back to look for "overnight" urgent mail in hours.
_OVERNIGHT_WINDOW_HOURS = 16
# How far forward to look for "upcoming" travel in days.
_UPCOMING_TRAVEL_DAYS = 7
# Cap pending-task rows so the briefing stays scannable.
_PENDING_TASK_CAP = 20


class BriefingService:
    def __init__(
        self,
        *,
        llm: LLMClient,
        mail_repo: MailMessageRepository,
        meetings: MeetingRepository,
        tasks: TaskRepository,
        travel: TravelPlanRepository,
        users: AppUserRepository,
    ) -> None:
        self.llm = llm
        self.mail_repo = mail_repo
        self.meetings = meetings
        self.tasks = tasks
        self.travel = travel
        self.users = users

    async def generate(
        self,
        *,
        user_id: int,
        account_id: int,
        as_of: datetime | None = None,
    ) -> BriefingResponse:
        now = as_of or datetime.now(timezone.utc)
        user = self.users.get_or_404(user_id)

        items = self._collect_items(user_id=user_id, account_id=account_id, now=now)
        greeting = await self._build_greeting(user=user, items=items, now=now)

        await bus.publish(
            DomainEvent(
                name=Events.BRIEFING_GENERATED,
                payload={"user_id": user_id, "account_id": account_id},
                account_id=account_id,
            )
        )
        return BriefingResponse(
            generated_at=now,
            user_id=user_id,
            account_id=account_id,
            greeting=greeting,
            items=items,
        )

    # ------------------------------------------------------------------
    # Collection pipeline — one private helper per "kind" keeps the
    # ordering explicit: URGENT_MAIL → MEETING → TASK → TRAVEL. Extend
    # by adding another helper + append.
    # ------------------------------------------------------------------
    def _collect_items(
        self, *, user_id: int, account_id: int, now: datetime
    ) -> list[BriefingItem]:
        items: list[BriefingItem] = []
        items.extend(self._urgent_mail_items(account_id=account_id, now=now))
        items.extend(self._meeting_items(account_id=account_id, now=now))
        items.extend(self._task_items(user_id=user_id))
        items.extend(self._travel_items(user_id=user_id, now=now))
        return items

    def _urgent_mail_items(self, *, account_id: int, now: datetime) -> list[BriefingItem]:
        window_start = now - timedelta(hours=_OVERNIGHT_WINDOW_HOURS)
        urgent = [
            m
            for m in self.mail_repo.list_for_account(account_id, limit=100)
            if m.is_urgent and m.received_at >= window_start
        ]
        return [
            BriefingItem(
                kind="URGENT_MAIL",
                title=m.subject or "(no subject)",
                summary=f"From {m.from_address}",
                when=m.received_at,
                ref_id=m.id,
            )
            for m in urgent
        ]

    def _meeting_items(self, *, account_id: int, now: datetime) -> list[BriefingItem]:
        today_end = now.replace(hour=23, minute=59, second=59, microsecond=0)
        todays = [
            m
            for m in self.meetings.list_for_account(account_id, limit=200)
            if now <= m.start_at <= today_end
        ]
        return [
            BriefingItem(
                kind="MEETING",
                title=m.title,
                summary=_meeting_summary(m),
                when=m.start_at,
                ref_id=m.id,
            )
            for m in todays
        ]

    def _task_items(self, *, user_id: int) -> list[BriefingItem]:
        pending = [
            t
            for t in self.tasks.list_for_assignee(user_id)
            if t.state not in (TaskState.DONE, TaskState.CANCELLED)
        ][:_PENDING_TASK_CAP]
        return [
            BriefingItem(
                kind="TASK",
                title=t.subject,
                summary=f"State: {t.state.value}",
                when=t.due_at,
                ref_id=t.id,
            )
            for t in pending
        ]

    def _travel_items(self, *, user_id: int, now: datetime) -> list[BriefingItem]:
        horizon = now + timedelta(days=_UPCOMING_TRAVEL_DAYS)
        upcoming = [
            p
            for p in self.travel.list_for_user(user_id)
            if now <= p.start_date <= horizon
        ]
        return [
            BriefingItem(
                kind="TRAVEL",
                title=f"Trip to {p.destination}",
                summary=p.purpose or "",
                when=p.start_date,
                ref_id=p.id,
            )
            for p in upcoming
        ]

    # ------------------------------------------------------------------
    # Greeting — LLM lead-in with a deterministic fallback.
    # ------------------------------------------------------------------
    async def _build_greeting(
        self, *, user, items: list[BriefingItem], now: datetime
    ) -> str:
        display_name = _display_name(user)
        fallback = _fallback_greeting(display_name=display_name, items=items, now=now)

        try:
            prompt = (
                f"You are writing the opening sentence of a morning briefing "
                f"for {display_name}"
                f"{f' ({user.designation})' if getattr(user, 'designation', None) else ''}. "
                "Write one friendly, concise sentence (max 25 words) that "
                "greets them and names the single most pressing item. Do "
                "not list everything. Do not use markdown.\n\n"
                f"Items ({len(items)} total):\n"
                + "\n".join(
                    f"- {it.kind}: {it.title}" for it in items[:10]
                )
            )
            resp = await self.llm.complete(
                [
                    LLMMessage(
                        role="system",
                        content="You write warm, concise one-line greetings.",
                    ),
                    LLMMessage(role="user", content=prompt),
                ],
                temperature=0.2,
            )
            text = (resp.text or "").strip()
            return text or fallback
        except Exception:  # pragma: no cover — defensive
            logger.exception("briefing greeting LLM call failed; using fallback")
            return fallback


# ----------------------------------------------------------------------
# Pure helpers — unit-testable without DB or LLM.
# ----------------------------------------------------------------------
def _meeting_summary(m) -> str:
    """Short preview string for a meeting row."""
    bits: list[str] = []
    if getattr(m, "attendees", None):
        bits.append(f"{len(m.attendees)} attendee{'s' if len(m.attendees) != 1 else ''}")
    if getattr(m, "agenda", ""):
        bits.append(m.agenda[:80])
    return " · ".join(bits)


def _display_name(user) -> str:
    """Pick the best short name for a greeting."""
    name = (getattr(user, "full_name", None) or "").strip()
    if name:
        return name.split()[0]  # first name for warmth
    email = getattr(user, "email", "") or ""
    return email.split("@", 1)[0] or "there"


def _fallback_greeting(
    *, display_name: str, items: list[BriefingItem], now: datetime
) -> str:
    """Deterministic greeting used when the LLM is unavailable or silent."""
    part_of_day = _part_of_day(now)
    if not items:
        return (
            f"Good {part_of_day}, {display_name}. "
            "Nothing urgent on the plate — a good time to get ahead."
        )
    urgent = sum(1 for it in items if it.kind == "URGENT_MAIL")
    meetings = sum(1 for it in items if it.kind == "MEETING")
    tasks = sum(1 for it in items if it.kind == "TASK")
    parts: list[str] = []
    if urgent:
        parts.append(f"{urgent} urgent mail")
    if meetings:
        parts.append(f"{meetings} meeting{'s' if meetings != 1 else ''}")
    if tasks:
        parts.append(f"{tasks} pending task{'s' if tasks != 1 else ''}")
    lead = ", ".join(parts) if parts else f"{len(items)} items"
    return f"Good {part_of_day}, {display_name}. You have {lead} today."


def _part_of_day(now: datetime) -> str:
    hour = now.hour
    if hour < 12:
        return "morning"
    if hour < 17:
        return "afternoon"
    return "evening"
