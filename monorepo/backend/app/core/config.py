"""Application settings — env-only, fail-fast. APP_ENV in {local,dev,prod}."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["local", "dev", "prod"]

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_ENV_FILES = (".env", ".env.local", str(_BACKEND_DIR / ".env"), str(_BACKEND_DIR / ".env.local"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILES, env_file_encoding="utf-8", extra="ignore", case_sensitive=True
    )

    APP_ENV: AppEnv = "local"
    API_VERSION: str = "v1"
    SECRET_KEY: str = ""
    CORS_ORIGINS: str = "http://localhost:5173"
    DATABASE_URL: str = "sqlite:///./local.db"
    WEB_BASE_URL: str = "http://localhost:5173"

    @field_validator("CORS_ORIGINS")
    @classmethod
    def _strip_origins(cls, v: str) -> str:
        return ",".join(o.strip() for o in v.split(",") if o.strip())

    @property
    def cors_origins(self) -> list[str]:
        return [o for o in self.CORS_ORIGINS.split(",") if o]

    @property
    def is_prod(self) -> bool:
        return self.APP_ENV == "prod"

    @model_validator(mode="after")
    def _validate_for_env(self) -> Settings:
        problems: list[str] = []
        if self.APP_ENV != "local" and not self.SECRET_KEY:
            problems.append("SECRET_KEY is required when APP_ENV is 'dev' or 'prod'.")
        if self.APP_ENV == "local" and not self.SECRET_KEY:
            object.__setattr__(self, "SECRET_KEY", "local-dev-only-secret-change-me")
        if not self.DATABASE_URL:
            problems.append("DATABASE_URL is required (see .env.example).")
        if not self.WEB_BASE_URL.startswith(("http://", "https://")):
            problems.append("WEB_BASE_URL must be an absolute http(s) URL.")
        if self.APP_ENV != "local" and "*" in self.cors_origins:
            problems.append("CORS_ORIGINS must not contain '*' outside local.")
        if problems:
            raise RuntimeError(
                "Invalid configuration for APP_ENV="
                f"{self.APP_ENV!r}:\n  - " + "\n  - ".join(problems)
            )
        return self


@lru_cache
def get_settings() -> Settings:
    if os.environ.get("SKIP_ENV_FILE") == "1":
        return Settings(_env_file=None)  # type: ignore[call-arg]
    return Settings()
