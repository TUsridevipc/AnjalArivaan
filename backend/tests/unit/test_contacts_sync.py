"""Two-way Google People API sync tests for :class:`ContactsService`.

Mirrors :mod:`tests.unit.test_mail_sync` so the two integrations stay
consistent in their DI shape, error surface, and contract guarantees.

We use a hand-rolled :class:`_FakeGoogleContacts` instead of swapping in
the real :class:`StubGoogleContacts` for most service tests — the fake
records ``tokens_seen`` so we can assert the refresh_token is pulled from
the secret store and threaded through the port without leaking the
``vault_ref``. The stub itself is exercised in its own section.
"""
from __future__ import annotations

import pytest

from app.core.exceptions import IntegrationError, NotFoundError
from app.domain.models.user import AccountStatus, LinkedAccount
from app.domain.schemas.contact import (
    ContactCreate,
    ContactOut,
    ContactUpdate,
)
from app.integrations.google.contacts_sync import (
    GoogleContact,
    GoogleContactsPort,
    StubGoogleContacts,
)
from app.integrations.vault.stub import InMemorySecretStore
from app.repositories.contact import ContactRepository
from app.repositories.user import LinkedAccountRepository
from app.services.contacts_service import ContactsService

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeGoogleContacts(GoogleContactsPort):
    """In-memory People API double for service-layer tests.

    Records every refresh_token observed so we can assert the wiring pulled
    the right secret. Etag bumps on every write so the unchanged/updated
    branches in :meth:`ContactsService._upsert_one` can be exercised.
    """

    def __init__(self, contacts: list[GoogleContact] | None = None) -> None:
        self._store: dict[str, GoogleContact] = {
            c.resource_name: c for c in (contacts or [])
        }
        self.tokens_seen: list[str] = []
        self.create_calls: list[GoogleContact] = []
        self.update_calls: list[GoogleContact] = []
        self.delete_calls: list[str] = []
        self._etag_counter = 100  # avoid collision with stub fixtures

    # ----- port -----------------------------------------------------------

    def list_contacts(
        self, refresh_token: str, *, max_results: int = 250
    ) -> list[GoogleContact]:
        self.tokens_seen.append(refresh_token)
        return list(self._store.values())[:max_results]

    def create_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact:
        self.tokens_seen.append(refresh_token)
        self.create_calls.append(contact)
        new_name = f"people/cFAKE{len(self._store) + 1}"
        created = GoogleContact(
            resource_name=new_name,
            etag=self._next_etag(),
            display_name=contact.display_name,
            emails=list(contact.emails),
            phones=list(contact.phones),
            organization=contact.organization,
            title=contact.title,
            note=contact.note,
            group_resource_names=list(contact.group_resource_names),
        )
        self._store[new_name] = created
        return created

    def update_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact:
        self.tokens_seen.append(refresh_token)
        self.update_calls.append(contact)
        if not contact.etag:
            raise IntegrationError(
                "missing etag", code="contacts_missing_etag"
            )
        existing = self._store.get(contact.resource_name)
        if existing is None:
            raise NotFoundError(f"contact {contact.resource_name} not found")
        bumped = GoogleContact(
            resource_name=existing.resource_name,
            etag=self._next_etag(),
            display_name=contact.display_name,
            emails=list(contact.emails),
            phones=list(contact.phones),
            organization=contact.organization,
            title=contact.title,
            note=contact.note,
            group_resource_names=list(contact.group_resource_names),
        )
        self._store[bumped.resource_name] = bumped
        return bumped

    def delete_contact(self, refresh_token: str, resource_name: str) -> None:
        self.tokens_seen.append(refresh_token)
        self.delete_calls.append(resource_name)
        self._store.pop(resource_name, None)

    # ----- helpers --------------------------------------------------------

    def bump_etag_for(self, resource_name: str) -> None:
        """Simulate "someone else edited this contact in Google."""
        existing = self._store[resource_name]
        self._store[resource_name] = GoogleContact(
            resource_name=existing.resource_name,
            etag=self._next_etag(),
            display_name=existing.display_name + " (edited)",
            emails=list(existing.emails),
            phones=list(existing.phones),
            organization=existing.organization,
            title=existing.title,
            note=existing.note,
            group_resource_names=list(existing.group_resource_names),
        )

    def _next_etag(self) -> str:
        self._etag_counter += 1
        return f"fake-etag-{self._etag_counter}"


