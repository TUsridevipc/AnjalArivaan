"""Two-way Google Contacts sync: extend `contact` + `linked_account`.

Adds the columns the People API adapter needs:

- ``contact.title``        — ``organizations[0].title`` from the Person resource
- ``contact.note``         — first ``biographies[].value``
- ``contact.google_etag``  — opaque concurrency token; required for updates
- ``contact.last_synced_at`` — per-row stamp of last successful pull/push
- ``linked_account.contacts_synced_at`` — per-account "Last synced at" for the UI
- Index on ``contact.google_resource_name`` so the sync upsert path stays fast

Idempotent: if the DB was created via ``Base.metadata.create_all`` (the dev
bootstrap path), the columns may already exist — we check before adding.
"""
from alembic import op
import sqlalchemy as sa


revision = "0003_contacts_two_way_sync"
down_revision = "0002_secrets_table"
branch_labels = None
depends_on = None


def _column_exists(bind, table: str, column: str) -> bool:
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return False
    return any(col["name"] == column for col in inspector.get_columns(table))


def _index_exists(bind, table: str, index_name: str) -> bool:
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return False
    return any(ix["name"] == index_name for ix in inspector.get_indexes(table))


def upgrade() -> None:
    bind = op.get_bind()

    # --- contact ----------------------------------------------------------
    if not _column_exists(bind, "contact", "title"):
        op.add_column("contact", sa.Column("title", sa.String(length=128), nullable=True))
    if not _column_exists(bind, "contact", "note"):
        op.add_column("contact", sa.Column("note", sa.Text(), nullable=True))
    if not _column_exists(bind, "contact", "google_etag"):
        op.add_column("contact", sa.Column("google_etag", sa.String(length=255), nullable=True))
    if not _column_exists(bind, "contact", "last_synced_at"):
        op.add_column(
            "contact",
            sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        )
    if not _index_exists(bind, "contact", "ix_contact_google_resource_name"):
        op.create_index(
            "ix_contact_google_resource_name",
            "contact",
            ["google_resource_name"],
        )

    # --- linked_account ---------------------------------------------------
    if not _column_exists(bind, "linked_account", "contacts_synced_at"):
        op.add_column(
            "linked_account",
            sa.Column("contacts_synced_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()

    if _index_exists(bind, "contact", "ix_contact_google_resource_name"):
        op.drop_index("ix_contact_google_resource_name", table_name="contact")

    for col in ("last_synced_at", "google_etag", "note", "title"):
        if _column_exists(bind, "contact", col):
            op.drop_column("contact", col)

    if _column_exists(bind, "linked_account", "contacts_synced_at"):
        op.drop_column("linked_account", "contacts_synced_at")
