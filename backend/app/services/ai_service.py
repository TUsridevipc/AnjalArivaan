"""AI orchestration: thread summarization, draft replies, briefing synthesis (PRD §3.4, §6)."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from jinja2 import Template

from app.core.exceptions import NotFoundError
from app.domain.models.mail import MailMessage
from app.domain.schemas.ai import AIResponse, ExtractedTaskOut
from app.integrations.llm.base import LLMClient, LLMMessage
from app.integrations.vector import VectorStore
from app.repositories.mail import MailMessageRepository
from app.repositories.user import AppUserRepository, RoleTemplateRepository

logger = logging.getLogger(__name__)

# ---- Jinja prompt templates (versioned) ------------------------------------
# In prod these live on disk at `prompts/` and are pinned per template_id.

SUMMARIZE_TEMPLATE = Template(
    """You are AnjalArivaan, the Smart Personal Assistant for {{ university }}.
Your user is {{ user.full_name or user.email }} ({{ user.designation }}).

Summarise the following email thread in **English** with clear prioritisation
(decisions needed, deadlines, responsible parties). Use inline citations like
[msg:<id>] pointing to the source message.

---
{% for m in thread %}
[msg:{{ m.id }}] {{ m.received_at.isoformat() }} — from {{ m.from_address }}
Subject: {{ m.subject }}
{{ m.body_text[:1200] }}
---
{% endfor %}
"""
)

EXTRACT_TASK_TEMPLATE = Template(
    """You are {{ user.full_name or user.email }} ({{ user.designation }}) at {{ university }}.

Read the email below and extract ONE clear, actionable task. Return **only**
a JSON object (no commentary, no markdown fences) matching this schema:

  {
    "title": "<short imperative, max 120 chars>",
    "description": "<1-3 sentences describing what needs to be done and why>",
    "assignee_email": "<email of the person best placed to do this, or null>",
    "due_at": "<ISO-8601 datetime, or null>",
    "confidence": <float 0.0-1.0>
  }

Rules:
- If the email is informational with no clear action, return confidence ≤ 0.3.
- Prefer the sender as the assignee only when they are asking the user to do something.
  Otherwise the user ({{ user.email }}) themselves is usually the assignee.
- If a deadline is mentioned in the body (e.g. "by 30/04/2026", "before end of week"),
  resolve it to an ISO-8601 datetime in UTC.

---
From: {{ mail.from_address }}
To: {{ mail.to_addresses | join(", ") }}
Subject: {{ mail.subject }}
Received: {{ mail.received_at.isoformat() }}
Body:
{{ mail.body_text[:3000] }}
---
"""
)

DRAFT_REPLY_TEMPLATE = Template(
    """You are {{ user.full_name or user.email }} ({{ user.designation }}) at {{ university }}.
Role context: {{ role.persona_prompt if role else "Respond professionally." }}

Draft a reply to the email below. Tone: {{ tone }}. Keep it concise and actionable.
If a decision is requested, state the decision in the first paragraph.

---
From: {{ mail.from_address }}
Subject: {{ mail.subject }}
Body:
{{ mail.body_text[:2000] }}
---

Retrieved context (cite with [ctx:<id>] if used):
{% for hit in retrieved %}
  [ctx:{{ hit.id }}] {{ hit.payload.get('preview', '') }}
{% endfor %}

