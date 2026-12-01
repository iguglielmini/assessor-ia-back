from collections.abc import Awaitable, Callable

import httpx

Login = Callable[[str], Awaitable[httpx.Response]]


async def test_lista_no_formato_do_front(client: httpx.AsyncClient, login: Login) -> None:
    await login("marina")
    res = await client.get("/team/members")
    assert res.status_code == 200
    diego = next(m for m in res.json() if m["id"] == "u_diego")
    assert diego == {
        "id": "u_diego",
        "name": "Diego Alves",
        "email": "diego@auroracalcados.com.br",
        "role": "agent",
        "status": "invited",
        "lastLoginAt": None,
        "createdAt": diego["createdAt"],
    }
    assert diego["createdAt"].endswith("Z")
    marina = next(m for m in res.json() if m["id"] == "u_marina")
    assert marina["lastLoginAt"].endswith("Z")


async def test_funcionario_nao_ve_a_equipe_mas_ve_responsaveis(client: httpx.AsyncClient, login: Login) -> None:
    await login("carlos")
    assert (await client.get("/team/members")).status_code == 403
    assignees = (await client.get("/team/assignees")).json()
    assert {"id": "u_carlos", "name": "Carlos Nunes"} in assignees


async def test_cadastra_altera_e_redefine(client: httpx.AsyncClient, login: Login) -> None:
    await login("admin")
    new = {"name": "Ana Ribeiro", "email": "ana@aurora.com.br", "role": "agent", "temporaryPassword": "abcd1234"}
    created = await client.post("/team/members", json=new)
    assert created.status_code == 201
    member = created.json()
    assert member["status"] == "invited"

    taken = await client.post("/team/members", json=new)
    assert (taken.status_code, taken.json()["code"]) == (409, "email_taken")

    promoted = await client.patch(f"/team/members/{member['id']}", json={"role": "manager"})
    assert promoted.json()["role"] == "manager"
    disabled = await client.patch(f"/team/members/{member['id']}", json={"active": False})
    assert disabled.json()["status"] == "disabled"

    reset = await client.post("/team/members/u_carlos/reset-password", json={"temporaryPassword": "nova1234x"})
    assert reset.json()["status"] == "invited"

    myself = await client.patch("/team/members/u_italo", json={"active": False})
    assert (myself.status_code, myself.json()["code"]) == (409, "self_change")
    missing = await client.patch("/team/members/u_nada", json={"active": False})
    assert (missing.status_code, missing.json()["code"]) == (404, "member_not_found")


async def test_contrato_recusa_campo_desconhecido(client: httpx.AsyncClient, login: Login) -> None:
    await login("admin")
    res = await client.patch("/team/members/u_carlos", json={"role": "chefe", "extra": 1})
    assert res.status_code == 422
    assert {d["field"] for d in res.json()["details"]} == {"role", "extra"}
