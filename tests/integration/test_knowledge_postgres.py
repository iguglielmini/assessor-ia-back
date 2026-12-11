"""Conhecimento no Postgres de verdade, com pgvector: arquivo e trechos cifrados em repouso, versões,
e a busca por similaridade respeitando base interna, validade, desativação, versão e empresa.

Roda quando TEST_DATABASE_URL aponta para um banco descartável. Sem ela, pula.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from assessoria.config import Settings
from assessoria.modules.identity.adapters.outbound.persistence.sqlalchemy import SqlUnitOfWork
from assessoria.modules.identity.adapters.outbound.security import Argon2PasswordHasher
from assessoria.modules.knowledge.adapters.outbound.persistence.sqlalchemy import SqlKnowledgeUnitOfWork
from assessoria.modules.knowledge.application.ports import SearchQuery, StoredFile
from assessoria.modules.knowledge.domain.keywords import query_terms, terms
from assessoria.modules.knowledge.domain.models import Chunk, KnowledgeBase, ProcessingStage
from assessoria.scripts.seed import seed, seed_knowledge
from assessoria.shared.infrastructure.db import make_engine, make_session_factory
from assessoria.shared.infrastructure.privacy.crypto import AesGcmFieldCipher, HmacBlindIndex
from tests.fakes import fake_vector

from .test_postgres import TABLES, _alembic

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina TEST_DATABASE_URL para rodar contra o Postgres")

SETTINGS = Settings(_env_file=None, environment="test", database_url=URL or "postgresql+asyncpg://unused/unused")
CIPHER = AesGcmFieldCipher(SETTINGS.cipher_key)
INDEX = HmacBlindIndex(SETTINGS.index_key)
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
MODEL = "text-embedding-3-small"
EVERY_BASE = ["b_manual", "b_promo", "b_trocas", "b_interno"]


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    _alembic("downgrade", "base")
    _alembic("upgrade", "head")


@pytest.fixture
async def db() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    assert URL
    engine = make_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    factory = make_session_factory(engine)
    await seed(lambda: SqlUnitOfWork(factory), Argon2PasswordHasher())
    await seed_knowledge(lambda: SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX), NOW)
    yield engine, factory
    await engine.dispose()


async def _index_all(factory: async_sessionmaker[AsyncSession]) -> None:
    """Faz o papel do processamento: um trecho por documento, com o vetor falso do próprio texto."""
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        for document in await uow.documents.list("c_aurora"):
            stored = await uow.files.get(document.id)
            assert stored is not None
            content = stored.data.decode()
            await uow.chunks.replace(
                document.id, [Chunk(f"ch_{document.id}", document.id, 0, content, fake_vector(content), MODEL)]
            )
            await uow.documents.save(document.with_changes(stage=ProcessingStage.DONE, chunks=1))
        await uow.commit()


async def _search(factory: async_sessionmaker[AsyncSession], question: str, **kw: object) -> list[str]:
    query = SearchQuery(
        company_id=str(kw.get("company", "c_aurora")),
        base_ids=kw.get("bases", EVERY_BASE),  # type: ignore[arg-type]
        vector=fake_vector(question),
        embedding_model=str(kw.get("model", MODEL)),
        now=NOW,
        limit=5,
    )
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        return [p.document_id for p in await uow.chunks.search(query)]


async def test_arquivo_e_trechos_cifrados_em_repouso(db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]]) -> None:
    engine, factory = db
    await _index_all(factory)
    async with engine.connect() as conn:
        files = repr((await conn.execute(text("SELECT * FROM document_files"))).all())
        chunks = repr((await conn.execute(text("SELECT text_enc FROM document_chunks"))).all())
    for secret in ("Trilha Pro", "Frete grátis", "Combinado interno"):
        assert secret not in files and secret not in chunks
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        stored = await uow.files.get("d_frete")
        assert stored is not None and stored.data.startswith("Frete grátis".encode())
        assert stored.media_type == "text/plain"
        assert await uow.files.get("d_nada") is None


async def test_repositorios_e_versoes(db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]]) -> None:
    _, factory = db
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        assert [b.id for b in await uow.bases.list("c_aurora")] == EVERY_BASE
        assert await uow.bases.get("b_nada") is None
        assert len(await uow.documents.list("c_aurora")) == 6
        assert [d.id for d in await uow.documents.list("c_aurora", "b_trocas")] == ["d_trocas"]
        assert await uow.documents.last_version("b_promo", "Frete grátis Nordeste") == 1
        assert await uow.documents.last_version("b_promo", "Não existe") == 0
        assert {d.id for d in await uow.documents.unfinished()} >= {"d_frete", "d_precos"}
        await uow.bases.add(KnowledgeBase("b_nova", "c_aurora", "Nova", None, False, NOW))
        frete = await uow.documents.get("d_frete")
        assert frete is not None and frete.valid_from is None
        await uow.documents.add(frete.with_changes(id="d_frete2", version=2, valid_until=NOW + timedelta(days=1)))
        await uow.files.save("d_frete2", "c_aurora", StoredFile(b"%PDF-1.4", "application/pdf"))
        await uow.commit()
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        assert await uow.documents.last_version("b_promo", "Frete grátis Nordeste") == 2
        again = await uow.documents.get("d_frete2")
        assert again is not None and again.valid_until == NOW + timedelta(days=1)
        assert (await uow.bases.get("b_nova")) is not None


async def test_busca_por_similaridade_so_no_que_vale(db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]]) -> None:
    _, factory = db
    await _index_all(factory)
    assert (await _search(factory, "frete grátis nordeste prazo capitais"))[0] == "d_frete"
    every = await _search(factory, "desconto black friday queima inverno botas combinado interno gerente")
    assert "d_bf" not in every and "d_inverno" not in every and "d_roteiro" not in every
    assert await _search(factory, "frete nordeste", bases=["b_trocas"]) == ["d_trocas"]
    assert await _search(factory, "frete nordeste", bases=[]) == []
    assert await _search(factory, "frete nordeste", company="c_outra") == []
    assert await _search(factory, "frete nordeste", model="gemini-embedding-2") == []

    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        frete = await uow.documents.get("d_frete")
        assert frete is not None
        # Versão nova pronta: a antiga sai da busca. Desativada a nova, a antiga volta.
        await uow.documents.add(frete.with_changes(id="d_frete_v2", version=2))
        await uow.chunks.replace(
            "d_frete_v2",
            [
                Chunk(
                    "ch_v2", "d_frete_v2", 0, "Frete grátis nordeste novo", fake_vector("frete grátis nordeste"), MODEL
                )
            ],
        )
        await uow.commit()
    hits = await _search(factory, "frete grátis nordeste")
    assert "d_frete_v2" in hits and "d_frete" not in hits
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        v2 = await uow.documents.get("d_frete_v2")
        assert v2 is not None
        await uow.documents.save(v2.with_changes(active=False))
        await uow.commit()
    assert "d_frete" in await _search(factory, "frete grátis nordeste")

    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        found = await uow.chunks.search(
            SearchQuery("c_aurora", ["b_promo"], fake_vector("frete nordeste"), MODEL, NOW, 1)
        )
    assert found[0].title == "Frete grátis Nordeste" and found[0].base_name == "Promoções"
    assert found[0].text.startswith("Frete grátis") and 0 < found[0].score <= 1


async def _keywords(factory: async_sessionmaker[AsyncSession], question: str, **kw: object) -> list[str]:
    query = SearchQuery(
        company_id=str(kw.get("company", "c_aurora")),
        base_ids=kw.get("bases", EVERY_BASE),  # type: ignore[arg-type]
        vector=(),
        embedding_model="",
        now=NOW,
        limit=5,
        terms=query_terms(question),
    )
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        return [p.document_id for p in await uow.chunks.keyword_search(query)]


async def test_busca_por_palavra_chave_com_termos_em_hmac(
    db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    engine, factory = db
    await _index_all(factory)  # trechos gravados sem termos, como os de antes da busca híbrida
    assert await _keywords(factory, "frete nordeste") == []

    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        assert await uow.chunks.index_missing_terms(500) == 6
        assert await uow.chunks.index_missing_terms(500) == 0  # não indexa duas vezes
        await uow.commit()

    assert (await _keywords(factory, "Frete para o Nordeste?"))[0] == "d_frete"
    # Mesmos filtros da busca por vetor: base interna, outra empresa e bases fora do pedido não entram.
    assert "d_roteiro" not in await _keywords(factory, "combinado interno gerente")
    assert await _keywords(factory, "frete nordeste", company="c_outra") == []
    assert await _keywords(factory, "frete nordeste", bases=["b_trocas"]) == []
    assert await _keywords(factory, "de que para") == []

    async with engine.connect() as conn:
        stored = {row[0] for row in (await conn.execute(text("SELECT term FROM document_chunk_terms"))).all()}
    assert stored and not stored & {"frete", "nordeste", "trilha", "interno"}  # só HMAC, nunca a palavra

    # Gravar de novo um documento com termos troca os termos junto com os trechos.
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        content = "Modelo TR-42 em promoção"
        chunk = Chunk("ch_tr42", "d_frete", 0, content, fake_vector(content), MODEL, terms(content))
        await uow.chunks.replace("d_frete", [chunk])
        await uow.commit()
    assert (await _keywords(factory, "tem o TR-42?"))[0] == "d_frete"  # o código inteiro pesa mais que o "42" solto
    assert "d_frete" not in await _keywords(factory, "frete nordeste")


async def test_amostra_do_comeco_dos_documentos(db: tuple[AsyncEngine, async_sessionmaker[AsyncSession]]) -> None:
    _, factory = db
    await _index_all(factory)
    async with SqlKnowledgeUnitOfWork(factory, CIPHER, INDEX) as uow:
        sample = await uow.chunks.sample("c_aurora", EVERY_BASE, NOW, 10)
        assert {p.document_id for p in sample} == {
            "d_precos",
            "d_frete",
            "d_trocas",
        }  # nunca interna, vencida ou agendada
        assert all(p.text and p.title for p in sample)
        assert await uow.chunks.sample("c_aurora", [], NOW, 10) == []
        assert len(await uow.chunks.sample("c_aurora", EVERY_BASE, NOW, 1)) == 1
