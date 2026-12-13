"""Caixa de conversas: quem vê o quê, transições de estado, transbordo manual e auditoria."""

from __future__ import annotations

import pytest

from assessoria.container import Container
from assessoria.modules.conversations.application.common import new_message
from assessoria.modules.conversations.application.inbox import (
    BACK_TO_BOT_FALLBACK,
    BACK_TO_BOT_TEXT,
    HIDDEN_TEXT,
    TAKE_OVER_TEXT,
    AttentionKind,
    HandoffRequest,
    InboxFilter,
)
from assessoria.modules.conversations.domain.models import Author, HandoffOrigin, HandoffReason, Mode
from assessoria.modules.identity.application.team import MemberPatch
from assessoria.modules.identity.domain.models import Actor, Company
from assessoria.shared.domain.errors import Conflict, Forbidden, InvalidInput, NotFound
from assessoria.shared.domain.privacy import AuditAction
from tests.fakes import ConversationStore, FixedClock, MemoryAuditLog, MemoryStore, RecordingSender


def actor(store: MemoryStore, user_id: str) -> Actor:
    user = store.users[user_id]
    return Actor.of(user, store.companies[user.company_id])


def ids(views: list[object]) -> list[str]:
    return [v.conversation.id for v in views]  # type: ignore[attr-defined]


# ---------- leitura e visibilidade ----------


async def test_gerente_ve_todas_na_ordem_da_ultima_mensagem(container: Container, store: MemoryStore) -> None:
    marina = actor(store, "u_marina")
    views = await container.inbox.list_inbox(marina, InboxFilter.ALL)
    assert ids(views) == ["c_joao", "c_larissa", "c_rafael"]
    assert all(v.readable for v in views)
    assert ids(await container.inbox.list_inbox(marina, InboxFilter.BOT)) == ["c_joao"]
    assert ids(await container.inbox.list_inbox(marina, InboxFilter.QUEUE)) == ["c_larissa"]
    assert ids(await container.inbox.list_inbox(marina, InboxFilter.MINE)) == []


async def test_funcionario_ve_fila_e_as_dele_mas_so_le_as_dele(container: Container, store: MemoryStore) -> None:
    carlos = actor(store, "u_carlos")
    views = {v.conversation.id: v for v in await container.inbox.list_inbox(carlos, InboxFilter.ALL)}
    assert set(views) == {"c_larissa", "c_rafael"}
    assert views["c_rafael"].readable
    assert views["c_rafael"].last_message_text.startswith("Oi, Rafael!")
    # Na fila: vê quem é e o motivo do transbordo, mas não o texto.
    assert not views["c_larissa"].readable
    assert views["c_larissa"].last_message_text == HIDDEN_TEXT
    assert views["c_larissa"].handoff is not None
    assert await container.inbox.list_inbox(carlos, InboxFilter.BOT) == []
    assert ids(await container.inbox.list_inbox(carlos, InboxFilter.MINE)) == ["c_rafael"]

    queued = await container.inbox.get(carlos, "c_larissa")
    assert queued.messages == ()
    with pytest.raises(NotFound) as err:
        await container.inbox.get(carlos, "c_joao")  # com o bot: não existe para ele
    assert err.value.code == "conversation_not_found"


async def test_conversa_de_outra_empresa_nao_existe(container: Container, store: MemoryStore) -> None:
    marina = actor(store, "u_marina")
    other = Actor.of(marina.user.with_changes(company_id="c_outra"), Company("c_outra", "Outra", "varejo", "UTC"))
    with pytest.raises(NotFound):
        await container.inbox.get(other, "c_joao")
    with pytest.raises(NotFound):
        await container.inbox.get(marina, "c_nada")


async def test_detalhe_mascara_o_contato(container: Container, store: MemoryStore) -> None:
    detail = await container.inbox.get(actor(store, "u_marina"), "c_larissa")
    assert detail.summary.contact.masked_handle == "+55 83 •••• 4471"
    assert [m.author.value for m in detail.messages] == ["customer", "bot", "system", "customer"]


