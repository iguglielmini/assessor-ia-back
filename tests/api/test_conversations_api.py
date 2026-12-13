"""Contrato HTTP da caixa de conversas, conferido contra `src/features/conversations/types.ts` do front."""

from collections.abc import Awaitable, Callable

import httpx

from tests.fakes import MemoryAuditLog

Login = Callable[[str], Awaitable[httpx.Response]]

# Campos exatos dos schemas zod (conversationSummarySchema, conversationDetailSchema, messageSchema).
SUMMARY = {"id", "contactName", "channel", "lastMessage", "lastMessageAt", "mode", "assignee", "handoff"}
DETAIL = SUMMARY | {"contactHandle", "messages"}
MESSAGE = {"id", "author", "text", "createdAt", "authorName", "agentLabel", "media", "runId"}
HANDOFF = {"origin", "reason", "note", "requestedBy", "at"}


async def test_lista_no_formato_do_front(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    res = await client.get("/conversations")
    assert res.status_code == 200
    body = res.json()
    assert [c["id"] for c in body] == ["c_joao", "c_larissa", "c_rafael"]
    for item in body:
        assert set(item) == SUMMARY
        assert item["lastMessageAt"].endswith("Z")
    larissa = body[1]
    assert larissa["mode"] == "queue" and larissa["channel"] == "whatsapp"
    assert set(larissa["handoff"]) == HANDOFF
    assert larissa["handoff"]["origin"] == "auto" and larissa["handoff"]["at"].endswith("Z")
    rafael = body[2]
    assert rafael["assignee"] == {"id": "u_carlos", "name": "Carlos Nunes"}
    assert rafael["handoff"]["requestedBy"] == "Marina Souza"

    queue = (await client.get("/conversations", params={"filter": "queue"})).json()
    assert [c["id"] for c in queue] == ["c_larissa"]
    bad = await client.get("/conversations", params={"filter": "outra"})
    assert (bad.status_code, bad.json()["code"]) == (422, "validation_error")


async def test_detalhe_no_formato_do_front_e_auditado(
    client: httpx.AsyncClient, login: Login, audit: MemoryAuditLog
) -> None:
    await login("marina")
    res = await client.get("/conversations/c_larissa")
    assert res.status_code == 200
    body = res.json()
    assert set(body) == DETAIL
    assert body["contactHandle"] == "+55 83 •••• 4471"
    assert all(set(m) == MESSAGE and m["createdAt"].endswith("Z") for m in body["messages"])
    assert [m["author"] for m in body["messages"]] == ["customer", "bot", "system", "customer"]
    assert body["messages"][1]["agentLabel"] == "Vendas v3"
    assert len(audit.events) == 1

    missing = await client.get("/conversations/c_nada")
    assert (missing.status_code, missing.json()["code"]) == (404, "conversation_not_found")


async def test_funcionario_ve_a_fila_sem_texto(client: httpx.AsyncClient, login: Login) -> None:
    await login("carlos")
    body = (await client.get("/conversations")).json()
    assert [c["id"] for c in body] == ["c_larissa", "c_rafael"]
    assert body[0]["lastMessage"] == "Assuma a conversa para ver as mensagens."
    queued = (await client.get("/conversations/c_larissa")).json()
    assert queued["messages"] == []
    assert (await client.get("/conversations/c_joao")).status_code == 404
    assert (await client.get("/conversations", params={"filter": "bot"})).json() == []


async def test_fluxo_transferir_assumir_responder_devolver(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    handoff = {"reason": "complaint", "note": "cliente irritado", "assignTo": "queue", "notifyCustomer": True}
    res = await client.post("/conversations/c_joao/handoff", json=handoff)
    assert res.status_code == 200
    body = res.json()
    assert set(body) == DETAIL
    assert body["mode"] == "queue" and body["handoff"]["origin"] == "manual"
    assert body["messages"][-1]["agentLabel"] == "Mensagem automática"
    again = await client.post("/conversations/c_joao/handoff", json=handoff)
    assert (again.status_code, again.json()["code"]) == (409, "invalid_state")

    other = {**handoff, "assignTo": "u_paula"}
    assert (await client.post("/conversations/c_rafael/handoff", json=other)).json()["code"] == "invalid_state"

    await client.post("/auth/logout")
    await login("carlos")
    taken = await client.post("/conversations/c_joao/take-over")
    assert taken.status_code == 200 and taken.json()["assignee"]["id"] == "u_carlos"
    assert (await client.post("/conversations/c_joao/take-over")).json()["code"] == "invalid_state"

    sent = await client.post("/conversations/c_joao/messages", json={"text": "Oi, João! Vou resolver."})
    assert sent.json()["messages"][-1] == {
        **sent.json()["messages"][-1],
        "author": "agent",
        "authorName": "Carlos Nunes",
        "agentLabel": None,
    }
    empty = await client.post("/conversations/c_joao/messages", json={"text": ""})
    assert empty.status_code == 422

    back = await client.post("/conversations/c_joao/return-to-bot")
    assert back.status_code == 200 and back.json()["mode"] == "bot"


async def test_erros_de_permissao_e_estado(client: httpx.AsyncClient, login: Login) -> None:
    await login("diego")
    forbidden = await client.post("/conversations/c_larissa/return-to-bot")
    assert (forbidden.status_code, forbidden.json()["code"]) == (403, "forbidden")
    not_assigned = await client.post("/conversations/c_larissa/messages", json={"text": "oi"})
    assert (not_assigned.status_code, not_assigned.json()["code"]) == (409, "not_assigned")
    hidden = await client.post("/conversations/c_rafael/take-over")
    assert hidden.status_code == 404


async def test_gerente_escolhe_responsavel_e_nota_longa_e_recusada(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    long_note = {"reason": "other", "note": "x" * 281, "assignTo": "queue", "notifyCustomer": False}
    assert (await client.post("/conversations/c_joao/handoff", json=long_note)).status_code == 422
    invalid = {"reason": "other", "assignTo": "u_paula", "notifyCustomer": False}
    res = await client.post("/conversations/c_joao/handoff", json=invalid)
    assert (res.status_code, res.json()["code"]) == (422, "invalid_assignee")
    ok = await client.post("/conversations/c_joao/handoff", json={**invalid, "assignTo": "u_carlos"})
    assert ok.json()["mode"] == "human" and ok.json()["assignee"]["name"] == "Carlos Nunes"


async def test_sem_sessao(client: httpx.AsyncClient) -> None:
    assert (await client.get("/conversations")).status_code == 401


async def test_desativar_pela_equipe_devolve_para_a_fila(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    assert (await client.patch("/team/members/u_carlos", json={"active": False})).status_code == 200
    rafael = (await client.get("/conversations/c_rafael")).json()
    assert rafael["mode"] == "queue" and rafael["assignee"] is None
    assert rafael["messages"][-1]["text"] == "Voltou para a fila: o acesso de Carlos Nunes foi desativado"


# Campos exatos do attentionSchema do front (src/features/conversations/types.ts).
ATTENTION = {"queue", "awaitingReply", "assigned", "items"}
ATTENTION_ITEM = {"conversationId", "contactName", "channel", "kind", "since", "handoff"}
ATTENTION_HANDOFF = {"origin", "reason", "requestedBy"}


async def test_avisos_no_formato_do_front_e_sem_texto(client: httpx.AsyncClient, login: Login) -> None:
    await login("carlos")
    res = await client.get("/conversations/attention")
    assert res.status_code == 200
    body = res.json()
    assert set(body) == ATTENTION
    assert (body["queue"], body["awaitingReply"], body["assigned"]) == (1, 0, 0)
    (item,) = body["items"]
    assert set(item) == ATTENTION_ITEM and set(item["handoff"]) == ATTENTION_HANDOFF
    assert (item["conversationId"], item["contactName"], item["kind"]) == ("c_larissa", "Larissa Costa", "queue")
    assert item["since"].endswith("Z")
    assert item["handoff"] == {"origin": "auto", "reason": "system_action", "requestedBy": None}
    # Nem a mensagem nem a nota do transbordo: o aviso pode aparecer com a tela bloqueada.
    assert "etiqueta" not in res.text and "ferramenta" not in res.text


async def test_avisos_exigem_sessao(client: httpx.AsyncClient) -> None:
    res = await client.get("/conversations/attention")
    assert res.status_code == 401
