from pydantic_settings import BaseSettings
from dotenv import load_dotenv

load_dotenv()


class Settings(BaseSettings):
    # ── Synapse DB ─────────────────────────────────────────────────
    db_server:   str = ""
    db_database: str = ""
    db_username: str = ""
    db_password: str = ""
    db_driver:   str = "ODBC Driver 18 for SQL Server"

    # ── App ────────────────────────────────────────────────────────
    app_host:          str = "127.0.0.1"
    app_port:          int = 8000
    cache_ttl_minutes: int = 60

    # ── Analytics DB (shipbobanalytics) — separate from Synapse ───
    analytics_server:   str = "shipbobanalytics.database.windows.net"
    analytics_database: str = ""
    analytics_username: str = ""
    analytics_password: str = ""

    # ── SMTP (alert emails) ───────────────────────────────────────
    smtp_host: str = "localhost"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_pass: str = ""
    smtp_from: str = ""

    # ── Alert recipients (comma-separated in .env) ────────────────
    # Example in .env:  ALERT_RECIPIENTS=alice@example.com,bob@example.com
    alert_recipients: str = ""

    @property
    def alert_recipients_list(self) -> list[str]:
        """Parse comma-separated ALERT_RECIPIENTS into a clean list."""
        return [r.strip() for r in self.alert_recipients.split(",") if r.strip()]


settings = Settings()