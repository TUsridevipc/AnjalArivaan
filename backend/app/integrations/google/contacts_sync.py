"""Google People API port + adapters (PRD §3.10).

Mirrors the design of :mod:`app.integrations.google.gmail_sync`: a tiny
``GoogleContactsPort`` Protocol with a deterministic in-memory ``Stub`` and a
lazy-imported ``Real`` adapter over ``google-api-python-client``.

Why a dedicated port instead of extending :class:`GoogleMailClient`?
----------------------------------------------------------------
Contacts have their own resource shape (``resource_name`` + ``etag`` for
optimistic concurrency), their own scope (``.../auth/contacts``), and their
own error surface (People API returns ``http 412`` on stale etag). Keeping
it separate means each adapter has a single responsibility and tests can
swap real/stub independently — same argument as for :class:`GmailSyncPort`.

Two-way sync contract
---------------------
- ``list_contacts`` returns every contact visible to the OAuth principal,
  paginated internally. Up to ``max_results`` total rows are returned —
  we cap at 1000 to keep a single request bounded.
- ``create_contact`` / ``update_contact`` / ``delete_contact`` perform the
  obvious write-through. ``update_contact`` requires a non-empty ``etag``
  on the input — Google rejects updates without one.

All network errors surface as :class:`IntegrationError` with a short
``code`` so the service layer can render a structured 502 to the UI.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.config import settings
from app.core.exceptions import IntegrationError, NotFoundError

logger = logging.getLogger(__name__)

GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"

# Full read-write contacts scope. Must match what's requested at OAuth start
# (:data:`app.services.account_service.GOOGLE_OAUTH_SCOPES`).
_CONTACTS_SCOPES = ("https://www.googleapis.com/auth/contacts",)

# People API personFields we care about. Adding a field here is the only
# change required to surface a new attribute — parsing is data-driven.
_PERSON_FIELDS = "names,emailAddresses,phoneNumbers,organizations,biographies,memberships"

# Safety cap: if a user has 50k contacts, we don't want to fetch them all in
# a single click. 1000 is People API's maximum pageSize anyway.
_MAX_LIST_RESULTS = 1000


@dataclass
class GoogleContact:
    """DTO returned by :class:`GoogleContactsPort`.

    ``resource_name`` is the opaque Google identifier (e.g.
    ``people/c1234567890``) — stable across renames, the only safe dedup key.
    ``etag`` is the optimistic-concurrency token; updates without it fail.
    """

    resource_name: str
    etag: str
    display_name: str
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    organization: str | None = None
    title: str | None = None
    note: str | None = None
    # Group memberships as Google resource names (e.g. "contactGroups/myContacts").
    # Surfaced as tags in the local model.
    group_resource_names: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


class GoogleContactsPort(Protocol):
    """Stateless People API reader/writer — caller supplies the refresh token.

    Matches the shape of :class:`app.integrations.google.gmail_sync.GmailSyncPort`
    so the two adapters share identical DI and factory conventions.
    """

    def list_contacts(
        self, refresh_token: str, *, max_results: int = 250
    ) -> list[GoogleContact]: ...

    def create_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact: ...

    def update_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact: ...

    def delete_contact(self, refresh_token: str, resource_name: str) -> None: ...


# ---------------------------------------------------------------------------
# Stub — used in tests and when GOOGLE_CLIENT_ID is blank.
# ---------------------------------------------------------------------------


class StubGoogleContacts(GoogleContactsPort):
    """In-memory People API — seeded with a small, realistic fixture.

    Keyed by ``resource_name``. Writes increment a monotonic ``etag`` so the
    service layer's optimistic-concurrency logic gets exercised in tests.
    """

    _ETAG_COUNTER = 0

    def __init__(self) -> None:
        self._store: dict[str, GoogleContact] = {}
        self._seed_fixtures()

    # ----- fixtures -------------------------------------------------------

    def _seed_fixtures(self) -> None:
        self._put(
            GoogleContact(
                resource_name="people/c100000001",
                etag=self._next_etag(),
                display_name="Dr. Priya Subramanian",
                emails=["priya.subramanian@takshashilauniv.ac.in"],
                phones=["+919812345678"],
                organization="Takshashila University",
                title="Dean, School of Sciences",
                note="NAAC peer-team contact",
                group_resource_names=["contactGroups/faculty"],
            )
        )
        self._put(
            GoogleContact(
                resource_name="people/c100000002",
                etag=self._next_etag(),
                display_name="R. Karthik",
                emails=["karthik.r@exampletravel.in"],
                phones=["+914422223333"],
                organization="ExampleTravel",
                title="Account Manager",
                note="Travel vendor",
                group_resource_names=["contactGroups/vendors"],
            )
        )

    # ----- port -----------------------------------------------------------

    def list_contacts(
        self, refresh_token: str, *, max_results: int = 250
    ) -> list[GoogleContact]:
        return list(self._store.values())[: min(max_results, _MAX_LIST_RESULTS)]

    def create_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact:
        # Google assigns the resource_name. Ignore whatever caller passed.
        new_name = f"people/c{200_000_000 + len(self._store) + 1}"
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
        self._put(created)
        return created

    def update_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact:
        if not contact.resource_name:
            raise IntegrationError(
                "update_contact requires a resource_name", code="contacts_missing_resource_name"
            )
        existing = self._store.get(contact.resource_name)
        if existing is None:
            raise NotFoundError(f"Contact {contact.resource_name} not found")
        if not contact.etag:
            raise IntegrationError(
                "update_contact requires a non-empty etag",
                code="contacts_missing_etag",
            )
        if contact.etag != existing.etag:
            raise IntegrationError(
                "Stale etag — contact was modified elsewhere",
                code="contacts_stale_etag",
            )
        updated = GoogleContact(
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
        self._put(updated)
        return updated

    def delete_contact(self, refresh_token: str, resource_name: str) -> None:
        # Idempotent: a missing key is fine.
        self._store.pop(resource_name, None)

    # ----- helpers --------------------------------------------------------

    def _put(self, c: GoogleContact) -> None:
        self._store[c.resource_name] = c

    @classmethod
    def _next_etag(cls) -> str:
        cls._ETAG_COUNTER += 1
        return f"etag-{cls._ETAG_COUNTER}"


# ---------------------------------------------------------------------------
# Real adapter — google-api-python-client
# ---------------------------------------------------------------------------


class RealGoogleContacts(GoogleContactsPort):
    """People API adapter.

    Lazy imports keep the module importable on test runners that don't
    install ``google-api-python-client``.
    """

    def list_contacts(
        self, refresh_token: str, *, max_results: int = 250
    ) -> list[GoogleContact]:
        service = self._build_service(refresh_token)
        out: list[GoogleContact] = []
        page_token: str | None = None
        remaining = min(max_results, _MAX_LIST_RESULTS)
        try:
            while remaining > 0:
                page_size = min(1000, remaining)
                req = service.people().connections().list(
                    resourceName="people/me",
                    personFields=_PERSON_FIELDS,
                    pageSize=page_size,
                    pageToken=page_token,
                )
                res = req.execute()
                for p in res.get("connections", []) or []:
                    out.append(_parse_person(p))
                remaining -= len(res.get("connections", []) or [])
                page_token = res.get("nextPageToken")
                if not page_token:
                    break
        except Exception as e:  # googleapiclient.errors.HttpError et al.
            raise IntegrationError(
                f"People API list failed: {e}", code="contacts_list_failed"
            ) from e
        return out

    def create_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact:
        service = self._build_service(refresh_token)
        body = _contact_to_person_body(contact)
        try:
            created = service.people().createContact(body=body).execute()
        except Exception as e:
            raise IntegrationError(
                f"People API create failed: {e}", code="contacts_create_failed"
            ) from e
        return _parse_person(created)

    def update_contact(
        self, refresh_token: str, contact: GoogleContact
    ) -> GoogleContact:
        if not contact.resource_name:
            raise IntegrationError(
                "update_contact requires a resource_name",
                code="contacts_missing_resource_name",
            )
        if not contact.etag:
            raise IntegrationError(
                "update_contact requires a non-empty etag",
                code="contacts_missing_etag",
            )
        service = self._build_service(refresh_token)
        body = _contact_to_person_body(contact)
        body["etag"] = contact.etag
        # updatePersonFields must enumerate which sections are being written.
        update_mask = ",".join([
            "names",
            "emailAddresses",
            "phoneNumbers",
            "organizations",
            "biographies",
        ])
        try:
            updated = (
                service.people()
                .updateContact(
                    resourceName=contact.resource_name,
                    updatePersonFields=update_mask,
                    body=body,
                )
                .execute()
            )
        except Exception as e:
            raise IntegrationError(
                f"People API update failed: {e}", code="contacts_update_failed"
            ) from e
        return _parse_person(updated)

    def delete_contact(self, refresh_token: str, resource_name: str) -> None:
        service = self._build_service(refresh_token)
        try:
            service.people().deleteContact(resourceName=resource_name).execute()
        except Exception as e:
            raise IntegrationError(
                f"People API delete failed: {e}", code="contacts_delete_failed"
            ) from e

    # ----- helpers --------------------------------------------------------

    @staticmethod
    def _build_service(refresh_token: str):
        """Construct an authenticated People v1 service."""
        from google.oauth2.credentials import Credentials  # type: ignore
        from googleapiclient.discovery import build  # type: ignore

        if not (settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET):
            raise IntegrationError(
                "Google OAuth client is not configured — cannot sync Contacts.",
                code="oauth_not_configured",
            )
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri=GOOGLE_TOKEN_URI,
            client_id=settings.GOOGLE_CLIENT_ID,
            client_secret=settings.GOOGLE_CLIENT_SECRET,
            scopes=list(_CONTACTS_SCOPES),
        )
        return build("people", "v1", credentials=creds, cache_discovery=False)


# ---------------------------------------------------------------------------
# People API payload parsers
# ---------------------------------------------------------------------------


def _parse_person(p: dict[str, Any]) -> GoogleContact:
    """Translate a People API ``Person`` resource into :class:`GoogleContact`."""
    names = p.get("names") or []
    emails = p.get("emailAddresses") or []
    phones = p.get("phoneNumbers") or []
    orgs = p.get("organizations") or []
    bios = p.get("biographies") or []
    memberships = p.get("memberships") or []

    display_name = (names[0].get("displayName") if names else "") or ""
    # Fall back to first email's local part if no name is set. Prevents the
    # UI from rendering "(no name)" cards for people who are contact-linked
    # only from message headers.
    if not display_name and emails:
        local = (emails[0].get("value") or "").split("@", 1)[0]
        display_name = local or emails[0].get("value", "")

    org_obj = orgs[0] if orgs else {}
    return GoogleContact(
        resource_name=p.get("resourceName", ""),
        etag=p.get("etag", ""),
        display_name=display_name,
        emails=[e.get("value", "") for e in emails if e.get("value")],
        phones=[ph.get("value", "") for ph in phones if ph.get("value")],
        organization=org_obj.get("name") or None,
        title=org_obj.get("title") or None,
        note=(bios[0].get("value") if bios else None),
        group_resource_names=[
            m.get("contactGroupMembership", {}).get("contactGroupResourceName", "")
            for m in memberships
            if m.get("contactGroupMembership")
        ],
    )


def _contact_to_person_body(c: GoogleContact) -> dict[str, Any]:
    """Translate a :class:`GoogleContact` into a People API write body."""
    body: dict[str, Any] = {
        "names": [{"givenName": c.display_name, "displayName": c.display_name}]
        if c.display_name
        else [],
        "emailAddresses": [{"value": e} for e in c.emails],
        "phoneNumbers": [{"value": p} for p in c.phones],
    }
    if c.organization or c.title:
        body["organizations"] = [
            {"name": c.organization or "", "title": c.title or ""}
        ]
    if c.note:
        body["biographies"] = [{"value": c.note, "contentType": "TEXT_PLAIN"}]
    return body
