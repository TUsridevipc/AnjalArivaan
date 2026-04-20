"""Centralized application settings (12-factor, env-driven)."""
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve `.env` in a location-independent way so ``python -m app.cli.seed_admin``
# finds the same config whether invoked from the repo root (Makefile targets),
# from ``backend/`` (IDE runs), or from inside the container (cwd=/app).
# Search order: ``backend/.env`` → ``<repo root>/.env`` → plain ``.env`` (cwd).
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_DIR.parent
_ENV_CANDIDATES = (
    _BACKEND_DIR / ".env",
    _REPO_ROOT / ".env",
    Path(".env"),
)


class Settings(BaseSettings):
    """Environment-driven configuration.

    All secrets must come from the environment. OAuth refresh tokens (and any
    future per-account secrets) are stored encrypted-at-rest in the DB via the
    `SecretStore` Protocol; the symmetric key comes from `SECRET_ENCRYPTION_KEY`.
    Never commit real values to git.
    """

    model_config = SettingsConfigDict(
        # Pydantic reads each candidate in order; later files override earlier
        # ones, so a backend-local `.env` still wins over the repo-root one if
        # both exist (useful for per-developer overrides).
        env_file=tuple(str(p) for p in _ENV_CANDIDATES),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- App ---
    APP_NAME: str = "AnjalArivaan"
    APP_ENV: Literal["dev", "test", "staging", "prod"] = "dev"
    APP_VERSION: str = "1.0.0"
    API_V1_PREFIX: str = "/api/v1"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"

    # --- Security ---
    SECRET_KEY: str = Field(default="dev-change-me-in-prod-very-long-random-string")
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Fernet key (url-safe base64-encoded 32 bytes) used to encrypt per-account
    # secrets (OAuth refresh tokens etc.) at rest in the `secrets` table.
    # Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    # The dev default is a valid, well-known key so tests and local runs work
    # without configuration — OVERRIDE IN STAGING/PROD.
    SECRET_ENCRYPTION_KEY: str = "NKQx3P6XgodBKN1-DrHvJiF_mpu-PWJW9Eu8BHCi8us="

    # MFA — global kill-switch. When False, MFA setup/verify are disabled and
    # login does NOT require a TOTP code even for users with mfa_enabled=True.
    MFA_ENABLED: bool = True
    MFA_ISSUER: str = "AnjalArivaan-Takshashila"

    # --- Database ---
    DATABASE_URL: str = "postgresql+psycopg2://anjal:anjal@localhost:5432/anjalarivaan"
    DATABASE_ECHO: bool = False

    # --- Redis / Celery ---
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    # --- Object storage (MinIO / S3) ---
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET_ATTACHMENTS: str = "attachments"
    MINIO_SECURE: bool = False

    # --- Google Workspace ---
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_OAUTH_REDIRECT_URI: str = "http://localhost:8000/api/v1/accounts/oauth/callback"
    GOOGLE_WORKSPACE_ALLOWED_DOMAIN: str = "takshashilauniv.ac.in"
    GOOGLE_PUBSUB_TOPIC: str = "projects/takshashila/topics/gmail-push"

    # --- WhatsApp BSP ---
    WHATSAPP_BSP: Literal["gupshup", "interakt", "karix", "twilio", "stub"] = "stub"
    WHATSAPP_API_BASE: str = ""
    WHATSAPP_API_KEY: str = ""

    # --- AI / LLM ---
    LLM_PROVIDER: Literal["vllm", "ollama", "stub"] = "stub"
    LLM_BASE_URL: str = "http://localhost:8080"
    LLM_MODEL: str = "mistral-small-3"
    LLM_MAX_TOKENS: int = 1024

    # --- Vector store / Search ---
    QDRANT_URL: str = "http://localhost:6333"
    OPENSEARCH_URL: str = "http://localhost:9200"
    EMBEDDING_MODEL: str = "BAAI/bge-m3"

    # --- Secret store ---
    # Pluggable backend for per-account secrets (OAuth refresh tokens etc.).
    # `db`     — encrypted-at-rest in the `secrets` Postgres table (default).
    # `memory` — process-local dict; tests only.
    SECRET_STORE_PROVIDER: Literal["db", "memory"] = "db"

    # --- Bootstrap admin (seed) ---
    # Consumed by `python -m app.cli.seed_admin` (or `make seed-admin`) to
    # ensure a super-admin exists on a fresh environment. The command is
    # idempotent: re-running promotes an existing user to super-admin but
    # does not change the password unless SEED_ADMIN_RESET_PASSWORD=true.
    SEED_ADMIN_EMAIL: str = "admin@takshashilauniv.ac.in"
    SEED_ADMIN_PASSWORD: str = "ChangeMeOnFirstLogin!"
    SEED_ADMIN_FULL_NAME: str = "System Administrator"
    SEED_ADMIN_DESIGNATION: str = "Super Admin"
    SEED_ADMIN_RESET_PASSWORD: bool = False

    # --- CORS ---
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "https://anjalarivaan.takshashilauniv.ac.in",
    ]

    # --- Frontend base URL (used for OAuth callback redirects) ---
    # Empty = fall back to the first CORS origin. Override in prod when the
    # frontend lives on a different host than the API.
    FRONTEND_BASE_URL: str = ""

    # --- Compliance ---
    DPDP_DATA_RESIDENCY: Literal["IN"] = "IN"
    AUDIT_WORM_BUCKET: str = "audit-worm"


@lru_cache()
def get_settings() -> Settings:
    """Cached settings accessor (always use this; never instantiate Settings directly)."""
    return Settings()


settings = get_settings()