# ---------- auditoria ----------


async def test_abrir_conversa_audita_uma_vez_a_cada_30_minutos(
    container: Container, store: MemoryStore, audit: MemoryAuditLog, clock: FixedClock
) -> None:
    marina = actor(store, "u_marina")
    await container.inbox.get(marina, "c_joao")
    clock.advance(seconds=5)
    await container.inbox.get(marina, "c_joao")  # atualização automática da tela
    clock.advance(minutes=29)
    await container.inbox.get(marina, "c_joao")
    assert len(audit.events) == 1
    clock.advance(minutes=2)
    await container.inbox.get(marina, "c_joao")
    assert len(audit.events) == 2

    event = audit.events[0]
    assert (event.action, event.actor_user_id, event.subject_id, event.contact_id) == (
        AuditAction.CONVERSATION_VIEWED,
        "u_marina",
        "c_joao",
        "ct_joao",
    )
    # Nunca o conteúdo: só identificadores e o motivo.
    assert "sola" not in repr(event)


async def test_fila_sem_texto_nao_gera_auditoria(
    container: Container, store: MemoryStore, audit: MemoryAuditLog
) -> None:
    await container.inbox.get(actor(store, "u_carlos"), "c_larissa")
    assert audit.events == []


# ---------- transbordo manual ----------


async def test_transfere_para_a_fila_com_nota_e_aviso_ao_cliente(
    container: Container, store: MemoryStore, chats: ConversationStore, sender: RecordingSender
) -> None:
    marina = actor(store, "u_marina")
    request = HandoffRequest(HandoffReason.COMPLAINT, "queue", notify_customer=True, note="  cliente irritado  ")
    detail = await container.inbox.handoff(marina, "c_joao", request)
    summary = detail.summary
    assert summary.conversation.mode is Mode.QUEUE and summary.assignee is None
    assert summary.handoff is not None
    assert (summary.handoff.origin, summary.handoff.note, summary.handoff.requested_by_name) == (
        HandoffOrigin.MANUAL,
        "cliente irritado",
        "Marina Souza",
    )
    texts = [m.text for m in detail.messages[-2:]]
    assert texts == [
        "Transferida por Marina Souza · reclamação ou insatisfação · “cliente irritado”",
        "Vou te passar para alguém da nossa equipe, já te respondem por aqui.",
    ]
    assert sender.sent == [("c_joao", texts[1])]
    assert summary.last_message_text == texts[1]
    assert chats.conversations["c_joao"].last_message_at == detail.messages[-1].created_at

    with pytest.raises(Conflict) as err:
        await container.inbox.handoff(marina, "c_joao", request)
    assert err.value.code == "invalid_state"


async def test_transfere_para_si_ou_para_alguem(container: Container, store: MemoryStore) -> None:
    marina = actor(store, "u_marina")
    me = await container.inbox.handoff(marina, "c_joao", HandoffRequest(HandoffReason.OTHER, "me", False))
    assert me.summary.conversation.mode is Mode.HUMAN
    assert me.summary.assignee is not None and me.summary.assignee.name == "Marina Souza"


async def test_transferir_para_outra_pessoa_confere_quem(container: Container, store: MemoryStore) -> None:
    marina = actor(store, "u_marina")
    for target in ("u_paula", "u_nada"):  # desativada, inexistente
        with pytest.raises(InvalidInput) as err:
            await container.inbox.handoff(marina, "c_joao", HandoffRequest(HandoffReason.OTHER, target, False))
        assert err.value.code == "invalid_assignee"

    carlos_view = await container.inbox.handoff(
        marina, "c_joao", HandoffRequest(HandoffReason.OTHER, "u_carlos", False)
    )
    assert carlos_view.summary.assignee is not None and carlos_view.summary.assignee.id == "u_carlos"


