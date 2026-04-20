"""Linked-account management: OAuth linking, switching, isolation (PRD §3.1, §4.2)."""
from __future__ import annotations

from typing import Callable
from urllib.parse import urlencode

from app.core.config import settings
from app.core.exceptions import AuthorizationError, ConflictError, ValidationError
from app.domain.models.user import AccountStatus, LinkedAccount
from app.integrations.google import oauth as google_oauth
from app.integrations.vault.base import SecretStore
from app.repositories.user import LinkedAccountRepository

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_SCOPES = (
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
    # Full read-write so we can two-way sync contacts (PRD §3.10).
    # Re-link existing accounts after this change to upgrade the consent.
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/gmail.settings.basic",
    "https://www.googleapis.com/auth/drive.file",
    "openid",
    "email",
    "profile",
)


class AccountService:
    """Owns the OAuth dance and the per-account isolation invariant.

    The three injected dependencies (``exchange_code``, ``decode_id_token``,
    ``revoke_at_provider``) let tests mock the Google HTTP calls without
    patching module globals.
    """

    def __init__(
        self,
        accounts: LinkedAccountRepository,
        secrets: SecretStore,
        *,
        exchange_code: Callable[[str], google_oauth.GoogleTokenResponse] | None = None,
        decode_id_token: Callable[[str], dict] | None = None,
        revoke_at_provider: Callable[[str], None] | None = None,
    ) -> None:
        self.accounts = accounts
        self.secrets = secrets
        self._exchange_code = exchange_code or google_oauth.exchange_code
        self._decode_id_token = decode_id_token or google_oauth.decode_id_token
        self._revoke_at_provider = revoke_at_provider or google_oauth.revoke_refresh_token

    # ---- OAuth start/callback ---------------------------------------------

    def start_oauth(self, user_id: int) -> tuple[str, str]:
        """Return ``(authorization_url, state)``.

        The ``state`` is a JWT signed with ``SECRET_KEY`` — it carries the
        user_id so the callback (which has no Bearer token on Google's redirect)
        can authenticate the flow without a session lookup.
        """
        google_oauth.require_oauth_configured()
        state = google_oauth.sign_state(user_id)
        params = {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "redirect_uri": settings.GOOGLE_OAUTH_REDIRECT_URI,
            "response_type": "code",
            "scope": " ".join(GOOGLE_OAUTH_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "hd": settings.GOOGLE_WORKSPACE_ALLOWED_DOMAIN,
            "state": state,
            "include_granted_scopes": "true",
        }
        url = f"{GOOGLE_AUTHORIZE_URL}?{urlencode(params)}"
        return url, state

    def handle_oauth_callback(self, code: str, state: str) -> LinkedAccount:
        """End-to-end callback handler: verify ``state``, exchange ``code`` for
        tokens, and persist a :class:`LinkedAccount`."""
        user_id = google_oauth.verify_state(state)
        tokens = self._exchange_code(code)
        claims = self._decode_id_token(tokens.id_token)
        google_email = (claims.get("email") or "").strip().lower()
        workspace_domain = claims.get("hd") or ""
        if not google_email:
            raise ValidationError(
                "Google did not return an email claim in the id_token.",
                code="oauth_missing_email",
            )
        return self.complete_oauth(
            user_id=user_id,
            google_email=google_email,
            workspace_domain=workspace_domain,
            refresh_token=tokens.refresh_token,
            scopes=tokens.scopes or list(GOOGLE_OAUTH_SCOPES),
        )

    def complete_oauth(
        self,
        user_id: int,
        google_email: str,
        workspace_domain: str,
        refresh_token: str,
        scopes: list[str],
    ) -> LinkedAccount:
        if workspace_domain != settings.GOOGLE_WORKSPACE_ALLOWED_DOMAIN:
            raise ValidationError(
                f"Workspace '{workspace_domain}' is not whitelisted — must be "
                f"{settings.GOOGLE_WORKSPACE_ALLOWED_DOMAIN}"
            )
        if self.accounts.get_by_google_email(google_email):
            raise ConflictError(f"Account {google_email} is already linked")
        vault_ref = f"oauth/{user_id}/{google_email}"
        self.secrets.write(
            vault_ref,
            {"refresh_token": refresh_token, "scopes": scopes, "google_email": google_email},
        )
        acct = LinkedAccount(
            app_user_id=user_id,
            google_email=google_email.lower(),
            workspace_domain=workspace_domain,
            scopes=scopes,
            vault_ref=vault_ref,
            status=AccountStatus.ACTIVE,
        )
        self.accounts.add(acct)
        self.accounts.commit()
        return acct

    # ---- Switching / isolation --------------------------------------------

    def ensure_ownership(self, user_id: int, account_id: int) -> LinkedAccount:
        """Guard clause — used by all account-scoped routes to prevent IDOR."""
        acct = self.accounts.get_or_404(account_id)
        if acct.app_user_id != user_id:
            raise AuthorizationError("You do not own this linked account")
        return acct

    def list_for_user(self, user_id: int) -> list[LinkedAccount]:
        return self.accounts.list_for_user(user_id)

    # ---- Revocation --------------------------------------------------------

    def revoke(self, user_id: int, account_id: int) -> LinkedAccount:
        """Mark a linked account revoked and drop its secret.

        Best-effort calls Google's revoke endpoint too, but local revocation
        happens even if Google is unreachable — the app stops using the token
        immediately, which is the real security guarantee.
        """
        acct = self.ensure_ownership(user_id, account_id)
        if acct.status == AccountStatus.REVOKED:
            return acct

        # Read the refresh token (if still present) before wiping the secret,
        # so we can ask Google to invalidate it.
        refresh_token: str | None = None
        try:
            data = self.secrets.read(acct.vault_ref)
            refresh_token = data.get("refresh_token") if data else None
        except Exception:  # noqa: BLE001 — secret_store may raise on key rotation
            refresh_token = None

        if refresh_token:
            self._revoke_at_provider(refresh_token)

        # Wipe the secret regardless (idempotent). Swallow: local state must
        # still move to REVOKED even if the secret store blips.
        try:
            self.secrets.delete(acct.vault_ref)
        except Exception:  # noqa: BLE001
            pass

        acct.status = AccountStatus.REVOKED
        self.accounts.commit()
        return acct
