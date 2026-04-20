"""Tests for the idempotent admin-seeding CLI (``app.cli.seed_admin``).

Contract
--------
- A fresh environment gets a new super-admin with hashed password and
  MFA disabled so the first login works end-to-end.
- Re-running is safe: existing users are *promoted* (super-admin flag set,
  profile fields filled if missing) without changing the password.
- Opt-in password reset (``reset_password=True``) overrides the existing
  hash. Without it, the stored hash is untouched.
- Password policy matches SignupRequest (min 12 chars).
- The returned ``SeedResult`` distinguishes "created" vs "promoted" vs
  "noop" so the CLI can print actionable output.
"""
from __future__ import annotations

import pytest

from app.cli.seed_admin import SeedAdminSpec, SeedOutcome, seed_admin
from app.core.security import hash_password, verify_password
from app.domain.models.user import AppUser


@pytest.fixture
def spec() -> SeedAdminSpec:
    return SeedAdminSpec(
        email="admin@takshashilauniv.ac.in",
        password="CorrectHorseBatteryStaple!",
        full_name="System Administrator",
        designation="Super Admin",
        reset_password=False,
    )


# -- Fresh environment -------------------------------------------------------


def test_creates_super_admin_when_missing(db, spec):
    result = seed_admin(db, spec)

    assert result.outcome is SeedOutcome.CREATED
    user = db.query(AppUser).filter_by(email=spec.email).one()
    assert user.is_super_admin is True
    assert user.mfa_enabled is False
    assert user.full_name == spec.full_name
    assert user.designation == spec.designation
    assert verify_password(spec.password, user.password_hash)


def test_created_user_can_login_via_auth_service(db, spec):
    """End-to-end: the seeded user's hash must verify through the real
    login path (guards against passlib version / scheme drift)."""
    from app.domain.schemas.auth import LoginRequest
    from app.repositories.user import AppUserRepository
    from app.services.auth_service import AuthService

    seed_admin(db, spec)

    svc = AuthService(AppUserRepository(db))
    tokens = svc.login(LoginRequest(email=spec.email, password=spec.password))
    assert tokens.access_token
    assert tokens.refresh_token


def test_lowercases_email_on_create(db, spec):
    upper = spec.model_copy(update={"email": "Admin@Takshashilauniv.AC.IN"})
    result = seed_admin(db, upper)

    assert result.outcome is SeedOutcome.CREATED
    user = db.query(AppUser).filter_by(email="admin@takshashilauniv.ac.in").one()
    # And a lowercase login works:
    from app.repositories.user import AppUserRepository

    assert AppUserRepository(db).get_by_email("admin@takshashilauniv.ac.in") is user


# -- Idempotence -------------------------------------------------------------


def test_rerun_on_existing_super_admin_is_noop(db, spec):
    seed_admin(db, spec)
    original = db.query(AppUser).filter_by(email=spec.email).one()
    original_hash = original.password_hash

    result = seed_admin(db, spec)

    assert result.outcome is SeedOutcome.NOOP
    db.refresh(original)
    assert original.password_hash == original_hash  # untouched
    assert original.is_super_admin is True


def test_promotes_existing_regular_user(db, spec):
    # A regular user already exists with the seed email.
    existing = AppUser(
        email=spec.email,
        password_hash=hash_password("some-other-password-12chars"),
        full_name=None,
        is_super_admin=False,
        is_dept_admin=False,
        mfa_enabled=False,
    )
    db.add(existing)
    db.commit()
    original_hash = existing.password_hash

    result = seed_admin(db, spec)

    assert result.outcome is SeedOutcome.PROMOTED
    db.refresh(existing)
    assert existing.is_super_admin is True
    # Password NOT reset by default:
    assert existing.password_hash == original_hash
    # Missing profile fields ARE filled in:
    assert existing.full_name == spec.full_name
    assert existing.designation == spec.designation


def test_does_not_overwrite_existing_profile_fields(db, spec):
    existing = AppUser(
        email=spec.email,
        password_hash=hash_password("some-other-password-12chars"),
        full_name="Already Set Name",
        designation="Already Set Designation",
        is_super_admin=False,
    )
    db.add(existing)
    db.commit()

    seed_admin(db, spec)

    db.refresh(existing)
    assert existing.full_name == "Already Set Name"
    assert existing.designation == "Already Set Designation"


# -- Password reset (opt-in) -------------------------------------------------


def test_reset_password_replaces_hash(db, spec):
    seed_admin(db, spec)
    original = db.query(AppUser).filter_by(email=spec.email).one()
    original_hash = original.password_hash

    new_spec = spec.model_copy(
        update={"password": "BrandNewPasswordForRotation!", "reset_password": True}
    )
    result = seed_admin(db, new_spec)

    assert result.outcome is SeedOutcome.PASSWORD_RESET
    db.refresh(original)
    assert original.password_hash != original_hash
    assert verify_password("BrandNewPasswordForRotation!", original.password_hash)


def test_reset_password_on_missing_user_still_creates(db, spec):
    """reset_password=True is a promote/reset flag, not a precondition.
    If the user doesn't exist yet, CREATE wins (password is fresh anyway)."""
    spec_with_reset = spec.model_copy(update={"reset_password": True})

    result = seed_admin(db, spec_with_reset)

    assert result.outcome is SeedOutcome.CREATED


# -- Validation --------------------------------------------------------------


def test_password_too_short_rejected():
    with pytest.raises(ValueError):
        SeedAdminSpec(
            email="a@b.co",
            password="short",  # < 12 chars
            full_name="x",
            designation="y",
        )


def test_invalid_email_rejected():
    with pytest.raises(ValueError):
        SeedAdminSpec(
            email="not-an-email",
            password="CorrectHorseBatteryStaple!",
            full_name="x",
            designation="y",
        )
