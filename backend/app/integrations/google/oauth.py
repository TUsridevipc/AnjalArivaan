"""Google OAuth helpers.

Kept thin and dependency-light: state signing via ``python-jose`` (already on
the classpath for JWTs) and the code exchange via ``httpx``. This avoids
pulling in another auth library and keeps the unit tests fast.

Design
------
- ``sign_state`` / ``verify_state`` round-trip ``(user_id, nonce)`` inside a
  JWT signed with ``SECRET_KEY``. The nonce is cosmetic — CSRF protection is
  provided by the signature itself — but makes each authorization URL unique.
- ``exchange_code`` POSTs to Google's token endpoint and returns a typed
  :class:`GoogleTokenResponse`. Callers decode the ``id_token`` with
  :func:`decode_id_token` to get the Google account email + workspace domain.
- Anything below is pure (aside from the single HTTP call) so the service
  layer can mock it trivially.
"""
from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from secrets import token_urlsafe
from typing import Any

import httpx
from jose import JWTError, jwt

from app.core.config import settings
from app.core.exceptions import AuthenticationError, IntegrationError, ValidationError

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
STATE_TTL_SECONDS = 10 * 60  # 10 minutes — a human has to click through Google consent


# ---------------------------------------------------------------------------
# State signing (CSRF)
# ---------------------------------------------------------------------------

def sign_state(user_id: int) -> str:
    """Return a short-lived signed token binding the flow to ``user_id``."""
    now = int(time.time())
    payload = {
        "sub": str(user_id),
        "nonce": token_urlsafe(16),
        "iat": now,
        "exp": now + STATE_TTL_SECONDS,
        "typ": "oauth_state",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def verify_state(state: str) -> int:
    """Return ``user_id`` from a valid state token, else raise."""
    try:
        payload = jwt.decode(state, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except JWTError as e:
        raise AuthenticationError(f"Invalid OAuth state: {e}", code="oauth_bad_state") from e
    if payload.get("typ") != "oauth_state":
        raise AuthenticationError("Wrong token type for OAuth state", code="oauth_bad_state")
    try:
        return int(payload["sub"])
    except (KeyError, TypeError, ValueError) as e:
        raise AuthenticationError("Malformed OAuth state", code="oauth_bad_state") from e


# ---------------------------------------------------------------------------
# Config guard
# ---------------------------------------------------------------------------

def require_oauth_configured() -> None:
    """Raise if Google OAuth credentials aren't filled in.

    We check at request time (not import time) so missing config produces a
    clear 400 from the API instead of a cryptic 500/404 further along.
    """
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        raise ValidationError(
            "Google OAuth is not configured on the server. "
            "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env and restart "
            "the backend.",
            code="oauth_not_configured",
        )


# ---------------------------------------------------------------------------
# Token exchange
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GoogleTokenResponse:
    access_token: str
    refresh_token: str
    id_token: str
    scopes: list[str]
    expires_in: int


def exchange_code(code: str, *, http: httpx.Client | None = None) -> GoogleTokenResponse:
    """Swap an authorization ``code`` for refresh/access/id tokens."""
    require_oauth_configured()
    data = {
        "code": code,
        "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET,
        "redirect_uri": settings.GOOGLE_OAUTH_REDIRECT_URI,
        "grant_type": "authorization_code",
    }
    client = http or httpx.Client(timeout=10.0)
    try:
        res = client.post(GOOGLE_TOKEN_URL, data=data)
    except httpx.HTTPError as e:
        raise IntegrationError(f"Google token endpoint unreachable: {e}") from e
    finally:
        if http is None:
            client.close()

    if res.status_code != 200:
        # Google returns a JSON body with ``error`` + ``error_description``.
        try:
            body = res.json()
        except ValueError:
            body = {"error": "unknown", "error_description": res.text[:200]}
        raise IntegrationError(
            f"Google rejected the code: {body.get('error_description') or body.get('error')}",
            code="oauth_code_exchange_failed",
        )

    payload = res.json()
    refresh = payload.get("refresh_token")
    if not refresh:
        # Google omits the refresh_token on re-consent unless prompt=consent
        # was used. ``start_oauth`` already sets that, so this should be rare.
        raise IntegrationError(
            "Google did not return a refresh_token. Re-run the flow with "
            "'prompt=consent' and ensure the account hasn't been previously "
            "authorized for this app.",
            code="oauth_no_refresh_token",
        )
    return GoogleTokenResponse(
        access_token=payload["access_token"],
        refresh_token=refresh,
        id_token=payload.get("id_token", ""),
        scopes=(payload.get("scope") or "").split(),
        expires_in=payload.get("expires_in", 3600),
    )


# ---------------------------------------------------------------------------
# id_token decoding (claim extraction only — signature verification would
# require a JWKS round-trip; we only receive this token on a TLS POST to
# Google's token endpoint, so the channel itself is the trust anchor here).
# ---------------------------------------------------------------------------

def decode_id_token(id_token: str) -> dict[str, Any]:
    """Parse the ``id_token`` JWT and return its claims (email, hd, ...)."""
    if not id_token or id_token.count(".") != 2:
        raise IntegrationError("Missing or malformed id_token", code="oauth_bad_id_token")
    _header, body, _sig = id_token.split(".")
    # base64url — pad to multiple of 4
    padded = body + "=" * (-len(body) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise IntegrationError(f"Could not decode id_token claims: {e}") from e
    return claims


# ---------------------------------------------------------------------------
# Refresh-token revocation at Google (best-effort)
# ---------------------------------------------------------------------------

def revoke_refresh_token(refresh_token: str, *, http: httpx.Client | None = None) -> None:
    """Ask Google to invalidate the refresh token. Best-effort: swallow network
    errors so local revocation isn't blocked by a transient Google outage."""
    client = http or httpx.Client(timeout=5.0)
    try:
        client.post(GOOGLE_REVOKE_URL, data={"token": refresh_token})
    except httpx.HTTPError:
        # Caller still marks the account revoked locally — that's the real
        # security invariant.
        pass
    finally:
        if http is None:
            client.close()
