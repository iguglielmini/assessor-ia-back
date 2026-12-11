"""Trava dos moldes de prompt (decisão 0022): mudou o texto fixo de uma etapa, o `prompts.lock` precisa mudar junto."""

from dataclasses import replace
from pathlib import Path

import pytest

from assessoria.scripts import prompts_lock
from assessoria.scripts.prompts_lock import read, render
from assessoria.shared.domain.llm import LlmMessage, LlmRequest
from assessoria.shared.domain.prompts import PROMPTS, PromptRegistry, fingerprint


def test_prompts_lock_bate_com_o_codigo() -> None:
    current = PROMPTS.all()
    locked = read()
    changed = {
        name: f"{locked.get(name, '(novo)')} → {version}"
        for name, version in current.items()
        if locked.get(name) != version
    }
    removed = [name for name in locked if name not in current]
    assert not changed and not removed, (
        f"Molde de prompt mudou sem atualizar o prompts.lock: {changed or removed}. "
        "Se foi de propósito, rode `make prompts-lock` e commite o arquivo junto."
    )


def test_cada_etapa_tem_molde_registrado() -> None:
    assert set(PROMPTS.all()) == {"busca", "recepcao", "assistente", "junta", "revisao", "sugestao", "leitura"}


def test_versao_muda_com_o_texto_e_nao_com_a_marca() -> None:
    request = LlmRequest("Instrução.", (LlmMessage("user", "Oi"),))
    assert fingerprint([request]) == fingerprint([replace(request, prompt="x@1", cache_key="k")])
    assert fingerprint([request]) != fingerprint([replace(request, system="Instrução nova.")])
    assert fingerprint([request]) != fingerprint([replace(request, max_tokens=99)])


def test_registro_marca_o_pedido_e_nao_entra_em_laco() -> None:
    registry = PromptRegistry()

    def build() -> LlmRequest:
        return registry.stamp("teste", LlmRequest("Instrução.", ()))

    registry.register("teste", build)
    stamped = build()
    assert stamped.prompt == f"teste@{registry.version('teste')}"
    with pytest.raises(ValueError, match="duas vezes"):
        registry.register("teste", build)


def test_arquivo_gerado_e_lido_de_volta() -> None:
    versions = {"busca": "abc", "recepcao": "def"}
    text = render(versions)
    assert text.startswith("#")
    assert dict(line.split() for line in text.splitlines() if not line.startswith("#")) == versions


def test_comando_grava_e_mostra_o_que_mudou(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # type: ignore[no-untyped-def]
    lock = tmp_path / "prompts.lock"
    monkeypatch.setattr(prompts_lock, "LOCK", lock)
    lock.write_text("busca  velha\nantigo  123\n")
    prompts_lock.main()
    out = capsys.readouterr().out
    assert "busca: velha →" in out and "antigo: removido" in out and "recepcao: (novo) →" in out
    assert prompts_lock.read(lock) == PROMPTS.all()
    prompts_lock.main()
    assert "já estava atualizado" in capsys.readouterr().out
