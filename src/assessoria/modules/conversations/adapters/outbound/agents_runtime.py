"""O atendimento automático das conversas pelos agentes publicados (módulo `agents`).

Traduz o que o módulo de conversas entrega (mensagens com autor) para o que os agentes esperam
(linhas de cliente e de assistente) e o resultado de volta para um `AgentReply`. Os textos já
chegam redigidos: o `CustomerChatService` desfaz os marcadores depois.
"""

from __future__ import annotations

from assessoria.modules.agents.application.ports import TurnLine
from assessoria.modules.agents.application.service import AgentsService
from assessoria.modules.agents.domain.models import HandoffKind
from assessoria.modules.conversations.application.ports import AgentInput, AgentReply
from assessoria.modules.conversations.domain.models import Author, HandoffReason


class PublishedAgentsRuntime:
    def __init__(self, agents: AgentsService) -> None:
        self._agents = agents

    async def reply(self, data: AgentInput) -> AgentReply:
        history = [TurnLine("customer" if m.author is Author.CUSTOMER else "assistant", m.text) for m in data.history]
        answer = await self._agents.answer(data.company_id, data.conversation_id, history, data.text, data.state)
        reason = None
        if answer.handoff is HandoffKind.CUSTOMER_ASKED:
            reason = HandoffReason.CUSTOMER_REQUESTED
        elif answer.handoff is HandoffKind.RULE_MATCH:
            # Separado no Painel: a empresa vê quantas conversas as regras dela mandaram para a equipe.
            reason = HandoffReason.RULE
        elif answer.handoff in (HandoffKind.INJECTION, HandoffKind.LEAK):
            # A equipe vê na fila que houve tentativa de manipulação (decisão 0025).
            reason = HandoffReason.SECURITY
        elif answer.handoff is HandoffKind.RULES:
            reason = HandoffReason.OTHER
        elif answer.handoff is not None:
            reason = HandoffReason.NO_ANSWER
        return AgentReply(
            answer.text,
            answer.label,
            handoff_reason=reason,
            handoff_note=answer.handoff_label,
            state_update=answer.memory,
            run_id=answer.run_id,
        )
