"""Adaptadores pequenos das conversas: envio pendente por canal e limite de requisições."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from assessoria.modules.conversations.adapters.outbound.sender import StoredOnlySender
from assessoria.modules.conversations.domain.models import Author, Channel, Contact, Conversation, Message, Mode
from assessoria.shared.infrastructure.http import rate_limit
from assessoria.shared.infrastructure.http.rate_limit import SlidingWindowLimiter
from tests.fakes import FixedClock

CLOCK = FixedClock()


def _conversation(channel: Channel) -> tuple[Conversation, Contact, Message]:
    now = CLOCK.now()
    conversation = Conversation("c_1", "c_aurora", "ct_1", channel, Mode.HUMAN, "u_carlos", now, now)
    contact = Contact("ct_1", "c_aurora", channel, "+5583999884471", "Larissa", now)
    message = Message("m_1", "c_1", "c_aurora", Author.AGENT, "Seu CPF 529.982.247-25 está ok", now)
    return conversation, contact, message


async def test_envio_externo_fica_pendente_sem_conteudo_no_log(caplog: pytest.LogCaptureFixture) -> None:
    sender = StoredOnlySender()
    with caplog.at_level(logging.INFO):
        await sender.send(*_conversation(Channel.INTERNAL))
        assert caplog.text == ""
        await sender.send(*_conversation(Channel.WHATSAPP))
    assert "whatsapp" in caplog.text and "m_1" in caplog.text
    for secret in ("529.982", "Larissa", "4471", "CPF"):
        assert secret not in caplog.text


def test_limite_por_chave_e_janela(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FixedClock()
    limiter = SlidingWindowLimiter(2, timedelta(minutes=1), clock)
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a")
    assert limiter.allow("b")
    assert limiter.allow("a", limit=5)
    clock.advance(minutes=1)
    assert limiter.allow("a")

    # Muitas chaves: esquece as que não aparecem há uma janela inteira.
    monkeypatch.setattr(rate_limit, "_MAX_KEYS", 3)
    for key in ("c", "d", "e"):
        limiter.allow(key)
    clock.advance(minutes=2)
    limiter.allow("f")
    assert set(limiter._hits) == {"f"}
