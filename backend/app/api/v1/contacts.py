"""Contacts, signature, out-of-office endpoints (PRD §3.10).

Adds the two-way Google People API sync surface on top of the existing CRUD:

- ``POST /contacts/sync``       — pull all contacts for the linked account.
- ``PATCH /contacts/{id}``      — partial update; mirrors to Google if linked.
- ``DELETE /contacts/{id}``     — delete locally + at Google.
"""
from fastapi import APIRouter, Depends, Query, status

from app.api.deps import (
    CurrentUser,
    get_account_service,
    get_contacts_service,
    get_ooo_service,
    get_signature_service,
)
from app.domain.schemas.contact import (
    ContactCreate,
    ContactOut,
    ContactSyncResult,
    ContactUpdate,
    OutOfOfficeCreate,
    OutOfOfficeOut,
    SignatureCreate,
    SignatureOut,
)
from app.services.account_service import AccountService
from app.services.contacts_service import (
    ContactsService,
    OutOfOfficeService,
    SignatureService,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------


@router.get("", response_model=list[ContactOut])
def list_contacts(
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: ContactsService = Depends(get_contacts_service),
):
    acct_svc.ensure_ownership(user.id, account_id)
    return [ContactOut.model_validate(c) for c in svc.list(account_id)]


@router.post("", response_model=ContactOut, status_code=status.HTTP_201_CREATED)
def create_contact(
    payload: ContactCreate,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: ContactsService = Depends(get_contacts_service),
):
    acct_svc.ensure_ownership(user.id, account_id)
    return ContactOut.model_validate(svc.create(account_id, payload))


@router.patch("/{contact_id}", response_model=ContactOut)
def update_contact(
    contact_id: int,
    payload: ContactUpdate,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: ContactsService = Depends(get_contacts_service),
):
    acct_svc.ensure_ownership(user.id, account_id)
    return ContactOut.model_validate(svc.update(account_id, contact_id, payload))


@router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_contact(
    contact_id: int,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: ContactsService = Depends(get_contacts_service),
) -> None:
    acct_svc.ensure_ownership(user.id, account_id)
    svc.delete(account_id, contact_id)


@router.post("/sync", response_model=ContactSyncResult)
def sync_contacts(
    account_id: int = Query(...),
    max_results: int = Query(default=250, ge=1, le=1000),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: ContactsService = Depends(get_contacts_service),
) -> ContactSyncResult:
    """Pull every contact for the linked account from Google People API.

    Idempotent — re-syncing only updates rows whose Google etag changed.
    """
    acct_svc.ensure_ownership(user.id, account_id)
    summary = svc.sync_from_google(account_id, max_results=max_results)
    return ContactSyncResult(
        fetched=summary.fetched,
        created=summary.created,
        updated=summary.updated,
        unchanged=summary.unchanged,
        errors=summary.errors,
    )


# ---------------------------------------------------------------------------
# Signatures + OOO (unchanged)
# ---------------------------------------------------------------------------


@router.post(
    "/signature", response_model=SignatureOut, status_code=status.HTTP_201_CREATED
)
def create_signature(
    payload: SignatureCreate,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: SignatureService = Depends(get_signature_service),
):
    acct_svc.ensure_ownership(user.id, account_id)
    return SignatureOut.model_validate(svc.create(account_id, payload))


@router.post("/signature/{signature_id}/default", response_model=SignatureOut)
async def set_default_signature(
    signature_id: int,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: SignatureService = Depends(get_signature_service),
):
    acct_svc.ensure_ownership(user.id, account_id)
    return SignatureOut.model_validate(
        await svc.set_default(account_id, signature_id)
    )


@router.post(
    "/ooo", response_model=OutOfOfficeOut, status_code=status.HTTP_201_CREATED
)
async def set_ooo(
    payload: OutOfOfficeCreate,
    account_id: int = Query(...),
    user: CurrentUser = None,
    acct_svc: AccountService = Depends(get_account_service),
    svc: OutOfOfficeService = Depends(get_ooo_service),
):
    acct_svc.ensure_ownership(user.id, account_id)
    return OutOfOfficeOut.model_validate(await svc.set_ooo(account_id, payload))
