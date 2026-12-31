"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite:///./data/config.db"
    # Optional Cloud SQL Postgres parameters (used when CLOUDSQL_INSTANCE_CONNECTION_NAME is set)
    cloudsql_instance_connection_name: str | None = None
    db_name: str = "video_config"
    db_user: str = "video_app"
    db_password: str | None = None

    internal_service_api_key: str = "dev-internal-key"
    inference_backend_url: str = "http://localhost:8000"
    seed_demo_data: bool = True

    appliance_timeout_sec: int = 30
    notification_cooldown_sec: int = 300

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_pass: str | None = None
    smtp_from: str = "alerts@video-detectors.local"
    smtp_use_tls: bool = True

    cors_origins: str = "*"
    port: int = 8001

    @field_validator(
        "smtp_host",
        "smtp_user",
        "smtp_pass",
        "cloudsql_instance_connection_name",
        "db_password",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: str | None) -> str | None:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @property
    def resolved_database_url(self) -> str | URL:
        """Returns Cloud SQL Postgres Unix-socket URL when configured, else database_url."""
        if self.cloudsql_instance_connection_name and self.database_url.startswith("sqlite"):
            return URL.create(
                drivername="postgresql+psycopg",
                username=self.db_user,
                password=self.db_password,
                database=self.db_name,
                query={"host": f"/cloudsql/{self.cloudsql_instance_connection_name}"},
            )
        return self.database_url

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [origin.strip() for origin in raw.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
