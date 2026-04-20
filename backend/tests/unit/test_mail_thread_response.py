"""Unit tests for the thread-response envelope builder.

Guards against the regression where ``GET /mail/threads/{id}`` returned a
bare list (``list[MailMessageOut]``) while the frontend expected an object
with ``.messages`` — causing ``TypeError: undefined is not an object
(evaluating 'data.messages.map')`` in the UI.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

from app.api.v1.mail import _build_thread_response
from app.domain.schemas.mail import MailThreadOut


def _msg(
    *,
    gmail_msg_id: str,
    thread_id: str = "t1",
    subject: str = "Hello",
    from_address: str = "a@example.com",
    to_addresses: list[str] | None = None,
    cc_addresses: list[str] | None = None,
    received_at: datetime | None = None,
):
    """Build a duck-typed stand-in for the ORM MailMessage.

    We use ``SimpleNamespace`` (not the ORM class) because Pydantic's
    ``model_validate`` with ``from_attributes=True`` happily accepts any
    attribute-bearing object, and we want the unit test to stay decoupled
    from SQLAlchemy / the DB fixture.
    """
    return SimpleNamespace(
        id=hash(gmail_msg_id) & 0xFFFF,
        owner_account_id=1,
        gmail_msg_id=gmail_msg_id,
        thread_id=thread_id,
        from_address=from_address,
        to_addresses=to_addresses or ["b@example.com"],
        cc_addresses=cc_addresses or [],
        subject=subject,
        snippet="preview text",
        received_at=received_at or datetime.now(timezone.utc),
        labels=[],
        has_attachment=False,
        is_urgent=False,
        urgency_score=0.0,
    )


def test_envelope_has_messages_array():
    """Primary regression guard: ``.messages`` must be a list."""
    out = _build_thread_response("t1", [_msg(gmail_msg_id="g1")])
    assert isinstance(out, MailThreadOut)
    assert isinstance(out.messages, list)
    assert len(out.messages) == 1


def test_message_count_matches_messages_length():
    msgs = [_msg(gmail_msg_id=f"g{i}") for i in range(3)]
    out = _build_thread_response("t1", msgs)
    assert out.message_count == 3


def test_participants_dedup_and_preserve_order():
    """Participants = union of from/to/cc across messages, insertion-ordered."""
    msgs = [
        _msg(
            gmail_msg_id="g1",
            from_address="alice@example.com",
            to_addresses=["bob@example.com"],
            cc_addresses=["carol@example.com"],
        ),
        _msg(
            gmail_msg_id="g2",
            from_address="bob@example.com",  # reply — should not duplicate
            to_addresses=["alice@example.com"],
            cc_addresses=["dan@example.com"],
        ),
    ]
    out = _build_thread_response("t1", msgs)
    assert out.participants == [
        "alice@example.com",
        "bob@example.com",
        "carol@example.com",
        "dan@example.com",
    ]


def test_subject_picks_first_non_empty():
    msgs = [
        _msg(gmail_msg_id="g1", subject=""),
        _msg(gmail_msg_id="g2", subject="Real Subject"),
    ]
    out = _build_thread_response("t1", msgs)
    assert out.subject == "Real Subject"


def test_last_activity_is_max_received_at():
    t1 = datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    msgs = [
        _msg(gmail_msg_id="g1", received_at=t1),
        _msg(gmail_msg_id="g2", received_at=t2),
    ]
    out = _build_thread_response("t1", msgs)
    assert out.last_activity == t2


def test_serializes_to_dict_with_messages_key():
    """Belt-and-suspenders: verify the JSON shape the frontend consumes."""
    out = _build_thread_response("t1", [_msg(gmail_msg_id="g1")])
    payload = out.model_dump(by_alias=True)
    assert "messages" in payload
    assert isinstance(payload["messages"], list)
    assert payload["message_count"] == 1
