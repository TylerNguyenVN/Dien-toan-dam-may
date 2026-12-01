import os
from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Detect Vercel Serverless environment (filesystem is read-only except /tmp)
IS_VERCEL = bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))

if IS_VERCEL:
    DEFAULT_DB_URL = "sqlite:////tmp/analytics.db"
    DEFAULT_STORAGE_DIR = Path("/tmp") / "uploads"
else:
    DEFAULT_DB_URL = f"sqlite:///{BASE_DIR / 'data' / 'analytics.db'}"
    DEFAULT_STORAGE_DIR = BASE_DIR / "data" / "uploads"


class Settings(BaseSettings):
    PROJECT_NAME: str = "CSV Analytics Dashboard API"
    VERSION: str = "2.0.0"
    SCHEMA_VERSION: str = "1.0.0"

    ENVIRONMENT: str = "local"  # local | azure

    # Database URL: default SQLite locally, or Azure PostgreSQL connection string
    DATABASE_URL: str = os.getenv("DATABASE_URL", DEFAULT_DB_URL)

    # Storage backend configuration
    STORAGE_BACKEND: str = "auto"  # auto | local | azure_blob
    STORAGE_DIR: Path = DEFAULT_STORAGE_DIR
    AZURE_STORAGE_CONNECTION_STRING: Optional[str] = None
    AZURE_STORAGE_ACCOUNT_URL: Optional[str] = None
    AZURE_STORAGE_CONTAINER: str = "csv-data"

    # Durable queue backend configuration
    QUEUE_BACKEND: str = "auto"  # auto | local | azure_servicebus
    AZURE_SERVICEBUS_CONNECTION_STRING: Optional[str] = None
    AZURE_SERVICEBUS_FQDN: Optional[str] = None
    AZURE_SERVICEBUS_QUEUE_NAME: str = "csv-ingestion-jobs"

    # Authentication & OIDC configuration
    OWNER_API_TOKEN: str = "owner-token-2026"
    ANALYST_API_TOKEN: str = "analyst-token-2026"
    OIDC_JWKS_URL: Optional[str] = None
    OIDC_ISSUER: Optional[str] = None
    OIDC_AUDIENCE: Optional[str] = None

    # Worker & Outbox Relay settings
    WORKER_HEALTH_PORT: int = 8081
    OUTBOX_RELAY_INTERVAL_SEC: int = 10

    # Chunk size for streaming ingestion
    CHUNK_SIZE: int = 5000

    # CORS origins
    CORS_ORIGINS: list[str] = ["*"]

    model_config = {"env_file": ".env", "extra": "ignore"}

    @property
    def effective_storage_backend(self) -> str:
        if self.STORAGE_BACKEND == "azure_blob":
            return "azure_blob"
        if self.STORAGE_BACKEND == "auto" and (
            self.AZURE_STORAGE_CONNECTION_STRING or self.AZURE_STORAGE_ACCOUNT_URL
        ):
            return "azure_blob"
        return "local"

    @property
    def effective_queue_backend(self) -> str:
        if self.QUEUE_BACKEND == "azure_servicebus":
            return "azure_servicebus"
        if self.QUEUE_BACKEND == "auto" and (
            self.AZURE_SERVICEBUS_CONNECTION_STRING or self.AZURE_SERVICEBUS_FQDN
        ):
            return "azure_servicebus"
        return "local"


settings = Settings()

try:
    settings.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass
