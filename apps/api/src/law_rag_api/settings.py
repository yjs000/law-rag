from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env.local",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    environment: Literal["development", "test", "production"] = "development"
    vercel_env: Literal["development", "preview", "production"] | None = None
    ai_mode: Literal["disabled", "mock", "live"] = "disabled"
    web_origin: str = "http://localhost:5173"
    error_log_mode: Literal["redacted", "off"] = "redacted"

    supabase_url: str | None = None
    supabase_secret_key: SecretStr | None = None
    database_url: SecretStr | None = None
    nvidia_api_key: SecretStr | None = None
    law_api_oc: SecretStr | None = None
    nvidia_rpm: int = Field(default=40, ge=1, le=40)
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_embedding_model: str = "nvidia/nemotron-3.5-embed-8b"
    nvidia_generation_model: str = "nvidia/nemotron-3-ultra-550b-a55b"

    @field_validator("web_origin")
    @classmethod
    def validate_origins(cls, value: str) -> str:
        origins = [origin.strip().rstrip("/") for origin in value.split(",")]
        for origin in origins:
            url = urlsplit(origin)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username
                or url.password
                or url.path
                or url.query
                or url.fragment
            ):
                raise ValueError("WEB_ORIGIN must contain explicit HTTP(S) origins")
        return ",".join(origins)

    @model_validator(mode="after")
    def protect_preview(self) -> "Settings":
        # Preview must stay isolated even if ENVIRONMENT says development.
        if self.vercel_env == "preview" and (
            self.ai_mode == "live"
            or self.nvidia_api_key
            or self.law_api_oc
            or self.database_url
            or self.supabase_secret_key
        ):
            raise ValueError("Preview must not receive database/model secrets or live AI mode")
        return self

    @property
    def allowed_origins(self) -> list[str]:
        return self.web_origin.split(",")


@lru_cache
def get_settings() -> Settings:
    return Settings()
