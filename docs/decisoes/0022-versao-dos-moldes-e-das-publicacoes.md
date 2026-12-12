# 0022. Versão dos moldes de prompt e das publicações dos agentes

- Estado: Aceita
- Data: 2026-12-11

## Contexto

O prompt que vai ao modelo tem duas camadas: o **molde** (texto fixo do código, igual para todas as
empresas) e o **conteúdo** que cada empresa cadastra (assistentes, regras de conduta, encaminhamento).
Uma mudança de comportamento do agente pode vir de qualquer uma das duas, e nenhum teste comum percebe
uma frase alterada num prompt. As publicações dos agentes já eram fotos imutáveis e numeradas, mas
não havia como ver o histórico, comparar, voltar uma versão, excluir um assistente nem descartar o
rascunho. O levantamento do fluxo está em `docs/fluxos/agentes.md`.

## Decisão

**Moldes.**
- Cada etapa registra uma função que monta o pedido com dados fixos e inventados
  (`shared/domain/prompts.py`). A versão é o hash do `system`, das mensagens, do schema e dos limites.
- Cada pedido sai marcado com `nome@versão`; o gateway grava a marca no `llm_usage.prompt` e na
  telemetria.
- O `prompts.lock` guarda as versões atuais. Um teste falha se um molde mudar sem o arquivo ser
  atualizado (`make prompts-lock`), então toda mudança de prompt aparece no diff do PR.

**Conteúdo da empresa.**
- A versão publicada já fica no `agent_runs.version`; cada chamada se liga a ela pelo `run_id`.
- **Excluir assistente:** nunca publicado, some na hora; publicado, fica marcado (`removed_at`) e sai
  na próxima publicação. Dá para desfazer antes. Não se exclui o único ativo.
- **Descartar o rascunho:** o rascunho volta a ser igual à última publicação.
- **Histórico:** a lista de publicações com o que cada uma mudou em relação à anterior, e cada
  publicação inteira para comparar.
- **Restaurar:** a versão escolhida é carregada **no rascunho**. Nada muda no atendimento até alguém
  colocar no ar, o que gera uma versão nova com o conteúdo antigo. O histórico nunca é reescrito.
- Publicação simultânea com o mesmo número vira `409 publish_conflict`, com mensagem clara.

## Consequências

- Ganha: qualquer mudança de comportamento se liga a uma versão do molde ou a uma publicação.
- Ganha: a empresa recupera uma configuração que funcionava sem refazer à mão.
- Perde: quem muda um prompt precisa rodar `make prompts-lock`; é o objetivo, mas é um passo a mais.
- Os dados fixos de cada molde cobrem os ramos com mais texto; um ramo de texto que só aparece com um
  dado diferente precisa entrar no `render` para mudar a versão.
- Restaurar apaga assistente novo do rascunho que nunca foi ao ar; a tela precisa avisar antes.

## Quando rever

Se surgir edição simultânea frequente (trava otimista por versão do rascunho) ou se a empresa precisar
publicar um assistente sozinho, sem o conjunto.
