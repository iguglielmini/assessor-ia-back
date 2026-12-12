"""Persistência de IA com SQLAlchemy. A chave do provedor é cifrada e decifrada aqui, na borda."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from types import TracebackType
from typing import Self

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assessoria.modules.ai.domain.models import (
    Budget,
    ExchangeRate,
    LlmUsage,
    OnLimit,
    ProviderId,
    ProviderKey,
    StageConfig,
)
from assessoria.shared.domain.llm import Stage
from assessoria.shared.domain.privacy import FieldCipher

from .tables import AiBudgetRow, AiProviderKeyRow, AiStageRow, ExchangeRateRow, LlmUsageRow


def _key_context(company_id: str, provider: ProviderId) -> str:
    return f"ai_provider_keys.key:{company_id}:{provider.value}"


class SqlProviderKeyRepository:
    def __init__(self, db: AsyncSession, cipher: FieldCipher) -> None:
        self._db = db
        self._cipher = cipher

    async def list(self, company_id: str) -> Sequence[ProviderKey]:
        rows = await self._db.scalars(select(AiProviderKeyRow).where(AiProviderKeyRow.company_id == company_id))
        result = []
        for row in rows:
            provider = ProviderId(row.provider)
            key = self._cipher.decrypt(row.key_enc, context=_key_context(company_id, provider))
            result.append(ProviderKey(company_id, provider, key, row.checked_at))
        return result

    async def save(self, key: ProviderKey) -> None:
        values = {
            "company_id": key.company_id,
            "provider": key.provider.value,
            "key_enc": self._cipher.encrypt(key.key, context=_key_context(key.company_id, key.provider)),
            "checked_at": key.checked_at,
        }
        stmt = insert(AiProviderKeyRow).values(**values)
        await self._db.execute(
            stmt.on_conflict_do_update(
                index_elements=["company_id", "provider"],
                set_={"key_enc": stmt.excluded.key_enc, "checked_at": stmt.excluded.checked_at},
            )
        )

    async def delete(self, company_id: str, provider: ProviderId) -> None:
        await self._db.execute(
            delete(AiProviderKeyRow).where(
                AiProviderKeyRow.company_id == company_id, AiProviderKeyRow.provider == provider.value
            )
        )


class SqlStageRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def list(self, company_id: str) -> Sequence[StageConfig]:
        rows = await self._db.scalars(select(AiStageRow).where(AiStageRow.company_id == company_id))
        return [StageConfig(r.company_id, Stage(r.stage), r.model_id, r.fallback_model_id) for r in rows]

    async def save(self, config: StageConfig) -> None:
        stmt = insert(AiStageRow).values(
            company_id=config.company_id,
            stage=config.stage.value,
            model_id=config.model_id,
            fallback_model_id=config.fallback_model_id,
        )
        await self._db.execute(
            stmt.on_conflict_do_update(
                index_elements=["company_id", "stage"],
                set_={"model_id": stmt.excluded.model_id, "fallback_model_id": stmt.excluded.fallback_model_id},
            )
        )


class SqlBudgetRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get(self, company_id: str) -> Budget | None:
        row = await self._db.get(AiBudgetRow, company_id, populate_existing=True)
        return Budget(row.company_id, row.monthly_limit, OnLimit(row.on_limit)) if row else None

    async def save(self, budget: Budget) -> None:
        stmt = insert(AiBudgetRow).values(
            company_id=budget.company_id, monthly_limit=budget.monthly_limit, on_limit=budget.on_limit.value
        )
        await self._db.execute(
            stmt.on_conflict_do_update(
                index_elements=["company_id"],
                set_={"monthly_limit": stmt.excluded.monthly_limit, "on_limit": stmt.excluded.on_limit},
            )
        )


class SqlExchangeRateRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def latest(self, on_or_before: date) -> ExchangeRate | None:
        row = await self._db.scalar(
            select(ExchangeRateRow)
            .where(ExchangeRateRow.day <= on_or_before)
            .order_by(ExchangeRateRow.day.desc())
            .limit(1)
        )
        return ExchangeRate(row.day, row.usd_brl, row.source) if row else None

    async def save(self, rate: ExchangeRate) -> None:
        stmt = insert(ExchangeRateRow).values(day=rate.day, usd_brl=rate.usd_brl, source=rate.source)
        await self._db.execute(
            stmt.on_conflict_do_update(
                index_elements=["day"], set_={"usd_brl": stmt.excluded.usd_brl, "source": stmt.excluded.source}
            )
        )


class SqlUsageRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def add(self, usage: LlmUsage) -> None:
        self._db.add(
            LlmUsageRow(
                id=usage.id,
                company_id=usage.company_id,
                conversation_id=usage.conversation_id,
                run_id=usage.run_id,
                agent_id=usage.agent_id,
                stage=usage.stage.value,
                provider=usage.provider.value,
                region=usage.region,
                model_id=usage.model_id,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=usage.latency_ms,
                is_fallback=usage.is_fallback,
                error=usage.error,
                cost_brl=usage.cost_brl,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                cache_savings_brl=usage.cache_savings_brl,
                audio_seconds=usage.audio_seconds,
                prompt=usage.prompt,
                price_version=usage.price_version,
                usd_brl=usage.usd_brl,
                created_at=usage.created_at,
            )
        )

    async def between(self, company_id: str, start: datetime, end: datetime) -> Sequence[LlmUsage]:
        rows = await self._db.scalars(
            select(LlmUsageRow)
            .where(LlmUsageRow.company_id == company_id, LlmUsageRow.created_at >= start, LlmUsageRow.created_at < end)
            .order_by(LlmUsageRow.created_at)
        )
        return [_usage(r) for r in rows]

    async def spent_since(self, company_id: str, start: datetime) -> Decimal:
        total = await self._db.scalar(
            select(func.coalesce(func.sum(LlmUsageRow.cost_brl), 0)).where(
                LlmUsageRow.company_id == company_id, LlmUsageRow.created_at >= start
            )
        )
        return Decimal(total or 0)


def _usage(r: LlmUsageRow) -> LlmUsage:
    return LlmUsage(
        id=r.id,
        company_id=r.company_id,
        stage=Stage(r.stage),
        provider=ProviderId(r.provider),
        model_id=r.model_id,
        input_tokens=r.input_tokens,
        output_tokens=r.output_tokens,
        latency_ms=r.latency_ms,
        is_fallback=r.is_fallback,
        cost_brl=r.cost_brl,
        price_version=r.price_version,
        usd_brl=r.usd_brl,
        created_at=r.created_at,
        conversation_id=r.conversation_id,
        run_id=r.run_id,
        agent_id=r.agent_id,
        region=r.region,
        error=r.error,
        cache_read_tokens=r.cache_read_tokens,
        cache_write_tokens=r.cache_write_tokens,
        cache_savings_brl=r.cache_savings_brl,
        audio_seconds=r.audio_seconds,
        prompt=r.prompt,
    )


class SqlAiUnitOfWork:
    keys: SqlProviderKeyRepository
    stages: SqlStageRepository
    budgets: SqlBudgetRepository
    usage: SqlUsageRepository
    rates: SqlExchangeRateRepository

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], cipher: FieldCipher) -> None:
        self._factory = session_factory
        self._cipher = cipher

    async def __aenter__(self) -> Self:
        self._db = self._factory()
        self.keys = SqlProviderKeyRepository(self._db, self._cipher)
        self.stages = SqlStageRepository(self._db)
        self.budgets = SqlBudgetRepository(self._db)
        self.usage = SqlUsageRepository(self._db)
        self.rates = SqlExchangeRateRepository(self._db)
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._db.rollback()
        await self._db.close()

    async def commit(self) -> None:
        await self._db.commit()
