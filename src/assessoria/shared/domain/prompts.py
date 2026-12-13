"""Versão dos moldes de prompt: o texto fixo de cada etapa, que é código do AssessorIA.

O prompt que vai ao modelo tem duas camadas: o **molde** (instruções, formato de saída, cabeçalhos),
igual para todas as empresas, e o **conteúdo** da empresa (assistentes, regras de conduta), que muda
quando ela publica uma versão nova dos agentes. Este módulo versiona só o molde.

Cada etapa registra uma função que monta o pedido com dados fixos e inventados (`render`). A versão é
o hash desse pedido: mudou uma palavra do molde, mudou a versão. Como os dados são sempre os mesmos,
só uma mudança no código muda o hash. O `prompts.lock`, na raiz do repositório, guarda as versões
atuais; um teste falha quando um molde muda sem o arquivo ser atualizado (`make prompts-lock`).

Cada pedido sai marcado com `nome@versão` (`LlmRequest.prompt`), e o gateway grava a marca no
`llm_usage` e na telemetria. A versão do conteúdo da empresa já fica no `agent_runs` (versão
publicada que respondeu), ligada a cada chamada pelo `run_id`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import replace

from .llm import LlmRequest

#: Tamanho da versão (hex do SHA-256). 12 caracteres bastam para não colidir entre versões de um molde.
VERSION_LENGTH = 12

Render = Callable[[], LlmRequest | Sequence[LlmRequest]]


def fingerprint(requests: Sequence[LlmRequest]) -> str:
    """Hash do que o molde define: `system`, mensagens (só o texto e o papel), schema e limites."""
    canonical = [
        {
            "system": r.system,
            "messages": [[m.role, m.text] for m in r.messages],
            "schema": r.schema,
            "max_tokens": r.max_tokens,
            "effort": str(r.effort),
        }
        for r in requests
    ]
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()[:VERSION_LENGTH]


class PromptRegistry:
    def __init__(self) -> None:
        self._renders: dict[str, Render] = {}
        self._versions: dict[str, str] = {}
        self._rendering: set[str] = set()

    def register(self, name: str, render: Render) -> None:
        if name in self._renders:
            raise ValueError(f"molde de prompt registrado duas vezes: {name}")
        self._renders[name] = render

    def version(self, name: str) -> str:
        if name not in self._versions:
            self._rendering.add(name)
            try:
                rendered = self._renders[name]()
            finally:
                self._rendering.discard(name)
            requests = [rendered] if isinstance(rendered, LlmRequest) else list(rendered)
            self._versions[name] = fingerprint(requests)
        return self._versions[name]

    def stamp(self, name: str, request: LlmRequest) -> LlmRequest:
        """Marca o pedido com `nome@versão`. Enquanto a versão é calculada, devolve o pedido como está."""
        if name in self._rendering:
            return request
        return replace(request, prompt=f"{name}@{self.version(name)}")

    def systems(self, *names: str) -> list[str]:
        """O texto de sistema das renderizações de referência dos moldes (a parte fixa das instruções).
        Serve para reconhecer uma resposta que copiou as instruções (decisão 0025)."""
        texts: list[str] = []
        for name in names:
            self._rendering.add(name)
            try:
                rendered = self._renders[name]()
            finally:
                self._rendering.discard(name)
            texts += [r.system for r in ([rendered] if isinstance(rendered, LlmRequest) else rendered)]
        return texts

    def all(self) -> dict[str, str]:
        """Todas as versões, em ordem de nome (o conteúdo do `prompts.lock`)."""
        return {name: self.version(name) for name in sorted(self._renders)}


#: O registro único. Cada módulo registra os moldes dele ao ser importado.
PROMPTS = PromptRegistry()
