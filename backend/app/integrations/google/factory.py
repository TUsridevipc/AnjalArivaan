"""Factory for Google integration clients.

Selection rule: if ``GOOGLE_CLIENT_ID`` and ``GOOGLE_CLIENT_SECRET`` are
both set, return the real adapters; otherwise fall back to the stubs. This
lets a fresh checkout run end-to-end against the seeded demo data without
any Google credentials, while production picks up the real clients as soon
as the operator fills in ``.env``.
"""
from __future__ import annotations

from app.core.config import settings
from app.integrations.google.gmail_sync import (
    GmailSyncPort,
    RealGmailSync,
    StubGmailSync,
)

_gmail_sync_singleton: GmailSyncPort | None = None


def get_gmail_sync() -> GmailSyncPort:
    """Return a process-wide :class:`GmailSyncPort`. Cached after first call."""
    global _gmail_sync_singleton
    if _gmail_sync_singleton is None:
        if settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET:
            _gmail_sync_singleton = RealGmailSync()
        else:
            _gmail_sync_singleton = StubGmailSync()
    return _gmail_sync_singleton


def reset_gmail_sync() -> None:
    """Test hook — drop the cached singleton so the next call rebuilds it."""
    global _gmail_sync_singleton
    _gmail_sync_singleton = None
