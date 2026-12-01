"""Configuração por variáveis de ambiente (ou .env)."""

from __future__ import annotations

from datetime import timedelta
from functools import cached_property
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://assessoria:assessoria@localhost:5432/assessoria"

    #: Mesmo nome que o front confere no proxy.ts (SESSION_COOKIE).
    session_cookie_name: str = "assessoria_session"
    session_ttl_hours: int = 12
    #: Em produção, o cookie só trafega por HTTPS.
    cookie_secure: bool = False

    @cached_property
    def session_ttl(self) -> timedelta:
        return timedelta(hours=self.session_ttl_hours)

    @property
    def is_production(self) -> bool:
        return self.environment == "production"
