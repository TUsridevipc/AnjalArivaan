"""Removed: HashiCorp Vault adapter.

Replaced by :mod:`app.integrations.vault.db.DbSecretStore` which stores
Fernet-encrypted secrets in Postgres. Re-add this adapter when moving back
to Vault (or a managed KMS) — the ``SecretStore`` Protocol is unchanged, so
only ``factory.py`` needs to learn the new option.
"""