async def test_funcionario_nao_escolhe_outra_pessoa(container: Container, store: MemoryStore) -> None:
    carlos = actor(store, "u_carlos")
    # Ele não vê conversas com o bot; numa que ele vê, o estado já não permite.
    with pytest.raises(NotFound):
        await container.inbox.handoff(carlos, "c_joao", HandoffRequest(HandoffReason.OTHER, "queue", False))
    service = container.inbox
    with pytest.raises(Forbidden):
        await service._resolve_assignee(carlos, "u_bianca")


async def test_nota_longa_e_recusada(container: Container, store: MemoryStore) -> None:
    with pytest.raises(InvalidInput) as err:
        await container.inbox.handoff(
            actor(store, "u_marina"), "c_joao", HandoffRequest(HandoffReason.OTHER, "queue", False, "x" * 281)
        )
    assert err.value.code == "note_too_long"


@pytest.mark.parametrize("reason", [HandoffReason.RULE, HandoffReason.SECURITY])
async def test_motivos_do_atendimento_automatico_nao_sao_manuais(
    container: Container, store: MemoryStore, reason: HandoffReason
) -> None:
    with pytest.raises(InvalidInput) as err:
        await container.inbox.handoff(actor(store, "u_marina"), "c_joao", HandoffRequest(reason, "queue", False))
    assert err.value.code == "invalid_reason"


# ---------- assumir, responder, devolver ----------


async def test_assume_responde_e_devolve(container: Container, store: MemoryStore, sender: RecordingSender) -> None:
    carlos = actor(store, "u_carlos")
    taken = await container.inbox.take_over(carlos, "c_larissa")
    assert taken.summary.conversation.mode is Mode.HUMAN
    assert taken.summary.readable and len(taken.messages) == 6
    system, greeting = taken.messages[-2:]
    assert system.text == "Carlos Nunes assumiu a conversa"
    # O cliente fica sabendo quem vai atender, pelo primeiro nome, numa mensagem assinada pela pessoa.
    assert (greeting.author.value, greeting.author_user_id) == ("agent", "u_carlos")
    assert greeting.text == TAKE_OVER_TEXT.format(name="Carlos")
    assert sender.sent == [("c_larissa", greeting.text)]

    with pytest.raises(Conflict) as err:
        await container.inbox.take_over(carlos, "c_larissa")
    assert err.value.code == "invalid_state"

    replied = await container.inbox.send_message(carlos, "c_larissa", "  Oi, Larissa! Já gerei a etiqueta.  ")
    last = replied.messages[-1]
    assert (last.author.value, last.text, last.author_name) == (
        "agent",
        "Oi, Larissa! Já gerei a etiqueta.",
        "Carlos Nunes",
    )
    assert sender.sent[-1] == ("c_larissa", "Oi, Larissa! Já gerei a etiqueta.")

    back = await container.inbox.return_to_bot(carlos, "c_larissa")
    assert back.summary.conversation.mode is Mode.BOT and back.summary.assignee is None
    # O bot volta se apresentando com o nome das Configurações do chat.
    assert sender.sent[-1] == ("c_larissa", BACK_TO_BOT_TEXT.format(name="Bidu"))
    with pytest.raises(NotFound):  # com o bot, some para o funcionário
        await container.inbox.get(carlos, "c_larissa")
    with pytest.raises(Conflict):
        await container.inbox.return_to_bot(actor(store, "u_marina"), "c_larissa")


async def test_responder_exige_ter_assumido(container: Container, store: MemoryStore) -> None:
    marina = actor(store, "u_marina")
    for conversation in ("c_rafael", "c_larissa", "c_joao"):  # de outra pessoa, na fila, com o bot
        with pytest.raises(Conflict) as err:
            await container.inbox.send_message(marina, conversation, "oi")
        assert err.value.code == "not_assigned"
    carlos = actor(store, "u_carlos")
    for text, code in (("   ", "empty_message"), ("x" * 4001, "message_too_long")):
        with pytest.raises(InvalidInput) as err:
            await container.inbox.send_message(carlos, "c_rafael", text)
        assert err.value.code == code


