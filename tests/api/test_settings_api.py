"""Tela Configurações: renomear a empresa e o assessor (nome e link da política de privacidade)."""

from collections.abc import Awaitable, Callable

import httpx

from tests.fakes import ConversationStore

Login = Callable[[str], Awaitable[httpx.Response]]


async def test_so_o_administrador(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    for method, path, body in (
        ("PATCH", "/company", {"name": "Outra"}),
        ("GET", "/chat-settings", None),
        ("PUT", "/chat-settings", {"assistantName": "Lia"}),
    ):
        res = await client.request(method, path, json=body)
        assert (res.status_code, res.json()["code"]) == (403, "forbidden")


async def test_renomear_a_empresa_vale_na_sessao(client: httpx.AsyncClient, login: Login) -> None:
    await login("admin")
    res = await client.patch("/company", json={"name": "  Aurora   Calçados  Nordeste "})
    assert res.status_code == 200
    assert res.json() == {
        "id": "c_aurora",
        "name": "Aurora Calçados Nordeste",
        "segment": "varejo",
        "timezone": "America/Sao_Paulo",
    }
    assert (await client.get("/auth/me")).json()["company"]["name"] == "Aurora Calçados Nordeste"
    for bad in ("A", "x" * 81):
        invalid = await client.patch("/company", json={"name": bad})
        assert (invalid.status_code, invalid.json()["code"]) == (422, "invalid_name")


async def test_assessor_com_previa_do_aviso(client: httpx.AsyncClient, login: Login, chats: ConversationStore) -> None:
    await login("admin")
    current = (await client.get("/chat-settings")).json()
    assert current == {
        "assistantName": "Bidu",
        "privacyPolicyUrl": "https://www.auroracalcados.com.br/privacidade",
        "privacyNotice": "Oi! Sou o Bidu, o seu assessor IA. Suas mensagens ficam guardadas para a gente te atender. "
        "Saiba mais em https://www.auroracalcados.com.br/privacidade.",
    }
    saved = await client.put("/chat-settings", json={"assistantName": " Lia ", "privacyPolicyUrl": ""})
    assert saved.json() == {
        "assistantName": "Lia",
        "privacyPolicyUrl": None,
        "privacyNotice": "Oi! Sou o Lia, o seu assessor IA. Suas mensagens ficam guardadas para a gente te atender.",
    }
    # O widget continua com a mesma chave e os mesmos sites: só o nome e o link mudaram.
    assert chats.chat_settings["c_aurora"].widget_key == "wk_aurora_demo"
    assert chats.chat_settings["c_aurora"].widget_origins

    for body, code in (
        ({"assistantName": "L"}, "invalid_assistant_name"),
        ({"assistantName": "Lia", "privacyPolicyUrl": "www.site.com"}, "invalid_policy_url"),
        ({"assistantName": "Lia", "privacyPolicyUrl": "https://site .com"}, "invalid_policy_url"),
    ):
        res = await client.put("/chat-settings", json=body)
        assert (res.status_code, res.json()["code"]) == (422, code)


async def test_empresa_sem_chat_configurado_recebe_um_padrao(
    client: httpx.AsyncClient, login: Login, chats: ConversationStore
) -> None:
    chats.chat_settings.clear()
    await login("admin")
    default = (await client.get("/chat-settings")).json()
    assert default["assistantName"] == "Assessor" and default["privacyPolicyUrl"] is None
    saved = await client.put(
        "/chat-settings", json={"assistantName": "Bia", "privacyPolicyUrl": "https://loja.com.br/privacidade"}
    )
    assert saved.json()["privacyNotice"].endswith("Saiba mais em https://loja.com.br/privacidade.")
    assert chats.chat_settings["c_aurora"].widget_key.startswith("wk_")
