"""Configuração da aplicação, lida apenas de variáveis de ambiente."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
META_MAX_FILE_MB = 300


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_secret_key: SecretStr = Field(min_length=32)
    app_base_url: str = "http://localhost:8000"
    app_timezone: str = "America/Bahia"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    database_url: SecretStr

    instagram_app_id: str | None = None
    instagram_app_secret: SecretStr | None = None
    instagram_access_token: SecretStr | None = None
    instagram_user_id: str | None = None
    instagram_api_version: str = Field(default="v27.0", pattern=r"^v\d+\.\d+$")
    instagram_timeout_seconds: float = Field(default=30, gt=0, le=60)
    instagram_poll_initial_seconds: int = Field(default=60, ge=5)
    instagram_poll_max_seconds: int = Field(default=300, ge=5)
    instagram_processing_timeout_seconds: int = Field(default=1800, ge=60)
    token_encryption_key: SecretStr | None = None

    storage_type: Literal["local", "s3"] = "local"
    storage_path: Path = Path("./storage")
    s3_endpoint: str | None = None
    s3_bucket: str | None = None
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    s3_region: str | None = None
    media_url_ttl_seconds: int = Field(default=21600, ge=3600, le=86400)

    scheduler_interval_seconds: int = Field(default=30, ge=5, le=3600)
    # Precisa superar com folga a soma dos timeouts HTTP de um passo.
    scheduler_lease_seconds: int = Field(default=600, ge=300)
    publish_max_attempts: int = Field(default=3, ge=1, le=10)

    upload_max_size_mb: int = Field(default=META_MAX_FILE_MB, ge=1, le=META_MAX_FILE_MB)

    @field_validator("app_timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception as exc:
            raise ValueError(f"Fuso horário desconhecido: {value}") from exc
        return value

    @field_validator("app_base_url")
    @classmethod
    def _valid_base_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("APP_BASE_URL precisa ser uma URL http(s) completa")
        return value.rstrip("/")

    @field_validator("token_encryption_key")
    @classmethod
    def _valid_fernet(cls, value: SecretStr | None) -> SecretStr | None:
        if value:
            for key in value.get_secret_value().split(","):
                try:
                    Fernet(key.strip())
                except ValueError as exc:
                    raise ValueError("TOKEN_ENCRYPTION_KEY precisa ser uma chave Fernet") from exc
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "Settings":
        if self.storage_type == "s3" and not self.s3_bucket:
            raise ValueError("S3_BUCKET é obrigatório quando STORAGE_TYPE=s3")
        if self.is_production:
            if not self.app_base_url.startswith("https://"):
                raise ValueError("APP_BASE_URL precisa ser https:// em produção")
            if not self.token_encryption_key:
                raise ValueError("TOKEN_ENCRYPTION_KEY é obrigatória em produção")
        if not self.storage_path.is_absolute():
            self.storage_path = (BASE_DIR / self.storage_path).resolve()
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def oauth_redirect_uri(self) -> str:
        return f"{self.app_base_url}/instagram/callback"

    @property
    def oauth_configured(self) -> bool:
        return bool(self.instagram_app_id and self.instagram_app_secret and self.token_encryption_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