async def test_devolver_ao_bot_so_quem_assumiu_ou_a_gerencia(container: Container, store: MemoryStore) -> None:
    diego = actor(store, "u_diego")
    with pytest.raises(Forbidden):
        await container.inbox.return_to_bot(diego, "c_larissa")  # na fila: ele vê, mas não é dele
    with pytest.raises(NotFound):
        await container.inbox.return_to_bot(diego, "c_rafael")  # do Carlos: não existe para ele
    done = await container.inbox.return_to_bot(actor(store, "u_bianca"), "c_rafael")
    assert done.summary.conversation.mode is Mode.BOT


# ---------- desativação ----------


async def test_desativar_devolve_as_conversas_para_a_fila(container: Container, store: MemoryStore) -> None:
    marina = actor(store, "u_marina")
    await container.team.update_member(marina, "u_carlos", MemberPatch(active=False))
    detail = await container.inbox.get(marina, "c_rafael")
    assert detail.summary.conversation.mode is Mode.QUEUE and detail.summary.assignee is None
    assert detail.messages[-1].text == "Voltou para a fila: o acesso de Carlos Nunes foi desativado"

    # Reativar e desativar de novo não duplica nada: não há mais conversa com ele.
    await container.team.update_member(marina, "u_carlos", MemberPatch(active=True))
    await container.team.update_member(marina, "u_carlos", MemberPatch(active=False))
    assert await container.inbox.release_assignments("c_aurora", "u_carlos", "Carlos Nunes") == 0


async def test_transferir_para_alguem_apresenta_quem_vai_atender(
    container: Container, store: MemoryStore, sender: RecordingSender
) -> None:
    request = HandoffRequest(HandoffReason.CUSTOMER_REQUESTED, "me", notify_customer=True)
    detail = await container.inbox.handoff(actor(store, "u_marina"), "c_joao", request)
    assert detail.summary.conversation.mode is Mode.HUMAN
    greeting = TAKE_OVER_TEXT.format(name="Marina")
    assert [text for _, text in sender.sent] == [
        "Vou te passar para alguém da nossa equipe, já te respondem por aqui.",
        greeting,
    ]
    assert detail.messages[-1].author_name == "Marina Souza"


async def test_devolver_sem_nome_do_assistente_usa_texto_neutro(
    container: Container, store: MemoryStore, chats: ConversationStore, sender: RecordingSender
) -> None:
    chats.chat_settings.clear()
    carlos = actor(store, "u_carlos")
    await container.inbox.take_over(carlos, "c_larissa")
    await container.inbox.return_to_bot(carlos, "c_larissa")
    assert sender.sent[-1] == ("c_larissa", BACK_TO_BOT_FALLBACK)


# ---------- o que precisa de você (avisos) ----------


def kinds(attention: object) -> list[tuple[str, AttentionKind]]:
    return [(i.view.conversation.id, i.kind) for i in attention.items]  # type: ignore[attr-defined]


def customer_writes(chats: ConversationStore, clock: FixedClock, conversation_id: str, text: str) -> None:
    conversation = chats.conversations[conversation_id]
    message = new_message(conversation, Author.CUSTOMER, text, clock.now())
    chats.messages[message.id] = message
    chats.conversations[conversation_id] = conversation.with_changes(last_message_at=message.created_at)


async def test_fila_avisa_todos_os_perfis_desde_o_transbordo(
    container: Container, store: MemoryStore, chats: ConversationStore
) -> None:
    for who in ("u_italo", "u_marina", "u_carlos"):
        attention = await container.inbox.attention(actor(store, who))
        assert kinds(attention) == [("c_larissa", AttentionKind.QUEUE)]
        assert attention.items[0].since == chats.handoffs["h_larissa"].at
        assert attention.count(AttentionKind.QUEUE) == 1


