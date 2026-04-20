"""Idempotent bootstrap: ensure a super-admin exists on a fresh environment.

Usage
-----
From the host::

    make seed-admin

Or directly (reads from the same ``.env`` FastAPI does)::

    cd backend && python -m app.cli.seed_admin

Or inside the backend container::

    docker compose -f infra/docker-compose.yml exec backend \\
        python -m app.cli.seed_admin

Behaviour
---------
- **Missing user** → creates a super-admin with ``mfa_enabled=False`` so the
  operator can log in with just email+password, then enroll MFA from the UI.
- **Existing user, not super-admin** → promotes to super-admin and fills in
  any blank profile fields. **Does not** touch the password.
- **Existing user, already super-admin** → no-op (safe to run on every boot).
- **``SEED_ADMIN_RESET_PASSWORD=true``** → additionally resets the password
  hash to the value in ``SEED_ADMIN_PASSWORD``. Use for recovery only.

The command never prints the password — operators read it from their env/
secrets manager. Exit code is ``0`` on success, ``1`` on misconfiguration.
"""
from __future__ import annotations

import logging
import os
import sys
from enum import StrEnum

from pydantic import BaseModel, EmailStr, Field

from app.core.config import settings
from app.core.database import session_scope
from app.core.security import hash_password
from app.domain.models.user import AppUser, UserStatus
from app.repositories.user import AppUserRepository

logger = logging.getLogger(__name__)

# The password default baked into settings. If SEED_ADMIN_PASSWORD is unset in
# the environment, we use this value — and explicitly tell the operator so
# they don't guess a different password at login.
DEFAULT_SEED_PASSWORD = "ChangeMeOnFirstLogin!"


# ---------------------------------------------------------------------------
# Spec (validated input to the pure seed function)
# ---------------------------------------------------------------------------

class SeedAdminSpec(BaseModel):
    """Inputs for :func:`seed_admin`. Enforces the same policy as signup."""

    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    full_name: str
    designation: str
    reset_password: bool = False


class SeedOutcome(StrEnum):
    CREATED = "created"
    PROMOTED = "promoted"
    PASSWORD_RESET = "password_reset"
    NOOP = "noop"


class SeedResult(BaseModel):
    outcome: SeedOutcome
    user_id: int
    email: str


# ---------------------------------------------------------------------------
# Pure core — testable against any Session
# ---------------------------------------------------------------------------

def seed_admin(db, spec: SeedAdminSpec) -> SeedResult:
    """Ensure a super-admin matching ``spec`` exists. Idempotent.

    Returns a :class:`SeedResult` describing what happened. Commits to ``db``
    before returning so callers (both CLI and tests) see the change.
    """
    users = AppUserRepository(db)
    email = spec.email.lower()
    existing = users.get_by_email(email)

    if existing is None:
        user = AppUser(
            email=email,
            password_hash=hash_password(spec.password),
            full_name=spec.full_name,
            designation=spec.designation,
            is_super_admin=True,
            is_dept_admin=False,
            mfa_enabled=False,
            status=UserStatus.ACTIVE,
        )
        users.add(user)
        users.commit()
        db.refresh(user)
        return SeedResult(outcome=SeedOutcome.CREATED, user_id=user.id, email=email)

    outcome = SeedOutcome.NOOP

    if not existing.is_super_admin:
        existing.is_super_admin = True
        outcome = SeedOutcome.PROMOTED

    # Fill in blank profile fields, but never clobber operator-set values.
    if not existing.full_name:
        existing.full_name = spec.full_name
        if outcome is SeedOutcome.NOOP:
            outcome = SeedOutcome.PROMOTED
    if not existing.designation:
        existing.designation = spec.designation
        if outcome is SeedOutcome.NOOP:
            outcome = SeedOutcome.PROMOTED

    # Opt-in password rotation wins over "promoted" in the outcome
    # (the operator explicitly asked for a reset).
    if spec.reset_password:
        existing.password_hash = hash_password(spec.password)
        outcome = SeedOutcome.PASSWORD_RESET

    users.commit()
    return SeedResult(outcome=outcome, user_id=existing.id, email=email)


# ---------------------------------------------------------------------------
# CLI wrapper — reads env, opens a session, prints a one-line result
# ---------------------------------------------------------------------------

def _spec_from_settings() -> SeedAdminSpec:
    """Build a spec from the application settings (reads SEED_ADMIN_*)."""
    return SeedAdminSpec(
        email=settings.SEED_ADMIN_EMAIL,
        password=settings.SEED_ADMIN_PASSWORD,
        full_name=settings.SEED_ADMIN_FULL_NAME,
        designation=settings.SEED_ADMIN_DESIGNATION,
        reset_password=settings.SEED_ADMIN_RESET_PASSWORD,
    )


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    try:
        spec = _spec_from_settings()
    except Exception as e:  # pydantic ValidationError or similar
        logger.error("SEED_ADMIN_* configuration invalid: %s", e)
        return 1

    with session_scope() as db:
        result = seed_admin(db, spec)

    # Human-readable outcome. Never logs the password.
    messages = {
        SeedOutcome.CREATED: "Created super-admin user",
        SeedOutcome.PROMOTED: "Promoted existing user to super-admin",
        SeedOutcome.PASSWORD_RESET: "Reset password for super-admin",
        SeedOutcome.NOOP: "Super-admin already up to date (no changes)",
    }
    logger.info(
        "%s: id=%d email=%s",
        messages[result.outcome],
        result.user_id,
        result.email,
    )

    # Extra operator hints so credential mismatches at login are obvious.
    # We never log the password itself — only its provenance.
    pw_from_env = os.environ.get("SEED_ADMIN_PASSWORD") is not None
    is_default_pw = settings.SEED_ADMIN_PASSWORD == DEFAULT_SEED_PASSWORD
    if result.outcome is SeedOutcome.NOOP:
        logger.info(
            "Login with email=%s and the password you originally seeded. "
            "If you've lost it, re-run with SEED_ADMIN_RESET_PASSWORD=true.",
            result.email,
        )
    else:
        if pw_from_env and not is_default_pw:
            pw_source = "value in SEED_ADMIN_PASSWORD (from env/.env)"
        elif is_default_pw:
            pw_source = f"built-in default '{DEFAULT_SEED_PASSWORD}' (NOT SAFE for prod)"
        else:
            pw_source = "value from settings.SEED_ADMIN_PASSWORD"
        logger.info("Login with email=%s and password=%s", result.email, pw_source)
    return 0


if __name__ == "__main__":
    sys.exit(main())
