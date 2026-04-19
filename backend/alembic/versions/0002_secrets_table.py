"""Create `secrets` table for the DB-backed SecretStore (replaces Vault).

Each row holds a Fernet-encrypted JSON blob addressed by an opaque logical
path (e.g. ``oauth/{user_id}/{google_email}``). See
``app.integrations.vault.db.DbSecretStore``.
"""
from alembic import op
import sqlalchemy as sa


revision = "0002_secrets_table"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The 0001 baseline uses ``Base.metadata.create_all``, which on a fresh DB
    # will already have created the table (because the Secret model is now
    # part of Base.metadata). Guard the create so this migration is a no-op
    # there and a real DDL on older DBs.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "secrets" in inspector.get_table_names():
        return

    op.create_table(
        "secrets",
        sa.Column("path", sa.String(length=512), primary_key=True),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "secrets" in inspector.get_table_names():
        op.drop_table("secrets")