def _gcontact(
    rn: str = "people/c1", *, name: str = "Anu Iyer", etag: str = "etag-A"
) -> GoogleContact:
    return GoogleContact(
        resource_name=rn,
        etag=etag,
        display_name=name,
        emails=[f"{name.split()[0].lower()}@takshashilauniv.ac.in"],
        phones=["+919876543210"],
        organization="Takshashila University",
        title="Faculty",
        note=None,
        group_resource_names=["contactGroups/faculty"],
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def linked_account(db, sample_user) -> LinkedAccount:
    acct = LinkedAccount(
        app_user_id=sample_user.id,
        google_email="vc@takshashilauniv.ac.in",
        workspace_domain="takshashilauniv.ac.in",
        scopes=["https://www.googleapis.com/auth/contacts"],
        vault_ref=f"oauth/{sample_user.id}/vc@takshashilauniv.ac.in",
        status=AccountStatus.ACTIVE,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return acct


@pytest.fixture
def wired_service(db, linked_account):
    """Assemble a sync-capable :class:`ContactsService`."""
    secrets = InMemorySecretStore()
    secrets.write(
        linked_account.vault_ref,
        {
            "refresh_token": "rt_contacts_xyz",
            "scopes": linked_account.scopes,
            "google_email": linked_account.google_email,
        },
    )
    google = _FakeGoogleContacts(
        [
            _gcontact("people/c1", name="Anu Iyer", etag="etag-A"),
            _gcontact("people/c2", name="Babu Menon", etag="etag-B"),
        ]
    )
    svc = ContactsService(
        ContactRepository(db),
        accounts=LinkedAccountRepository(db),
        secrets=secrets,
        google=google,
    )
    return svc, google, linked_account


# ---------------------------------------------------------------------------
# sync_from_google — happy paths
# ---------------------------------------------------------------------------


def test_sync_creates_rows_for_new_contacts(wired_service):
    svc, google, acct = wired_service
    summary = svc.sync_from_google(acct.id)

    assert summary.fetched == 2
    assert summary.created == 2
    assert summary.updated == 0
    assert summary.unchanged == 0
    assert summary.errors == 0

    # The refresh_token from the secret store must reach the People API
    # client unchanged — never the vault_ref.
    assert google.tokens_seen
    assert all(t == "rt_contacts_xyz" for t in google.tokens_seen)

    # And the local rows must carry the People API coordinates so the next
    # sync can dedup by resource_name.
    rows = svc.list(acct.id)
    by_rn = {r.google_resource_name: r for r in rows}
    assert set(by_rn) == {"people/c1", "people/c2"}
    assert by_rn["people/c1"].name == "Anu Iyer"
    assert by_rn["people/c1"].google_etag == "etag-A"
    assert by_rn["people/c1"].last_synced_at is not None


def test_sync_is_idempotent_on_unchanged_etag(wired_service):
    svc, _g, acct = wired_service
    first = svc.sync_from_google(acct.id)
    second = svc.sync_from_google(acct.id)

    assert first.created == 2
    assert second.created == 0
    assert second.updated == 0
    assert second.unchanged == 2
    assert len(svc.list(acct.id)) == 2


def test_sync_updates_on_changed_etag(wired_service):
    svc, google, acct = wired_service
    svc.sync_from_google(acct.id)

    # Simulate an edit happening on Google's side.
    google.bump_etag_for("people/c1")

    summary = svc.sync_from_google(acct.id)
    assert summary.unchanged == 1  # c2 unchanged
    assert summary.updated == 1    # c1 picked up the new etag
    assert summary.created == 0

    refreshed = next(
        r for r in svc.list(acct.id) if r.google_resource_name == "people/c1"
    )
    assert refreshed.name.endswith("(edited)")


def test_sync_stamps_contacts_synced_at(wired_service, db):
    svc, _g, acct = wired_service
    assert acct.contacts_synced_at is None
    svc.sync_from_google(acct.id)
    db.refresh(acct)
    assert acct.contacts_synced_at is not None
    assert acct.contacts_synced_at.tzinfo is not None  # tz-aware


def test_sync_continues_past_per_row_failure(wired_service):
    """A single bad row must not abort the run — the user would rather see
    N-1 contacts than zero."""
    svc, google, acct = wired_service
    original = google.list_contacts

    def bad_then_good(refresh_token, *, max_results=250):
        rows = original(refresh_token, max_results=max_results)
        # Inject a row whose resource_name will be poisoned at upsert time.
        rows.append(
            GoogleContact(
                resource_name="people/CRASH",
                etag="etag-CRASH",
                display_name="Boom",
                emails=[],
                phones=[],
            )
        )
        return rows

    google.list_contacts = bad_then_good  # type: ignore[assignment]

    # Force the upsert path to blow up for the poisoned row only.
    real_get = svc.repo.get_by_resource_name

    def flaky_get(account_id, resource_name):
        if resource_name == "people/CRASH":
            raise RuntimeError("simulated DB hiccup")
        return real_get(account_id, resource_name)

    svc.repo.get_by_resource_name = flaky_get  # type: ignore[assignment]

    summary = svc.sync_from_google(acct.id)
    assert summary.fetched == 3
    assert summary.created == 2
    assert summary.errors == 1


def test_sync_logging_does_not_collide_with_logrecord_reserved_fields(
    wired_service, caplog
):
    """Regression: the completion log-line previously splatted
    ``summary.__dict__`` into ``extra=`` — which collides with LogRecord's
    reserved ``created`` attribute and raises ``KeyError`` at INFO level.

    Prod runs at INFO; unit tests at WARNING, so the bug slipped through.
    This test pins an INFO handler on the service logger so the log record
    is actually built, and asserts the sync completes cleanly.
    """
    import logging

    svc, _g, acct = wired_service
    with caplog.at_level(logging.INFO, logger="app.services.contacts_service"):
        summary = svc.sync_from_google(acct.id)

    assert summary.fetched == 2
    # And the completion line is emitted without raising.
    done = [r for r in caplog.records if r.msg == "contacts_sync_done"]
    assert len(done) == 1
    # None of the extras should shadow LogRecord built-ins.
    assert done[0].created_count == 2
    assert done[0].account_id == acct.id


# ---------------------------------------------------------------------------
# sync_from_google — error paths
# ---------------------------------------------------------------------------


def test_sync_without_dependencies_raises(db):
    """A bare service (no sync deps) must refuse the sync."""
    svc = ContactsService(ContactRepository(db))
    with pytest.raises(IntegrationError) as exc:
        svc.sync_from_google(account_id=1)
    assert exc.value.code == "contacts_sync_not_wired"


def test_sync_on_revoked_account_raises(db, wired_service):
    svc, _g, acct = wired_service
    acct.status = AccountStatus.REVOKED
    db.commit()

    with pytest.raises(IntegrationError) as exc:
        svc.sync_from_google(acct.id)
    assert exc.value.code == "account_not_active"


def test_sync_without_refresh_token_raises(db, sample_user):
    acct = LinkedAccount(
        app_user_id=sample_user.id,
        google_email="other@takshashilauniv.ac.in",
        workspace_domain="takshashilauniv.ac.in",
        scopes=[],
        vault_ref="oauth/missing/other@takshashilauniv.ac.in",
        status=AccountStatus.ACTIVE,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)

    svc = ContactsService(
        ContactRepository(db),
        accounts=LinkedAccountRepository(db),
        secrets=InMemorySecretStore(),  # never written
        google=_FakeGoogleContacts(),
    )
    with pytest.raises(IntegrationError) as exc:
        svc.sync_from_google(acct.id)
    assert exc.value.code == "missing_refresh_token"


def test_sync_wraps_unexpected_list_failure_as_integration_error(wired_service):
    svc, google, acct = wired_service

    def boom(refresh_token, *, max_results=250):
        raise RuntimeError("network down")

    google.list_contacts = boom  # type: ignore[assignment]

    with pytest.raises(IntegrationError) as exc:
        svc.sync_from_google(acct.id)
    assert exc.value.code == "contacts_list_failed"


# ---------------------------------------------------------------------------
# create / update / delete — push-through to Google
# ---------------------------------------------------------------------------


def test_create_pushes_to_google_and_stamps_resource_name(wired_service):
    svc, google, acct = wired_service
    payload = ContactCreate(
        display_name="Mahesh Rao",
        email="mahesh@takshashilauniv.ac.in",
        phone_e164="+919812340000",
        organization="Takshashila University",
        title="Registrar",
        relationship="staff",
    )
    created = svc.create(acct.id, payload)

    assert created.id is not None
    assert created.name == "Mahesh Rao"
    assert created.emails == ["mahesh@takshashilauniv.ac.in"]
    assert created.phones == ["+919812340000"]
    assert created.org == "Takshashila University"
    assert created.title == "Registrar"
    assert created.tags == ["staff"]

    # Pushed to Google with the right token + body, and the response was
    # stamped back onto the local row.
    assert google.tokens_seen == ["rt_contacts_xyz"]
    assert len(google.create_calls) == 1
    pushed = google.create_calls[0]
    assert pushed.display_name == "Mahesh Rao"
    assert pushed.emails == ["mahesh@takshashilauniv.ac.in"]

    # The fake stamps a "people/cFAKE*" resource_name — shape over exact value.
    assert (created.google_resource_name or "").startswith("people/cFAKE")
    assert created.google_etag is not None
    assert created.last_synced_at is not None


def test_update_passes_etag_and_mirrors_to_google(wired_service):
    svc, google, acct = wired_service
    svc.sync_from_google(acct.id)  # pre-populate locally

    target = next(
        r for r in svc.list(acct.id) if r.google_resource_name == "people/c1"
    )
    original_etag = target.google_etag

    updated = svc.update(
        acct.id,
        target.id,
        ContactUpdate(title="Senior Faculty", note="Promoted"),
    )

    assert updated.title == "Senior Faculty"
    assert updated.note == "Promoted"

    # update_contact called with the prior etag so Google can do
    # optimistic concurrency, and the response etag is now persisted.
    assert len(google.update_calls) == 1
    sent = google.update_calls[0]
    assert sent.resource_name == "people/c1"
    assert sent.etag == original_etag
    assert updated.google_etag != original_etag


def test_delete_removes_at_google_first_then_locally(wired_service):
    svc, google, acct = wired_service
    svc.sync_from_google(acct.id)

    target = next(
        r for r in svc.list(acct.id) if r.google_resource_name == "people/c2"
    )
    svc.delete(acct.id, target.id)

    assert google.delete_calls == ["people/c2"]
    remaining = svc.list(acct.id)
    assert all(r.google_resource_name != "people/c2" for r in remaining)


def test_delete_keeps_local_row_when_google_rejects(wired_service):
    """Google-first ordering: if the People API delete fails, the local row
    survives so a retry can re-converge."""
    svc, google, acct = wired_service
    svc.sync_from_google(acct.id)

    def boom(refresh_token, resource_name):
        raise IntegrationError("nope", code="contacts_delete_failed")

    google.delete_contact = boom  # type: ignore[assignment]

    target = next(
        r for r in svc.list(acct.id) if r.google_resource_name == "people/c1"
    )
    with pytest.raises(IntegrationError):
        svc.delete(acct.id, target.id)

    still_there = [
        r for r in svc.list(acct.id) if r.google_resource_name == "people/c1"
    ]
    assert len(still_there) == 1


def test_unwired_create_only_writes_locally(db, linked_account):
    """Without sync deps, create must still work — push is best-effort."""
    svc = ContactsService(ContactRepository(db))
    c = svc.create(
        linked_account.id,
        ContactCreate(name="Local Only", emails=["x@y.com"]),
    )
    assert c.id is not None
    assert c.google_resource_name is None  # no push happened


# ---------------------------------------------------------------------------
# StubGoogleContacts — exercise the stub directly
# ---------------------------------------------------------------------------


def test_stub_seeds_two_realistic_contacts():
    stub = StubGoogleContacts()
    rows = stub.list_contacts("ignored")
    rns = {r.resource_name for r in rows}
    assert "people/c100000001" in rns
    assert "people/c100000002" in rns
    by_name = {r.display_name for r in rows}
    assert "Dr. Priya Subramanian" in by_name


def test_stub_create_assigns_resource_name_and_etag():
    stub = StubGoogleContacts()
    before = len(stub.list_contacts("ignored"))
    created = stub.create_contact(
        "rt",
        GoogleContact(
            resource_name="",
            etag="",
            display_name="New Person",
            emails=["new@x.com"],
        ),
    )
    assert created.resource_name.startswith("people/c")
    assert created.etag
    assert len(stub.list_contacts("ignored")) == before + 1


def test_stub_update_rejects_stale_etag():
    stub = StubGoogleContacts()
    rows = stub.list_contacts("ignored")
    first = rows[0]

    with pytest.raises(IntegrationError) as exc:
        stub.update_contact(
            "rt",
            GoogleContact(
                resource_name=first.resource_name,
                etag="not-the-real-etag",
                display_name="X",
            ),
        )
    assert exc.value.code == "contacts_stale_etag"


def test_stub_update_requires_etag():
    stub = StubGoogleContacts()
    first = stub.list_contacts("ignored")[0]
    with pytest.raises(IntegrationError) as exc:
        stub.update_contact(
            "rt",
            GoogleContact(
                resource_name=first.resource_name,
                etag="",
                display_name="X",
            ),
        )
    assert exc.value.code == "contacts_missing_etag"


def test_stub_delete_is_idempotent():
    stub = StubGoogleContacts()
    rn = stub.list_contacts("ignored")[0].resource_name
    stub.delete_contact("rt", rn)
    # Second call must not raise.
    stub.delete_contact("rt", rn)
    assert all(r.resource_name != rn for r in stub.list_contacts("ignored"))


# ---------------------------------------------------------------------------
# Factory wiring
# ---------------------------------------------------------------------------


def test_factory_returns_stub_when_unconfigured(monkeypatch):
    from app.core.config import settings
    from app.integrations.google.contacts_factory import (
        get_google_contacts,
        reset_google_contacts,
    )

    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "")
    reset_google_contacts()
    assert isinstance(get_google_contacts(), StubGoogleContacts)
    reset_google_contacts()


def test_factory_returns_real_when_configured(monkeypatch):
    from app.core.config import settings
    from app.integrations.google.contacts_factory import (
        get_google_contacts,
        reset_google_contacts,
    )
    from app.integrations.google.contacts_sync import RealGoogleContacts

    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "test-id")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "test-secret")
    reset_google_contacts()
    assert isinstance(get_google_contacts(), RealGoogleContacts)
    reset_google_contacts()


# ---------------------------------------------------------------------------
# DTO contract — ContactOut keeps the FE-compatible aliases working
# ---------------------------------------------------------------------------


def test_contact_out_exposes_fe_compatible_computed_fields(db, linked_account):
    """The frontend renders ``display_name``/``email``/``phone_e164``/etc.
    These must keep working even though the storage shape is canonical."""
    svc = ContactsService(ContactRepository(db))
    row = svc.create(
        linked_account.id,
        ContactCreate(
            name="Sundar Iyer",
            emails=["sundar@takshashilauniv.ac.in"],
            phones=["+919812345678"],
            org="Takshashila University",
            tags=["faculty"],
        ),
    )
    out = ContactOut.model_validate(row)
    payload = out.model_dump()

    assert payload["display_name"] == "Sundar Iyer"
    assert payload["email"] == "sundar@takshashilauniv.ac.in"
    assert payload["phone_e164"] == "+919812345678"
    assert payload["organization"] == "Takshashila University"
    assert payload["relationship"] == "faculty"
    # And the canonical arrays are still there.
    assert payload["emails"] == ["sundar@takshashilauniv.ac.in"]
    assert payload["tags"] == ["faculty"]
