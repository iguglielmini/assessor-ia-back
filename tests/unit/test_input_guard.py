"""Texto que o Postgres não guarda (caractere nulo, surrogate solto) vira 422, nunca 500.

Três barreiras: o `CamelModel` (corpo JSON), a guarda do endereço (caminho e query) e a rede no
tratador de erros (formulário e o que mais chegar ao banco ou à cifra). O SQL injection de verdade
contra o Postgres fica em `tests/security`.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from pydantic import Field, ValidationError
from sqlalchemy.exc import DBAPIError, StatementError

from assessoria.shared.infrastructure.db import make_engine
from assessoria.shared.infrastructure.http.errors import install_error_handlers
from assessoria.shared.infrastructure.http.guard import UnstorableUrlGuard
from assessoria.shared.infrastructure.http.schemas import UNSTORABLE_TEXT, CamelModel, has_unstorable


class _NoteIn(CamelModel):
    text: str
    tags: list[str] = Field(default_factory=list)
    extra_info: dict[str, str] = Field(default_factory=dict)


class _PgError(Exception):
    """Como o asyncpg: o código SQLSTATE no atributo `sqlstate`."""

    def __init__(self, sqlstate: str) -> None:
        super().__init__("erro do banco")
        self.sqlstate = sqlstate


def _app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/notes/{note_id}")
    async def save(note_id: str, body: _NoteIn) -> dict[str, str]:
        return {"id": note_id, "text": body.text}

    @app.get("/db/{sqlstate}")
    async def db(sqlstate: str) -> None:
        raise DBAPIError("UPDATE x SET y = $1", None, _PgError(sqlstate))

    @app.get("/cipher")
    async def cipher() -> None:
        "surrogate \ud800".encode()

    @app.get("/chain")
    async def chain() -> None:
        try:
            "\udfff".encode()
        except UnicodeEncodeError as exc:
            raise StatementError("falhou", "SELECT 1", None, exc) from exc

    app.add_middleware(UnstorableUrlGuard)
    return app


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=_app(), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://t")


@pytest.mark.parametrize(
    ("value", "bad"),
    [
        ("' OR '1'='1; DROP TABLE users; --", False),
        ("漢字 🧨 ‮", False),
        ("nulo\x00", True),
        ("\ud800", True),
        (["ok", "\x00"], True),
        (("ok",), False),
        ({"chave": "\udfff"}, True),
        ({"\x00": "valor"}, True),
        ({"a": ["b", {"c": "\x00"}]}, True),
        (42, False),
        (None, False),
    ],
)
def test_texto_que_o_banco_nao_guarda(value: object, bad: bool) -> None:
    assert has_unstorable(value) is bad


def test_camel_model_recusa_nulo_e_surrogate_em_qualquer_campo() -> None:
    assert _NoteIn(text="' OR 1=1 --").text == "' OR 1=1 --"
    for body in ({"text": "a\x00b"}, {"text": "ok", "tags": ["\ud800"]}, {"text": "ok", "extraInfo": {"k": "\x00"}}):
        with pytest.raises(ValidationError, match="caracteres inválidos"):
            _NoteIn.model_validate(body)


async def test_corpo_com_nulo_vira_422_com_o_campo(client: httpx.AsyncClient) -> None:
    res = await client.post(
        "/notes/n_1", content=b'{"text": "a\\u0000b"}', headers={"content-type": "application/json"}
    )
    assert res.status_code == 422
    assert res.json()["code"] == "validation_error"
    assert res.json()["details"][0]["field"] == "text"
    ok = await client.post("/notes/n_1", json={"text": "'; DROP TABLE users; --"})
    assert ok.json() == {"id": "n_1", "text": "'; DROP TABLE users; --"}


@pytest.mark.parametrize("url", ["/notes/n%001", "/notes/%00", "/notes/n_1?x=%00", "/notes/n_1?x=a%00b"])
async def test_guarda_recusa_nulo_no_endereco(client: httpx.AsyncClient, url: str) -> None:
    res = await client.post(url, json={"text": "oi"})
    assert res.status_code == 422
    assert res.json() == {"code": "invalid_text", "message": UNSTORABLE_TEXT}


async def test_guarda_deixa_passar_o_resto(client: httpx.AsyncClient) -> None:
    res = await client.post("/notes/%27%20OR%201%3D1?x=%25", json={"text": "oi"})
    assert res.json() == {"id": "' OR 1=1", "text": "oi"}


async def test_guarda_ignora_o_que_nao_e_http() -> None:
    seen: list[str] = []

    async def inner(scope: dict[str, object], receive: object, send: object) -> None:
        seen.append(str(scope["type"]))

    await UnstorableUrlGuard(inner)({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
    assert seen == ["lifespan"]


@pytest.mark.parametrize(
    ("url", "status", "code"),
    [
        ("/db/22021", 422, "invalid_text"),
        ("/db/22P05", 422, "invalid_text"),
        ("/db/23505", 500, "internal_error"),
        ("/cipher", 422, "invalid_text"),
        ("/chain", 422, "invalid_text"),
    ],
)
async def test_rede_no_tratador_de_erros(client: httpx.AsyncClient, url: str, status: int, code: str) -> None:
    res = await client.get(url)
    assert (res.status_code, res.json()["code"]) == (status, code)


def test_engine_nao_poe_os_valores_da_consulta_no_erro() -> None:
    engine = make_engine("postgresql+asyncpg://u:p@localhost/db")
    assert engine.sync_engine.hide_parameters is True
