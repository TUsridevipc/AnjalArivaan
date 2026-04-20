"""Factory for the Google People API client.

Mirrors :mod:`app.integrations.google.factory` for Gmail. Selection rule:
if ``GOOGLE_CLIENT_ID`` and ``GOOGLE_CLIENT_SECRET`` are both set, return
the real adapter; otherwise fall back to the stub so a fresh checkout has
a populated contacts page without any Google credentials.
"""
from __future__ import annotations

from app.core.config import settings
from app.integrations.google.contacts_sync import (
    GoogleContactsPort,
    RealGoogleContacts,
    StubGoogleContacts,
)

_contacts_singleton: GoogleContactsPort | None = None


def get_google_contacts() -> GoogleContactsPort:
    """Return a process-wide :class:`GoogleContactsPort`. Cached after first call."""
    global _contacts_singleton
    if _contacts_singleton is None:
        if settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET:
            _contacts_singleton = RealGoogleContacts()
        else:
            _contacts_singleton = StubGoogleContacts()
    return _contacts_singleton


def reset_google_contacts() -> None:
    """Test hook — drop the cached singleton so the next call rebuilds it."""
    global _contacts_singleton
    _contacts_singleton = None
