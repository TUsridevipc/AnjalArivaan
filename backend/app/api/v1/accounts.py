"""Linked Google Workspace account endpoints."""
import logging
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import RedirectResponse

from app.api.deps import CurrentUser, get_account_service, get_mail_service
from app.core.config import settings
from app.core.exceptions import DomainError
from app.domain.schemas.account import LinkedAccountOut, OAuthStartResponse
from app.services.account_service import AccountService
from app.services.mail_service import MailService

logger = logging.getLogger(__name__)

# How many messages to pull on first link. Enough to look populated in the
# UI immediately, not so many that we sit on the OAuth callback redirect for
# seconds — the user is waiting with a spinning Google tab.
INITIAL_SYNC_MESSAGES = 25

router = APIRouter()


@router.get("", response_model=list[LinkedAccountOut])
def list_linked(user: CurrentUser, svc: AccountService = Depends(get_account_service)):
    return [LinkedAccountOut.model_validate(a) for a in svc.list_for_user(user.id)]


@router.post("/oauth/start", response_model=OAuthStartResponse)
def start_oauth(user: CurrentUser, svc: AccountService = Depends(get_account_service)):
    url, state = svc.start_oauth(user.id)
    return OAuthStartResponse(authorization_url=url, state=state)


@router.get("/oauth/callback", include_in_schema=False)
async def oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    svc: AccountService = Depends(get_account_service),
    mail_svc: MailService = Depends(get_mail_service),
):
    """Handle Google's redirect after user consent.

    This is a browser GET — no Authorization header — so we authenticate via
    the signed ``state`` token instead of ``CurrentUser``. On any failure we
    redirect to the Settings page with a ``?oauth_error=...`` query param so
    the UI can surface a friendly message; on success we redirect with
    ``?linked=<google_email>``.

    After a successful link we kick off a best-effort initial inbox sync so
    the user doesn't land on an empty ``/mail`` page. Sync failures are
    logged but never fail the link — the refresh token is already safely
    stored, and the user can click "Sync now" from the UI to retry.
    """
    if error:
        return _redirect_to_settings(oauth_error=error)
    if not code or not state:
        return _redirect_to_settings(oauth_error="missing_code_or_state")

    try:
        acct = svc.handle_oauth_callback(code=code, state=state)
    except DomainError as e:
        return _redirect_to_settings(oauth_error=e.code, detail=e.message)
    except Exception as e:  # noqa: BLE001 — never expose raw stack to the user
        return _redirect_to_settings(oauth_error="oauth_unexpected", detail=str(e)[:200])

    # Best-effort initial sync. Anything here is non-fatal.
    try:
        result = await mail_svc.sync_inbox(acct.id, max_results=INITIAL_SYNC_MESSAGES)
        logger.info(
            "initial_sync_ok",
            extra={
                "account_id": acct.id,
                "ingested": result.ingested,
                "skipped": result.skipped,
                "errors": result.errors,
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "initial_sync_failed",
            extra={"account_id": acct.id, "err": str(e)[:200]},
        )

    return _redirect_to_settings(linked=acct.google_email)


@router.post("/{account_id}/revoke", response_model=LinkedAccountOut)
def revoke_linked_account(
    account_id: int,
    user: CurrentUser,
    svc: AccountService = Depends(get_account_service),
):
    """Revoke a linked Google account and wipe its stored refresh token."""
    acct = svc.revoke(user.id, account_id)
    return LinkedAccountOut.model_validate(acct)


@router.post("/link", response_model=LinkedAccountOut, status_code=status.HTTP_201_CREATED)
def complete_link(
    google_email: str,
    workspace_domain: str,
    refresh_token: str,
    scopes: list[str],
    user: CurrentUser,
    svc: AccountService = Depends(get_account_service),
):
    """Backend-side completion of OAuth used by tooling/tests that bypass the
    browser flow (the production path is ``GET /oauth/callback``)."""
    acct = svc.complete_oauth(user.id, google_email, workspace_domain, refresh_token, scopes)
    return LinkedAccountOut.model_validate(acct)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _redirect_to_settings(
    *,
    linked: str | None = None,
    oauth_error: str | None = None,
    detail: str | None = None,
) -> RedirectResponse:
    """Send the browser back to the frontend /settings page with status query
    params. Falls back to the first CORS origin; the FE is assumed to live
    there (override via ``FRONTEND_BASE_URL`` if needed)."""
    base = (settings.FRONTEND_BASE_URL or "").rstrip("/")
    if not base:
        base = (settings.CORS_ORIGINS[0] if settings.CORS_ORIGINS else "http://localhost:3000")
        base = base.rstrip("/")
    params: dict[str, str] = {}
    if linked:
        params["linked"] = linked
    if oauth_error:
        params["oauth_error"] = oauth_error
    if detail:
        params["detail"] = detail
    q = f"?{urlencode(params, quote_via=quote)}" if params else ""
    return RedirectResponse(url=f"{base}/settings{q}", status_code=status.HTTP_303_SEE_OTHER)
