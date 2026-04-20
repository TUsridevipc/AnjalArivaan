"""Tests for AIService.extract_task.

The stub LLM only echoes, so we inject a purpose-built fake LLM that
returns a canned JSON payload. This lets us assert on the end-to-end
parsing + user-resolution + fallback logic without reaching out to a
real model.
"""
from __future__ import annotations

import time
from collections.abc import AsyncIterator
from datetime import datetime, timezone

import pytest

from app.domain.schemas.mail import MailIngestPayload
from app.integrations.llm.base import LLMClient, LLMMessage, LLMResponse
from app.integrations.vector import InMemoryVectorStore
from app.repositories.mail import MailMessageRepository
from app.repositories.user import AppUserRepository, RoleTemplateRepository
from app.services.ai_service import AIService, _parse_task_json
from app.services.mail_service import MailService


class _ScriptedLLM(LLMClient):
    """Returns the exact text it was constructed with — lets each test
    drive the extraction path (happy JSON, malformed, fenced, empty)."""

    def __init__(self, text: str) -> None:
        self._text = text

    async def complete(self, messages, *, temperature=0.2, max_tokens=1024):
        return LLMResponse(
            text=self._text,
            model_id="scripted-llm-1",
            latency_ms=1,
        )

    async def stream(self, messages, *, temperature=0.2, max_tokens=1024) -> AsyncIterator[str]:
        yield self._text


@pytest.fixture
def mail_repo(db):
    return MailMessageRepository(db)


@pytest.fixture
def users(db):
    return AppUserRepository(db)


@pytest.fixture
def roles(db):
    return RoleTemplateRepository(db)


async def _seed_mail(mail_repo, *, to="dean@takshashilauniv.ac.in"):
    svc = MailService(mail_repo)
    return await svc.ingest(
        account_id=1,
        payload=MailIngestPayload(
            gmail_msg_id="gm_extract_1",
            thread_id="th_extract",
            from_address="secretary@ugc.gov.in",
            to_addresses=[to],
            subject="AQAR submission reminder",
            body_text=(
                "Dear Dean, kindly submit the Annual Quality Assurance "
                "Report for 2025-26 by 30 April 2026."
            ),
            received_at=datetime.now(timezone.utc),
        ),
    )


# ---------------------------------------------------------------------------
# JSON parser — pure function.
# ---------------------------------------------------------------------------


def test_parse_task_json_plain():
    out = _parse_task_json('{"title": "Submit AQAR", "confidence": 0.8}')
    assert out["title"] == "Submit AQAR"


def test_parse_task_json_inside_fence():
    fenced = '```json\n{"title": "x", "confidence": 0.5}\n```'
    out = _parse_task_json(fenced)
    assert out["title"] == "x"


def test_parse_task_json_with_preamble():
    text = 'Sure, here is the JSON:\n{"title": "y", "confidence": 0.9}\nLet me know!'
    out = _parse_task_json(text)
    assert out["title"] == "y"


def test_parse_task_json_malformed_returns_empty():
    assert _parse_task_json("this is not json at all") == {}


# ---------------------------------------------------------------------------
# Service — happy path.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_extract_task_parses_valid_json(mail_repo, users, roles, sample_user):
    mail = await _seed_mail(mail_repo)
    llm = _ScriptedLLM(
        '{"title": "Submit AQAR for 2025-26", '
        '"description": "UGC secretary is following up.", '
        '"assignee_email": "vc@takshashilauniv.ac.in", '
        '"due_at": "2026-04-30T23:59:00+00:00", '
        '"confidence": 0.92}'
    )
    svc = AIService(
        llm=llm, mail_repo=mail_repo, users=users, roles=roles,
        vector=InMemoryVectorStore(),
    )
    out = await svc.extract_task(
        account_id=1, mail_id=mail.id, user_id=sample_user.id
    )
    assert out.title == "Submit AQAR for 2025-26"
    assert out.confidence == pytest.approx(0.92)
    assert out.due_at == datetime(2026, 4, 30, 23, 59, tzinfo=timezone.utc)
    # sample_user.email matches the suggested assignee → resolved to user_id
    assert out.suggested_assignee_email == "vc@takshashilauniv.ac.in"
    assert out.suggested_assignee_user_id == sample_user.id
    assert out.source_mail_id == mail.id
    assert out.model_id == "scripted-llm-1"


@pytest.mark.asyncio
async def test_extract_task_unresolved_email(mail_repo, users, roles, sample_user):
    """If the suggested assignee isn't a known AppUser, we still return
    the email as a hint but leave ``suggested_assignee_user_id`` None."""
    mail = await _seed_mail(mail_repo)
    llm = _ScriptedLLM(
        '{"title": "Reply to UGC", "assignee_email": "nobody@example.com", '
        '"confidence": 0.5}'
    )
    svc = AIService(
        llm=llm, mail_repo=mail_repo, users=users, roles=roles,
        vector=InMemoryVectorStore(),
    )
    out = await svc.extract_task(
        account_id=1, mail_id=mail.id, user_id=sample_user.id
    )
    assert out.suggested_assignee_email == "nobody@example.com"
    assert out.suggested_assignee_user_id is None


@pytest.mark.asyncio
async def test_extract_task_falls_back_when_llm_malformed(
    mail_repo, users, roles, sample_user
):
    """Malformed LLM output must not crash — we fall back to the email
    subject as the title and set a low confidence."""
    mail = await _seed_mail(mail_repo)
    llm = _ScriptedLLM("¯\\_(ツ)_/¯ not JSON")
    svc = AIService(
        llm=llm, mail_repo=mail_repo, users=users, roles=roles,
        vector=InMemoryVectorStore(),
    )
    out = await svc.extract_task(
        account_id=1, mail_id=mail.id, user_id=sample_user.id
    )
    assert out.title  # never empty
    assert "AQAR" in out.title  # subject fallback
    assert 0.0 <= out.confidence <= 0.3


@pytest.mark.asyncio
async def test_extract_task_rejects_cross_account_mail(
    mail_repo, users, roles, sample_user
):
    from app.core.exceptions import NotFoundError

    mail = await _seed_mail(mail_repo)  # account_id=1
    llm = _ScriptedLLM('{"title": "x"}')
    svc = AIService(
        llm=llm, mail_repo=mail_repo, users=users, roles=roles,
        vector=InMemoryVectorStore(),
    )
    with pytest.raises(NotFoundError):
        await svc.extract_task(
            account_id=999, mail_id=mail.id, user_id=sample_user.id
        )


@pytest.mark.asyncio
async def test_extract_task_clamps_confidence_to_unit_interval(
    mail_repo, users, roles, sample_user
):
    """Some models return confidence > 1; we must clamp to [0, 1]."""
    mail = await _seed_mail(mail_repo)
    llm = _ScriptedLLM('{"title": "t", "confidence": 5}')
    svc = AIService(
        llm=llm, mail_repo=mail_repo, users=users, roles=roles,
        vector=InMemoryVectorStore(),
    )
    out = await svc.extract_task(
        account_id=1, mail_id=mail.id, user_id=sample_user.id
    )
    assert out.confidence == 1.0
