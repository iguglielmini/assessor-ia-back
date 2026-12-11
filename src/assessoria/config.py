"""Configuração por variáveis de ambiente (ou .env)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal
from functools import cached_property
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .shared.infrastructure.privacy.crypto import decode_key


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://assessoria:assessoria@localhost:5432/assessoria"
    #: Só para o Alembic: o usuário dono das tabelas. A API usa `database_url`, um usuário sem
    #: CREATE, DROP nem ALTER (docs/ARCHITECTURE.md, "Usuários do banco"). Sem a variável, as
    #: migrações usam `database_url`, como antes.
    migration_database_url: str | None = None

    #: Mesmo nome que o front confere no proxy.ts (SESSION_COOKIE).
    session_cookie_name: str = "assessoria_session"
    session_ttl_hours: int = 12
    #: Em produção, o cookie só trafega por HTTPS.
    cookie_secure: bool = False

    #: Chaves de privacidade (base64, 32 bytes), separadas: vazar uma não abre a outra.
    #: Fora de produção, sem a variável, usa uma chave fixa de desenvolvimento.
    field_cipher_key: SecretStr | None = None
    blind_index_key: SecretStr | None = None

    #: Limite de tentativas de login (senha errada). Por e-mail: `login_email_max_failures` erros em
    #: `login_window_minutes` bloqueiam por 1 minuto, dobrando a cada erro a mais até 15. Por IP: um teto
    #: maior, contra quem testa muitos e-mails do mesmo endereço. 0 desliga a regra.
    #: O IP só é o do visitante se o uvicorn confiar no proxy na frente dele (FORWARDED_ALLOW_IPS);
    #: sem isso, todos os logins parecem vir do mesmo endereço (o do Next) e dividem a mesma contagem.
    login_email_max_failures: int = 5
    login_ip_max_failures: int = 30
    login_window_minutes: int = 15

    #: Chat do site (widget): validade do token do visitante e limite de requisições por minuto.
    widget_session_ttl_days: int = 30
    widget_rate_limit_per_minute: int = 30

    #: Cotação de reserva, usada só enquanto não houver nenhuma PTAX guardada (a do dia vem do Banco
    #: Central, em `exchange_rates`). Cada linha de `llm_usage` guarda a cotação usada.
    usd_brl_rate: Decimal = Decimal("5.50")
    #: Endereço público desta API (os webhooks do Twilio e do Telegram apontam para cá).
    public_api_url: str = "http://localhost:8000"

    #: Tempo máximo de cada chamada de modelo antes de tentar o modelo reserva.
    llm_timeout_seconds: float = 25.0
    #: Lê as mensagens do Telegram em segundo plano (`getUpdates`). Desligado nos testes.
    telegram_polling: bool = True

    #: Langfuse hospedado por nós (decisão 0015): linha do tempo e custo de cada atendimento, só com
    #: metadados. Sem as três variáveis, nada é enviado.
    langfuse_host: str | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_host and self.langfuse_public_key and self.langfuse_secret_key)

    @model_validator(mode="after")
    def _production_needs_keys(self) -> Settings:
        if self.is_production:
            missing = [name for name in ("field_cipher_key", "blind_index_key") if getattr(self, name) is None]
            if missing:
                raise ValueError(f"defina {', '.join(m.upper() for m in missing)} em produção")
            if self.field_cipher_key == self.blind_index_key:
                raise ValueError("FIELD_CIPHER_KEY e BLIND_INDEX_KEY precisam ser diferentes")
        return self

    @cached_property
    def session_ttl(self) -> timedelta:
        return timedelta(hours=self.session_ttl_hours)

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @cached_property
    def cipher_key(self) -> bytes:
        return _key(self.field_cipher_key, "assessoria-dev-field-cipher")

    @cached_property
    def index_key(self) -> bytes:
        return _key(self.blind_index_key, "assessoria-dev-blind-index")


def _key(value: SecretStr | None, dev_seed: str) -> bytes:
    if value is None:
        return hashlib.sha256(dev_seed.encode()).digest()
    return decode_key(value.get_secret_value())
