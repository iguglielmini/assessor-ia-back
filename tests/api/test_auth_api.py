from collections.abc import Awaitable, Callable

import httpx
import pytest

from assessoria.config import Settings
from assessoria.container import Container
from assessoria.main import create_app
from assessoria.shared.infrastructure.privacy.crypto import generate_key

Login = Callable[[str], Awaitable[httpx.Response]]


async def test_login_devolve_o_contrato_do_front_e_cookie_seguro(client: httpx.AsyncClient, login: Login) -> None:
    res = await login("marina")
    assert res.json() == {
        "id": "u_marina",
        "name": "Marina Souza",
        "email": "marina@auroracalcados.com.br",
        "role": "manager",
        "company": {"id": "c_aurora", "name": "Aurora Calçados", "segment": "varejo", "timezone": "America/Sao_Paulo"},
        "mustChangePassword": False,
    }
    cookie = res.headers["set-cookie"]
    assert cookie.startswith("assessoria_session=")
    assert "HttpOnly" in cookie
    assert "samesite=lax" in cookie.lower()
    assert "Max-Age=43200" in cookie
    assert "token" not in res.text  # o token nunca vai no corpo

    me = await client.get("/auth/me")
    assert me.json()["id"] == "u_marina"


async def test_erros_de_login(client: httpx.AsyncClient) -> None:
    wrong = await client.post("/auth/login", json={"email": "marina@auroracalcados.com.br", "password": "x"})
    assert wrong.status_code == 401
    assert wrong.json() == {"code": "invalid_credentials", "message": "E-mail ou senha incorretos."}

    disabled = await client.post("/auth/login", json={"email": "paula@auroracalcados.com.br", "password": "demo"})
    assert (disabled.status_code, disabled.json()["code"]) == (403, "account_disabled")

    invalid = await client.post("/auth/login", json={"email": "nao-email", "password": ""})
    assert invalid.status_code == 422
    body = invalid.json()
    assert body["code"] == "validation_error"
    assert {d["field"] for d in body["details"]} == {"email", "password"}


async def test_sem_sessao_e_logout(client: httpx.AsyncClient, login: Login) -> None:
    res = await client.get("/auth/me")
    assert (res.status_code, res.json()["code"]) == (401, "unauthenticated")

    await login("carlos")
    out = await client.post("/auth/logout")
    assert out.status_code == 204
    assert 'assessoria_session=""' in out.headers["set-cookie"]
    assert (await client.get("/auth/me")).status_code == 401


async def test_primeiro_acesso(client: httpx.AsyncClient, login: Login) -> None:
    assert (await login("diego")).json()["mustChangePassword"] is True
    weak = await client.post("/auth/password", json={"password": "fraca"})
    assert (weak.status_code, weak.json()["code"]) == (422, "weak_password")
    ok = await client.post("/auth/password", json={"password": "minhasenha9"})
    assert ok.json()["mustChangePassword"] is False


async def test_muitas_senhas_erradas_devolvem_429_com_retry_after(client: httpx.AsyncClient) -> None:
    body = {"email": "marina@auroracalcados.com.br", "password": "errada"}
    for _ in range(5):
        assert (await client.post("/auth/login", json=body)).status_code == 401
    blocked = await client.post("/auth/login", json={**body, "password": "demo"})
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "too_many_login_attempts"
    assert blocked.headers["Retry-After"] == "60"
    assert "set-cookie" not in blocked.headers


class _DeadEngine:
    def connect(self) -> "_DeadEngine":
        return self

    async def __aenter__(self) -> None:
        raise OSError("banco fora do ar")

    async def __aexit__(self, *_: object) -> None:
        return None


async def test_ready_confere_o_banco(
    client: httpx.AsyncClient, container: Container, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await client.get("/ready")).json() == {"status": "ok"}
    monkeypatch.setattr(container, "engine", _DeadEngine())
    down = await client.get("/ready")
    assert (down.status_code, down.json()) == (503, {"status": "unavailable"})
    # O /health não depende do banco: a instância não é reiniciada por isso.
    assert (await client.get("/health")).status_code == 200


async def test_rota_inexistente_saude_e_docs(client: httpx.AsyncClient, container: Container) -> None:
    assert (await client.get("/health")).json() == {"status": "ok"}
    missing = await client.get("/nada")
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")
    assert (await client.get("/docs")).status_code == 200

    keys = {"field_cipher_key": generate_key(), "blind_index_key": generate_key()}
    prod = create_app(container, Settings(environment="production", **keys))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=prod), base_url="http://t") as c:
        assert (await c.get("/docs")).status_code == 404
        assert (await c.get("/openapi.json")).status_code == 404


async def test_erro_inesperado_nao_vaza_detalhe(container: Container, settings: Settings) -> None:
    app = create_app(container, settings)

    @app.get("/explode")
    async def explode() -> None:
        raise RuntimeError("senha do banco: xyz")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        res = await c.get("/explode")
    assert res.status_code == 500
    assert res.json() == {"code": "internal_error", "message": "Erro no servidor. Tente de novo em instantes."}
    assert "xyz" not in res.text


@pytest.mark.parametrize("kind", ["base"])
async def test_erro_de_dominio_generico_vira_400(container: Container, settings: Settings, kind: str) -> None:
    from assessoria.shared.domain.errors import DomainError

    app = create_app(container, settings)

    @app.get("/generico")
    async def generic() -> None:
        raise DomainError(details={"x": 1})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        res = await c.get("/generico")
    assert res.status_code == 400
    assert res.json() == {"code": "domain_error", "message": "Não foi possível concluir a ação.", "details": {"x": 1}}


async def test_sessao_que_nao_existe_mais_apaga_o_cookie(client: httpx.AsyncClient) -> None:
    """Banco recriado ou sessão revogada: a API recusa e manda o navegador apagar o cookie,
    senão o proxy do front acha que há sessão e devolve a pessoa do login para o painel."""
    client.cookies.set("assessoria_session", "token-de-um-banco-antigo")
    res = await client.get("/conversations")
    assert (res.status_code, res.json()["code"]) == (401, "unauthenticated")
    set_cookie = res.headers.get("set-cookie", "")
    assert set_cookie.startswith("assessoria_session=") and "Max-Age=0" in set_cookie and "Path=/" in set_cookie

    # Sem cookie, o 401 não mexe em nada.
    client.cookies.clear()
    anonymous = await client.get("/auth/me")
    assert anonymous.status_code == 401 and "set-cookie" not in anonymous.headers