async def test_aviso_e_pessoal_mesmo_para_quem_ve_todas(
    container: Container, store: MemoryStore, chats: ConversationStore, clock: FixedClock
) -> None:
    clock.advance(minutes=1)
    customer_writes(chats, clock, "c_rafael", "Ainda não chegou a etiqueta.")
    carlos = await container.inbox.attention(actor(store, "u_carlos"))
    assert kinds(carlos) == [("c_larissa", AttentionKind.QUEUE), ("c_rafael", AttentionKind.AWAITING_REPLY)]
    assert carlos.items[1].since == clock.now()
    # A gerente vê a conversa do Carlos na caixa, mas o aviso de resposta é só dele.
    assert kinds(await container.inbox.attention(actor(store, "u_marina"))) == [("c_larissa", AttentionKind.QUEUE)]

    await container.inbox.send_message(actor(store, "u_carlos"), "c_rafael", "Reenviei agora.")
    assert kinds(await container.inbox.attention(actor(store, "u_carlos"))) == [("c_larissa", AttentionKind.QUEUE)]


async def test_transferencia_direta_avisa_quem_recebeu_ate_alguem_escrever(
    container: Container, store: MemoryStore, chats: ConversationStore, clock: FixedClock
) -> None:
    request = HandoffRequest(HandoffReason.NEGOTIATION, "u_carlos", notify_customer=True, note="Cliente VIP")
    await container.inbox.handoff(actor(store, "u_marina"), "c_joao", request)
    carlos = await container.inbox.attention(actor(store, "u_carlos"))
    assert ("c_joao", AttentionKind.ASSIGNED) in kinds(carlos)
    assigned = next(i for i in carlos.items if i.kind is AttentionKind.ASSIGNED)
    assert assigned.view.handoff is not None and assigned.view.handoff.requested_by_name == "Marina Souza"
    # A ordem: fila primeiro, transferências por último.
    assert kinds(carlos)[-1] == ("c_joao", AttentionKind.ASSIGNED)
    # Quem transferiu não recebe aviso.
    assert ("c_joao", AttentionKind.ASSIGNED) not in kinds(await container.inbox.attention(actor(store, "u_marina")))

    clock.advance(minutes=2)
    customer_writes(chats, clock, "c_joao", "Oi?")
    assert ("c_joao", AttentionKind.AWAITING_REPLY) in kinds(await container.inbox.attention(actor(store, "u_carlos")))
    await container.inbox.send_message(actor(store, "u_carlos"), "c_joao", "Oi, João!")
    assert all(cid != "c_joao" for cid, _ in kinds(await container.inbox.attention(actor(store, "u_carlos"))))


async def test_assumir_para_si_nao_gera_aviso(container: Container, store: MemoryStore) -> None:
    marina = actor(store, "u_marina")
    await container.inbox.handoff(marina, "c_joao", HandoffRequest(HandoffReason.OTHER, "me", False))
    await container.inbox.take_over(marina, "c_larissa")
    assert kinds(await container.inbox.attention(marina)) == []


async def test_volta_para_a_fila_conta_a_espera_da_ultima_mensagem(
    container: Container, store: MemoryStore, chats: ConversationStore, clock: FixedClock
) -> None:
    marina = actor(store, "u_marina")
    clock.advance(minutes=5)
    await container.team.update_member(marina, "u_carlos", MemberPatch(active=False))
    attention = await container.inbox.attention(marina)
    rafael = next(i for i in attention.items if i.view.conversation.id == "c_rafael")
    assert rafael.kind is AttentionKind.QUEUE
    # O transbordo do Rafael é de 40 minutos atrás, mas ele voltou para a fila agora.
    assert rafael.since == chats.conversations["c_rafael"].last_message_at


async def test_aviso_exige_permissao_de_atender(container: Container, store: MemoryStore) -> None:
    italo = actor(store, "u_italo")
    no_permission = Actor(italo.user, italo.company, frozenset())
    with pytest.raises(Forbidden):
        await container.inbox.attention(no_permission)
