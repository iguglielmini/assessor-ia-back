"""Contrato HTTP do conhecimento, conferido contra `src/features/knowledge/types.ts` do front."""

from collections.abc import Awaitable, Callable

import httpx

from assessoria.container import Container

Login = Callable[[str], Awaitable[httpx.Response]]

BASE = {"id", "name", "description", "internal", "documentCount"}
DOCUMENT = {
    "id",
    "baseId",
    "baseName",
    "title",
    "origin",
    "fileType",
    "fileName",
    "sizeBytes",
    "pages",
    "version",
    "status",
    "stage",
    "progress",
    "chunks",
    "errorMessage",
    "validFrom",
    "validUntil",
    "updatedAt",
    "updatedBy",
    "piiWarning",  # a mais: o zod do front ignora até usar
    "suspiciousChunks",  # trechos fora da busca por parecerem instrução para a IA (decisão 0025)
}


async def test_bases_e_documentos_no_formato_do_front(client: httpx.AsyncClient, login: Login) -> None:
    await login("carlos")  # funcionário consulta
    bases = (await client.get("/knowledge-bases")).json()
    assert all(set(b) == BASE for b in bases) and bases[0]["documentCount"] == 1
    docs = (await client.get("/documents")).json()
    assert len(docs) == 6 and all(set(d) == DOCUMENT for d in docs)
    bf = next(d for d in docs if d["id"] == "d_bf")
    assert bf["validFrom"].endswith("Z") and bf["status"] == "processing" and bf["stage"] == "received"
    assert bf["origin"] == "text" and bf["fileType"] is None and bf["progress"] == 0.05
    only = (await client.get("/documents", params={"baseId": "b_trocas"})).json()
    assert [d["id"] for d in only] == ["d_trocas"]
    forbidden = await client.post("/knowledge-bases", json={"name": "Nova", "internal": False})
    assert (forbidden.status_code, forbidden.json()["code"]) == (403, "forbidden")


async def test_criar_enviar_e_editar(client: httpx.AsyncClient, login: Login, container: Container) -> None:
    await login("marina")
    base = await client.post("/knowledge-bases", json={"name": "Garantia", "description": "Prazos", "internal": False})
    assert base.status_code == 201 and set(base.json()) == BASE and base.json()["documentCount"] == 0
    exists = await client.post("/knowledge-bases", json={"name": "garantia", "internal": False})
    assert (exists.status_code, exists.json()["code"]) == (409, "base_exists")

    sent = await client.post(
        "/documents",
        files={"file": ("garantia.txt", b"Garantia de 90 dias para defeito de fabricacao.", "text/plain")},
        data={"baseId": base.json()["id"], "validFrom": "2026-12-10T03:00:00.000Z"},
    )
    assert sent.status_code == 201, sent.text
    doc = sent.json()
    assert set(doc) == DOCUMENT and doc["fileType"] == "txt" and doc["validFrom"] == "2026-12-10T03:00:00.000Z"
    await container.knowledge_queue.drain()

    wrong = await client.post(
        "/documents", files={"file": ("foto.png", b"%PDF-1.4", "image/png")}, data={"baseId": "b_manual"}
    )
    assert (wrong.status_code, wrong.json()["code"]) == (415, "unsupported_type")
    missing = await client.post("/documents", data={"baseId": "b_manual"})
    assert (missing.status_code, missing.json()["code"]) == (422, "file_required")

    text = await client.post(
        "/documents/text",
        json={
            "baseId": "b_promo",
            "title": "Cupom",
            "content": "Cupom BEMVINDO dá 10% na primeira compra.",
            "validFrom": None,
            "validUntil": "2026-12-31T03:00:00Z",
        },
    )
    assert text.status_code == 201 and text.json()["origin"] == "text"
    validity = await client.patch(f"/documents/{text.json()['id']}", json={"validFrom": None, "validUntil": None})
    assert validity.json()["validUntil"] is None
    off = await client.patch(f"/documents/{text.json()['id']}", json={"active": False})
    assert off.json()["status"] == "inactive"
    bad = await client.patch(
        f"/documents/{text.json()['id']}",
        json={"validFrom": "2026-12-31T00:00:00Z", "validUntil": "2026-12-01T00:00:00Z"},
    )
    assert (bad.status_code, bad.json()["code"]) == (422, "invalid_validity")
    await container.knowledge_queue.drain()
    again = await client.post(f"/documents/{text.json()['id']}/reprocess")
    assert again.status_code == 200 and again.json()["stage"] == "received"
    assert (await client.post("/documents/d_nada/reprocess")).status_code == 404
    await container.knowledge_queue.drain()