Signature:
{{ signature or "Regards," }}
"""
)


_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def _parse_task_json(text: str) -> dict:
    """Best-effort JSON extraction from an LLM response.

    Small/open-weight models sometimes wrap JSON in markdown fences or
    prepend a "Sure, here's the JSON:" preamble. We try increasingly
    permissive strategies:

    1. ``json.loads`` on the raw text,
    2. Strip ```` ```json / ``` ```` fences and retry,
    3. Regex-grab the first balanced-looking ``{ ... }`` block.

    Returns ``{}`` if all strategies fail — callers treat an empty dict
    as "LLM declined / malformed" and apply the heuristic fallback.
    """
    if not text:
        return {}
    candidates: list[str] = [text.strip()]
    # Strip common markdown fences.
    stripped = text.strip()
    if stripped.startswith("```"):
        inner = stripped.strip("`")
        # Remove optional language tag (e.g. ```json\n...)
        if "\n" in inner:
            _, _, rest = inner.partition("\n")
            candidates.append(rest.strip())
    # First regex-matched object in the body.
    m = _JSON_OBJECT_RE.search(text)
    if m:
        candidates.append(m.group(0))
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return {}


@dataclass
class RetrievedChunk:
    id: str
    score: float
    payload: dict


class AIService:
    """Stateless orchestrator: assembles structured prompts and calls the LLM."""

    UNIVERSITY = "Takshashila University, Tamil Nadu"

    def __init__(
        self,
        *,
        llm: LLMClient,
        mail_repo: MailMessageRepository,
        users: AppUserRepository,
        roles: RoleTemplateRepository,
        vector: VectorStore | None = None,
    ) -> None:
        self.llm = llm
        self.mail_repo = mail_repo
        self.users = users
        self.roles = roles
        self.vector = vector

    async def summarize_thread(
        self, *, account_id: int, thread_id: str, user_id: int
    ) -> AIResponse:
        thread = self.mail_repo.list_thread(account_id, thread_id)
        if not thread:
            raise NotFoundError(f"thread {thread_id} not found in account {account_id}")
        user = self.users.get_or_404(user_id)
        prompt = SUMMARIZE_TEMPLATE.render(
            university=self.UNIVERSITY, user=user, thread=thread
        )
        resp = await self.llm.complete(
            [
                LLMMessage(role="system", content="You are a careful assistant. Cite sources."),
                LLMMessage(role="user", content=prompt),
            ],
            temperature=0.2,
        )
        return AIResponse(
            text=resp.text,
            citations=[{"type": "mail", "id": m.id} for m in thread],
            model_id=resp.model_id,
            template_id="summarize_v1",
            latency_ms=resp.latency_ms,
            trace_id=str(uuid4()),
        )

    async def extract_task(
        self, *, account_id: int, mail_id: int, user_id: int
    ) -> ExtractedTaskOut:
        """Ask the LLM to extract an actionable task from a single email.

        We prompt for strict JSON output, then try to parse it. If the
        LLM returns malformed output (common with smaller models) we
        fall back to a minimal heuristic extraction using the email's
        subject as the title — the UI's confidence badge signals this.

        When the suggested ``assignee_email`` matches a known AppUser,
        we resolve it to a ``user_id`` so the create-task call (which
        requires ``assignee_user_id``) needs no second lookup round-trip.
        """
        mail = self.mail_repo.get_or_404(mail_id)
        if mail.owner_account_id != account_id:
            raise NotFoundError(f"mail {mail_id} not in account {account_id}")
        user = self.users.get_or_404(user_id)

        prompt = EXTRACT_TASK_TEMPLATE.render(
            university=self.UNIVERSITY, user=user, mail=mail
        )
        resp = await self.llm.complete(
            [
                LLMMessage(
                    role="system",
                    content=(
                        "You extract actionable tasks from emails. "
                        "Reply with valid JSON only — no prose, no code fences."
                    ),
                ),
                LLMMessage(role="user", content=prompt),
            ],
            temperature=0.1,
        )
        parsed = _parse_task_json(resp.text)

        # Heuristic fallback — if the LLM returned nothing usable, seed
        # the modal with the email's subject so the user has something
        # to edit rather than a blank form.
        title = (parsed.get("title") or mail.subject or "Follow up").strip()[:120]
        description = (parsed.get("description") or mail.snippet or "").strip()
        confidence = float(parsed.get("confidence", 0.0) or 0.0)
        confidence = max(0.0, min(1.0, confidence))

        assignee_email = parsed.get("assignee_email")
        if isinstance(assignee_email, str):
            assignee_email = assignee_email.strip().lower() or None
        else:
            assignee_email = None

        assignee_user_id: int | None = None
        if assignee_email:
            matched = self.users.get_by_email(assignee_email)
            if matched:
                assignee_user_id = matched.id

        due_at: datetime | None = None
        raw_due = parsed.get("due_at")
        if isinstance(raw_due, str) and raw_due:
            try:
                due_at = datetime.fromisoformat(raw_due.replace("Z", "+00:00"))
            except ValueError:
                logger.info(
                    "extract_task_bad_due_at",
                    extra={"mail_id": mail_id, "raw": raw_due},
                )

        return ExtractedTaskOut(
            title=title,
            description=description,
            suggested_assignee_email=assignee_email,
            suggested_assignee_user_id=assignee_user_id,
            due_at=due_at,
            confidence=confidence if parsed else 0.2,
            source_mail_id=mail.id,
            model_id=resp.model_id,
            trace_id=str(uuid4()),
        )

    async def draft_reply(
        self,
        *,
        account_id: int,
        mail_id: int,
        user_id: int,
        tone: str = "formal",
        signature_html: str | None = None,
    ) -> AIResponse:
        mail = self.mail_repo.get_or_404(mail_id)
        if mail.owner_account_id != account_id:
            raise NotFoundError(f"mail {mail_id} not in account {account_id}")
        user = self.users.get_or_404(user_id)
        role = self.roles.get_by_designation(user.designation) if user.designation else None

        retrieved: list[RetrievedChunk] = []
        if self.vector:
            # embedding omitted here for brevity — in prod we'd embed mail.subject+body
            hits = await self.vector.query(
                namespace=f"acct:{account_id}",
                query=[0.0] * 1024,  # stand-in zero vector
                top_k=5,
            )
            retrieved = [RetrievedChunk(id=h.id, score=h.score, payload=h.payload) for h in hits]

        prompt = DRAFT_REPLY_TEMPLATE.render(
            university=self.UNIVERSITY,
            user=user,
            role=role,
            mail=mail,
            tone=tone,
            retrieved=retrieved,
            signature=signature_html,
        )
        resp = await self.llm.complete(
            [
                LLMMessage(role="system", content="Draft a reply. Output email body only."),
                LLMMessage(role="user", content=prompt),
            ],
            temperature=0.5,
        )
        citations = [{"type": "mail", "id": mail.id}] + [
            {"type": "ctx", "id": h.id, "score": h.score} for h in retrieved
        ]
        return AIResponse(
            text=resp.text,
            citations=citations,
            model_id=resp.model_id,
            template_id="draft_reply_v1",
            latency_ms=resp.latency_ms,
            trace_id=str(uuid4()),
        )
