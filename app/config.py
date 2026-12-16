from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/gcal_sync"

    google_client_id: str
    google_client_secret: str
    google_redirect_uri: str = "http://localhost:8000/auth/google/callback"
    google_calendar_id: str = "primary"

    # We keep Fernet key in the db, which will be used to encrypt the OAuth tokens
    token_encryption_key: str

    # Public url (ngrok/cloudflared) for push notifications on Google
    # Left empty to run with polling only.
    webhook_base_url: str = ""

    poll_interval_seconds: int = 60
    retry_interval_seconds: int = 30

    run_migrations_on_startup: bool = True
    run_background_workers: bool = True
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()