"""AI DTOs."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class SummarizeThreadRequest(BaseModel):
    thread_id: str


class DraftReplyRequest(BaseModel):
    mail_id: int
    tone: str = "formal"


class ExtractTaskRequest(BaseModel):
    """Payload for ``POST /ai/extract_task`` — the UI asks the LLM to
    read a single email and suggest an actionable task."""

    mail_id: int


class ExtractedTaskOut(BaseModel):
    """LLM-suggested task draft shown in the UI for user review.

    Kept deliberately narrow: the frontend edits these fields in a modal
    then creates the task via the existing ``POST /tasks`` endpoint, so
    this DTO never persists anything directly. ``suggested_assignee_user_id``
    is populated server-side when the extracted email matches a known
    ``AppUser``; otherwise the UI prompts for manual pick.
    """

    title: str
    description: str = ""
    suggested_assignee_email: str | None = None
    suggested_assignee_user_id: int | None = None
    due_at: datetime | None = None
    confidence: float = 0.0
    source_mail_id: int
    model_id: str
    trace_id: str


class AIResponse(BaseModel):
    text: str
    citations: list[dict]
    model_id: str
    template_id: str
    latency_ms: int
    trace_id: str


class BriefingRequest(BaseModel):
    cadence_hour_ist: int = 6


# Narrow, UI-friendly enum. The frontend's KIND_LABEL map expects exactly
# these values; keep them in sync with frontend/src/app/briefing/page.tsx
# and frontend/src/types/api.ts::BriefingItem.
BriefingKind = Literal["URGENT_MAIL", "MEETING", "TASK", "TRAVEL", "REMINDER"]


class BriefingItem(BaseModel):
    """A single actionable row in the morning briefing.

    The list is flat (not grouped by section) because the UI renders a single
    ordered timeline — priority first, section second. ``kind`` drives the
    badge + label; ``when`` is optional because reminders / mail don't have a
    canonical timestamp to show.
    """

    kind: BriefingKind
    title: str
    summary: str = ""
    when: datetime | None = None
    link: str | None = None
    # Internal cross-reference — handy for "mark done" / "open" actions the
    # frontend wires up later. Serialised but optional.
    ref_id: int | None = None


class BriefingResponse(BaseModel):
    generated_at: datetime
    user_id: int
    account_id: int | None
    greeting: str
    items: list[BriefingItem]
