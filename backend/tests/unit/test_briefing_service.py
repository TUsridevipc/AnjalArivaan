"""Briefing service tests — wire contract + aggregation logic.

These tests pin the DTO shape the frontend depends on: a flat ``items``
list tagged by ``kind``, plus a ``greeting`` lead-in. If you're tempted
to reintroduce a nested ``sections`` dict, update frontend/src/app/
briefing/page.tsx first.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.domain.models.meeting import Meeting
from app.domain.models.task import Task, TaskState
from app.domain.models.travel import TravelPlan, TravelStatus
from app.domain.models.user import LinkedAccount, AccountStatus
from app.domain.schemas.mail import MailIngestPayload
from app.integrations.llm.base import LLMMessage, LLMResponse
from app.integrations.llm.stub import StubLLMClient
from app.repositories.mail import MailMessageRepository
from app.repositories.meeting import MeetingRepository
from app.repositories.task import TaskRepository
from app.repositories.travel import TravelPlanRepository
from app.repositories.user import AppUserRepository
from app.services.briefing_service import (
    BriefingService,
    _display_name,
    _fallback_greeting,
    _part_of_day,
)
from app.services.mail_service import MailService


# ----------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------
@pytest.fixture
def linked_account(db, sample_user) -> LinkedAccount:
    """Sample_user needs a linked account for mail/meeting ownership."""
    acct = LinkedAccount(
        app_user_id=sample_user.id,
        google_email="vc@takshashilauniv.ac.in",
        workspace_domain="takshashilauniv.ac.in",
        scopes=["gmail.modify", "calendar.events"],
        vault_ref=f"secret/oauth/{sample_user.id}",
        status=AccountStatus.ACTIVE,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return acct


@pytest.fixture
def briefing_svc(db) -> BriefingService:
    return BriefingService(
        llm=StubLLMClient(),
        mail_repo=MailMessageRepository(db),
        meetings=MeetingRepository(db),
        tasks=TaskRepository(db),
        travel=TravelPlanRepository(db),
        users=AppUserRepository(db),
    )


# ----------------------------------------------------------------------
# Contract shape — the regression test for the UI crash.
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_briefing_shape_matches_frontend_contract(
    briefing_svc, sample_user, linked_account
):
    """Response MUST expose greeting + items (flat) — what briefing/page.tsx reads."""
    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id
    )
    # These attributes are the exact names the frontend accesses.
    assert isinstance(resp.greeting, str) and resp.greeting
    assert isinstance(resp.items, list)
    # generated_at is a datetime (Pydantic will serialise to ISO string).
    assert isinstance(resp.generated_at, datetime)
    # Legacy attributes removed.
    assert not hasattr(resp, "sections")
    assert not hasattr(resp, "summary")


@pytest.mark.asyncio
async def test_empty_state_yields_calm_greeting(
    briefing_svc, sample_user, linked_account
):
    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id
    )
    assert resp.items == []
    # Stub LLM will prepend "[STUB:..." — so either the LLM text came
    # through (non-empty) or fallback did; both are acceptable.
    assert resp.greeting


# ----------------------------------------------------------------------
# Aggregation pipeline — one test per kind.
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_urgent_mail_becomes_urgent_mail_item(
    db, briefing_svc, sample_user, linked_account
):
    now = datetime.now(timezone.utc)
    mail_svc = MailService(MailMessageRepository(db))
    mail = await mail_svc.ingest(
        account_id=linked_account.id,
        payload=MailIngestPayload(
            gmail_msg_id="urgent-1",
            thread_id="t-urgent",
            from_address="ugc@gov.in",
            to_addresses=[sample_user.email],
            subject="UGC compliance notice",
            body_text="Immediate action required.",
            received_at=now - timedelta(hours=2),
        ),
    )
    # The urgency-rule engine may or may not fire in tests; flip by hand
    # so this test doesn't depend on that pipeline.
    mail.is_urgent = True
    db.commit()

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id, as_of=now
    )
    urgent_items = [i for i in resp.items if i.kind == "URGENT_MAIL"]
    assert len(urgent_items) == 1
    item = urgent_items[0]
    assert item.title == "UGC compliance notice"
    assert "ugc@gov.in" in item.summary
    assert item.when is not None
    assert item.ref_id == mail.id


@pytest.mark.asyncio
async def test_stale_urgent_mail_is_dropped(
    db, briefing_svc, sample_user, linked_account
):
    """Overnight window is 16h — older urgent mail shouldn't crowd today's briefing."""
    now = datetime.now(timezone.utc)
    mail_svc = MailService(MailMessageRepository(db))
    mail = await mail_svc.ingest(
        account_id=linked_account.id,
        payload=MailIngestPayload(
            gmail_msg_id="urgent-old",
            thread_id="t-old",
            from_address="ugc@gov.in",
            to_addresses=[sample_user.email],
            subject="Last week's circular",
            body_text="...",
            received_at=now - timedelta(hours=48),
        ),
    )
    mail.is_urgent = True
    db.commit()

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id, as_of=now
    )
    assert not [i for i in resp.items if i.kind == "URGENT_MAIL"]


@pytest.mark.asyncio
async def test_today_meeting_becomes_meeting_item(
    db, briefing_svc, sample_user, linked_account
):
    now = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0)
    meeting = Meeting(
        owner_account_id=linked_account.id,
        organizer_user_id=sample_user.id,
        title="Academic Council",
        attendees=["dean@takshashilauniv.ac.in", "registrar@takshashilauniv.ac.in"],
        agenda="Review Q4 grade moderation.",
        start_at=now + timedelta(hours=2),
        end_at=now + timedelta(hours=3),
    )
    db.add(meeting)
    db.commit()
    db.refresh(meeting)

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id, as_of=now
    )
    meetings = [i for i in resp.items if i.kind == "MEETING"]
    assert len(meetings) == 1
    assert meetings[0].title == "Academic Council"
    assert meetings[0].when == meeting.start_at
    assert "2 attendees" in meetings[0].summary
    assert meetings[0].ref_id == meeting.id


@pytest.mark.asyncio
async def test_pending_task_becomes_task_item(
    db, briefing_svc, sample_user, linked_account
):
    from app.domain.models.user import AppUser
    from app.core.security import hash_password
    assigner = AppUser(
        email="registrar@takshashilauniv.ac.in",
        password_hash=hash_password("x"),
        full_name="Registrar",
    )
    db.add(assigner)
    db.commit()
    db.refresh(assigner)

    due = datetime.now(timezone.utc) + timedelta(days=2)
    task = Task(
        assigner_user_id=assigner.id,
        assignee_user_id=sample_user.id,
        subject="Sign AQAR cover letter",
        description="Sign the cover letter attached",
        state=TaskState.ASSIGNED,
        due_at=due,
        reply_token="tok-aqar-1",
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id
    )
    tasks = [i for i in resp.items if i.kind == "TASK"]
    assert len(tasks) == 1
    assert tasks[0].title == "Sign AQAR cover letter"
    assert tasks[0].when == due
    assert tasks[0].ref_id == task.id


@pytest.mark.asyncio
async def test_done_tasks_are_filtered(
    db, briefing_svc, sample_user, linked_account
):
    from app.domain.models.user import AppUser
    from app.core.security import hash_password
    assigner = AppUser(
        email="done@takshashilauniv.ac.in",
        password_hash=hash_password("x"),
        full_name="X",
    )
    db.add(assigner)
    db.commit()
    db.refresh(assigner)

    for state, token in [(TaskState.DONE, "d1"), (TaskState.CANCELLED, "d2")]:
        db.add(
            Task(
                assigner_user_id=assigner.id,
                assignee_user_id=sample_user.id,
                subject=f"Closed task {state.value}",
                state=state,
                reply_token=token,
            )
        )
    db.commit()

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id
    )
    assert not [i for i in resp.items if i.kind == "TASK"]


@pytest.mark.asyncio
async def test_upcoming_travel_becomes_travel_item(
    db, briefing_svc, sample_user, linked_account
):
    now = datetime.now(timezone.utc)
    plan = TravelPlan(
        traveller_user_id=sample_user.id,
        purpose="NAAC peer-team visit",
        destination="Bengaluru",
        start_date=now + timedelta(days=3),
        end_date=now + timedelta(days=4),
        status=TravelStatus.APPROVED,
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id, as_of=now
    )
    travel = [i for i in resp.items if i.kind == "TRAVEL"]
    assert len(travel) == 1
    assert "Bengaluru" in travel[0].title
    assert travel[0].summary == "NAAC peer-team visit"
    assert travel[0].when == plan.start_date
    assert travel[0].ref_id == plan.id


@pytest.mark.asyncio
async def test_far_future_travel_is_dropped(
    db, briefing_svc, sample_user, linked_account
):
    now = datetime.now(timezone.utc)
    db.add(
        TravelPlan(
            traveller_user_id=sample_user.id,
            purpose="Future conf",
            destination="Delhi",
            start_date=now + timedelta(days=30),
            end_date=now + timedelta(days=32),
            status=TravelStatus.DRAFT,
        )
    )
    db.commit()

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id, as_of=now
    )
    assert not [i for i in resp.items if i.kind == "TRAVEL"]


@pytest.mark.asyncio
async def test_items_are_ordered_by_kind_priority(
    db, briefing_svc, sample_user, linked_account
):
    """URGENT_MAIL → MEETING → TASK → TRAVEL."""
    now = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0)
    # Urgent mail
    mail_svc = MailService(MailMessageRepository(db))
    mail = await mail_svc.ingest(
        account_id=linked_account.id,
        payload=MailIngestPayload(
            gmail_msg_id="m1",
            thread_id="t1",
            from_address="ugc@gov.in",
            to_addresses=[sample_user.email],
            subject="Compliance",
            body_text="...",
            received_at=now - timedelta(minutes=30),
        ),
    )
    mail.is_urgent = True
    db.commit()
    # Meeting
    db.add(
        Meeting(
            owner_account_id=linked_account.id,
            organizer_user_id=sample_user.id,
            title="Standup",
            attendees=[],
            agenda="",
            start_at=now + timedelta(hours=1),
            end_at=now + timedelta(hours=2),
        )
    )
    # Travel
    db.add(
        TravelPlan(
            traveller_user_id=sample_user.id,
            purpose="Visit",
            destination="Chennai",
            start_date=now + timedelta(days=2),
            end_date=now + timedelta(days=3),
            status=TravelStatus.APPROVED,
        )
    )
    db.commit()

    resp = await briefing_svc.generate(
        user_id=sample_user.id, account_id=linked_account.id, as_of=now
    )
    kinds = [i.kind for i in resp.items]
    # Any URGENT_MAIL comes before any MEETING, etc.
    assert kinds.index("URGENT_MAIL") < kinds.index("MEETING") < kinds.index("TRAVEL")


# ----------------------------------------------------------------------
# Greeting fallback — no DB required.
# ----------------------------------------------------------------------
class _ExplodingLLM:
    """LLM stub that raises, to exercise the fallback path."""

    async def complete(self, *_args, **_kwargs) -> LLMResponse:  # noqa: D401
        raise RuntimeError("model unavailable")


@pytest.mark.asyncio
async def test_greeting_falls_back_when_llm_raises(
    db, sample_user, linked_account
):
    svc = BriefingService(
        llm=_ExplodingLLM(),  # type: ignore[arg-type]
        mail_repo=MailMessageRepository(db),
        meetings=MeetingRepository(db),
        tasks=TaskRepository(db),
        travel=TravelPlanRepository(db),
        users=AppUserRepository(db),
    )
    resp = await svc.generate(
        user_id=sample_user.id, account_id=linked_account.id
    )
    # Deterministic fallback includes the user's first name.
    assert "Dr." in resp.greeting or "V." in resp.greeting or "there" in resp.greeting
    assert resp.items == []  # empty state


def test_display_name_prefers_first_name():
    class U:
        full_name = "  Dr. V. C. Rao  "
        email = "vc@x.com"
    assert _display_name(U()) == "Dr."


def test_display_name_falls_back_to_email_local():
    class U:
        full_name = ""
        email = "vc@x.com"
    assert _display_name(U()) == "vc"


def test_display_name_final_fallback():
    class U:
        full_name = None
        email = ""
    assert _display_name(U()) == "there"


def test_part_of_day_boundaries():
    morning = datetime(2026, 4, 19, 8, 0, tzinfo=timezone.utc)
    afternoon = datetime(2026, 4, 19, 13, 0, tzinfo=timezone.utc)
    evening = datetime(2026, 4, 19, 20, 0, tzinfo=timezone.utc)
    assert _part_of_day(morning) == "morning"
    assert _part_of_day(afternoon) == "afternoon"
    assert _part_of_day(evening) == "evening"


def test_fallback_greeting_empty_items():
    from app.domain.schemas.ai import BriefingItem  # noqa: F401
    now = datetime(2026, 4, 19, 8, 0, tzinfo=timezone.utc)
    g = _fallback_greeting(display_name="Rao", items=[], now=now)
    assert g.startswith("Good morning, Rao")
    assert "Nothing urgent" in g


def test_fallback_greeting_summarises_counts():
    from app.domain.schemas.ai import BriefingItem
    now = datetime(2026, 4, 19, 8, 0, tzinfo=timezone.utc)
    items = [
        BriefingItem(kind="URGENT_MAIL", title="A", summary=""),
        BriefingItem(kind="MEETING", title="B", summary=""),
        BriefingItem(kind="MEETING", title="C", summary=""),
        BriefingItem(kind="TASK", title="D", summary=""),
    ]
    g = _fallback_greeting(display_name="Rao", items=items, now=now)
    assert "1 urgent mail" in g
    assert "2 meetings" in g
    assert "1 pending task" in g


# ----------------------------------------------------------------------
# Schema-level safety net — BriefingItem is a Literal; bad kinds blow up early.
# ----------------------------------------------------------------------
def test_briefing_item_rejects_unknown_kind():
    from app.domain.schemas.ai import BriefingItem
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        BriefingItem(kind="SOMETHING_ELSE", title="x", summary="")  # type: ignore[arg-type]
