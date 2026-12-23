from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Settings come from environment variables or the .env file."""

    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", extra="ignore")

    database_url: str

    # Runs the 06:00 and 07:00 jobs inside the backend. Off in tests.
    scheduler_enabled: bool = True

    # Email (SMTP). Without a host, messages are kept in the outbox only.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "no-reply@expiry-system.local"
    smtp_tls: bool = True

    # SMS gateway: a JSON POST of {to, message, sender} with a bearer key.
    sms_api_url: str | None = None
    sms_api_key: str | None = None
    sms_sender: str = "EXPIRY"

    # Backups (FR-96, NFR-12).
    backup_dir: Path = BACKEND_DIR / "backups"
    backup_keep_days: int = 30
    pg_bin_dir: Path | None = None  # folder holding pg_dump, if not on PATH


settings = Settings()
