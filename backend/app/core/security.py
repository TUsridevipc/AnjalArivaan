"""Authentication primitives: password hashing, JWTs, TOTP.

Password hashing uses the ``bcrypt`` library directly rather than going through
``passlib``. passlib 1.7.4 is unmaintained and its bcrypt backend triggers a
``detect_wrap_bug`` probe at startup that hashes a >72-byte test string; modern
bcrypt (4.x+) refuses to silently truncate and raises ``ValueError``, which
kills passlib's backend initialization and therefore breaks login. Calling
bcrypt directly sidesteps that entire compatibility hazard.
"""
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import pyotp
from jose import JWTError, jwt

from app.core.config import settings

# bcrypt truncates passwords to 72 bytes (algorithmic limit). Rather than hide
# it, clamp + document: 72 bytes of UTF-8 is ~72 ASCII chars or ~18 emoji —
# easily enough for any realistic password policy. Longer inputs are truncated
# at encode time so ``hash_password`` and ``verify_password`` agree.
_BCRYPT_MAX_BYTES = 72


def _bcrypt_bytes(plain: str) -> bytes:
    encoded = plain.encode("utf-8")
    # Safe truncation: never split a UTF-8 continuation byte mid-codepoint.
    if len(encoded) <= _BCRYPT_MAX_BYTES:
        return encoded
    truncated = encoded[:_BCRYPT_MAX_BYTES]
    # Walk back until we land on a valid UTF-8 boundary.
    while truncated:
        try:
            truncated.decode("utf-8")
            return truncated
        except UnicodeDecodeError:
            truncated = truncated[:-1]
    return b""


# ---- Passwords -------------------------------------------------------------

def hash_password(plain: str) -> str:
    """Hash a plaintext password with bcrypt (cost=12, per-hash random salt)."""
    hashed = bcrypt.hashpw(_bcrypt_bytes(plain), bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """Return True iff ``plain`` matches ``hashed``. Constant-time, never raises."""
    try:
        return bcrypt.checkpw(_bcrypt_bytes(plain), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        # Malformed hash in the DB → treat as mismatch, don't leak 500.
        return False


# ---- JWT -------------------------------------------------------------------

def create_access_token(subject: str, extra_claims: dict[str, Any] | None = None) -> str:
    """Mint a short-lived access JWT."""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": subject,
        "iat": now,
        "exp": now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
        "typ": "access",
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(subject: str) -> str:
    """Mint a refresh JWT (longer TTL)."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "iat": now,
        "exp": now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        "typ": "refresh",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> dict[str, Any]:
    """Decode a JWT, raising JWTError on invalid/expired tokens."""
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except JWTError as e:
        raise JWTError(f"Invalid token: {e}") from e


# ---- MFA (TOTP) ------------------------------------------------------------

def generate_totp_secret() -> str:
    """Generate a fresh base32 TOTP secret."""
    return pyotp.random_base32()


def totp_provisioning_uri(secret: str, account_name: str) -> str:
    """Return an otpauth:// URI suitable for QR code generation."""
    return pyotp.TOTP(secret).provisioning_uri(
        name=account_name, issuer_name=settings.MFA_ISSUER
    )


def verify_totp(secret: str, code: str) -> bool:
    """Validate a 6-digit TOTP code with a ±1 step window."""
    return pyotp.TOTP(secret).verify(code, valid_window=1)
