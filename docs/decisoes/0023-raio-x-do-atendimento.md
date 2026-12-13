# 0023. Raio-x do atendimento na conversa

- Estado: Aceita
- Data: 2026-12-12

## Contexto

Cada atendimento já é gravado em `agent_runs`: versão no ar, resultado, encaminhamento, assuntos com
a certeza de cada um, documentos citados e demora. Cada chamada ao modelo fica em `llm_usage`, com
custo, etapa e versão do prompt (decisão 0022). O Langfuse mostra isso para quem opera a plataforma,
mas quem administra a empresa não tinha como responder, olhando uma conversa, por que o bot respondeu
daquele jeito. A resposta do bot também não sabia de qual atendimento tinha saído.

## Decisão

- A mensagem do bot guarda o atendimento que a produziu (`messages.run_id`, migração 0017). As
  mensagens antigas ficam sem e não têm raio-x.
- `GET /reports/conversations/{id}/runs` devolve, para as respostas ligadas a um atendimento: versão,
  resultado, encaminhamento, assuntos com a certeza, documentos citados (nome e base), demora, custo,
  tokens e cada chamada ao modelo (etapa, molde, modelo, demora, custo, se foi o reserva, erro).
- **Só metadados.** Nem o texto do cliente nem o trecho do documento usado. O documento aparece pelo
  nome, com link para a base dele. É a mesma regra do Langfuse (decisão 0015).
- **Só para quem edita os agentes** (`agents:manage`). O atendente vê a conversa, não o funcionamento
  por dentro.
- O leitor fica no módulo do Painel (`reports`), que já lê as tabelas dos outros módulos só para consulta.

## Consequências

- O administrador entende uma resposta sem abrir o Langfuse e sem acesso à infraestrutura.
- O documento apagado depois do atendimento aparece sem nome ("documento removido").
- Conversas atendidas antes da migração não mostram nada; não vale a pena reconstruir pela hora.

## Quando rever

Se o cliente precisar ver o trecho usado para corrigir a base, entra como opção da empresa, com o
trecho redigido e o acesso registrado na auditoria.
