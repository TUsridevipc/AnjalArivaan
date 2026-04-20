"""Unit tests for the DB-backed SecretStore (replaces HashiCorp Vault).

Covers:
- round-trip (write → read) preserves the original dict
- the ciphertext row is actually encrypted (not readable plaintext JSON)
- unknown paths return None
- write on an existing path overwrites (upsert)
- delete removes the row
- delete is idempotent for a missing path
- a different Fernet key cannot decrypt existing rows (corruption/rotation
  scenario) and raises IntegrationError
- key rotation via MultiFernet: an old key still decrypts, new key encrypts
"""
from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from cryptography.fernet import Fernet, MultiFernet
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import IntegrationError
from app.domain.models.secret import Secret
from app.integrations.vault.db import DbSecretStore


@pytest.fixture
def fernet() -> MultiFernet:
    return MultiFernet([Fernet(Fernet.generate_key())])


@pytest.fixture
def session_factory(engine):
    """A session factory bound to the in-memory test engine.

    Mirrors ``app.core.database.session_scope`` (commit-or-rollback) but
    uses the shared test engine from ``tests/conftest.py``.
    """
    TestingSession = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, future=True
    )

    @contextmanager
    def _scope():
        s: Session = TestingSession()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    return _scope


@pytest.fixture
def store(fernet, session_factory) -> DbSecretStore:
    return DbSecretStore(fernet=fernet, session_factory=session_factory)


# ----------------------------------------------------------------------------


def test_write_then_read_roundtrip(store):
    payload = {"refresh_token": "rt-abc-123", "scopes": ["gmail", "calendar"]}
    store.write("oauth/1/vc@takshashilauniv.ac.in", payload)

    got = store.read("oauth/1/vc@takshashilauniv.ac.in")

    assert got == payload


def test_read_missing_path_returns_none(store):
    assert store.read("oauth/does/not/exist") is None


def test_write_is_upsert(store):
    store.write("oauth/2/dean", {"refresh_token": "first"})
    store.write("oauth/2/dean", {"refresh_token": "second"})

    assert store.read("oauth/2/dean") == {"refresh_token": "second"}


def test_delete_removes_secret(store):
    store.write("oauth/3/x", {"refresh_token": "rt"})
    store.delete("oauth/3/x")

    assert store.read("oauth/3/x") is None


def test_delete_missing_path_is_idempotent(store):
    # Must not raise; should be a no-op.
    store.delete("oauth/never/existed")


def test_ciphertext_is_not_plaintext_json(store, session_factory):
    """Defence-in-depth: a DB dump must not reveal refresh tokens."""
    payload = {"refresh_token": "super-secret-rt"}
    store.write("oauth/9/leak-check", payload)

    with session_factory() as db:
        row = db.get(Secret, "oauth/9/leak-check")
        assert row is not None
        assert b"super-secret-rt" not in row.ciphertext
        assert b"refresh_token" not in row.ciphertext
        # Sanity: not a plaintext JSON byte-string either.
        with pytest.raises(Exception):
            json.loads(row.ciphertext.decode("utf-8", errors="ignore"))


def test_wrong_key_cannot_decrypt(session_factory):
    """Rotating the key *without* re-encrypting must fail loudly, not silently."""
    k1 = Fernet.generate_key()
    k2 = Fernet.generate_key()
    writer = DbSecretStore(
        fernet=MultiFernet([Fernet(k1)]), session_factory=session_factory
    )
    writer.write("oauth/rot/x", {"refresh_token": "rt"})

    reader = DbSecretStore(
        fernet=MultiFernet([Fernet(k2)]), session_factory=session_factory
    )

    with pytest.raises(IntegrationError) as exc:
        reader.read("oauth/rot/x")
    assert exc.value.code == "secret_decrypt_failed"


def test_key_rotation_via_multifernet(session_factory):
    """New key encrypts; old key still decrypts existing rows."""
    old = Fernet.generate_key()
    new = Fernet.generate_key()

    # Write under the old key only.
    old_store = DbSecretStore(
        fernet=MultiFernet([Fernet(old)]), session_factory=session_factory
    )
    old_store.write("oauth/rot/y", {"refresh_token": "rt-old"})

    # Rotate: new key first (used for encrypt), old key kept for decrypt.
    rotated = DbSecretStore(
        fernet=MultiFernet([Fernet(new), Fernet(old)]),
        session_factory=session_factory,
    )

    # Old row still readable.
    assert rotated.read("oauth/rot/y") == {"refresh_token": "rt-old"}

    # New writes land under the new key; readable by the rotated store.
    rotated.write("oauth/rot/z", {"refresh_token": "rt-new"})
    assert rotated.read("oauth/rot/z") == {"refresh_token": "rt-new"}


def test_misconfigured_empty_key_raises():
    """Empty SECRET_ENCRYPTION_KEY must not silently produce an insecure store."""
    from app.integrations.vault.db import _build_fernet

    with pytest.raises(IntegrationError) as exc:
        _build_fernet("")
    assert exc.value.code == "secret_store_misconfigured"


def test_misconfigured_invalid_key_raises():
    """Non-Fernet key values must fail fast with a clear message."""
    from app.integrations.vault.db import _build_fernet

    with pytest.raises(IntegrationError) as exc:
        _build_fernet("not-a-real-fernet-key")
    assert exc.value.code == "secret_store_misconfigured"
