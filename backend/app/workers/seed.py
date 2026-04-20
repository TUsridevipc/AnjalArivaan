"""Umbrella seed entrypoint — wired to ``make seed``.

Today it only seeds the bootstrap admin. Add role templates, urgency rules,
and demo data here as the product grows; keep each step idempotent.
"""
from __future__ import annotations

import sys

from app.cli.seed_admin import main as seed_admin_main


def main() -> int:
    rc = seed_admin_main()
    # Future: chain additional idempotent seeders here, short-circuiting on
    # the first non-zero return code.
    return rc


if __name__ == "__main__":
    sys.exit(main())
