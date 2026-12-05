# 0015. Observabilidade no Langfuse hospedado por nós, só com metadados

- Estado: Aceita
- Data: 2026-12-04

## Contexto

O gasto com modelos já é registrado em `llm_usage` (uma linha por tentativa) e cada atendimento em
`agent_runs`, sem texto (decisões 0003 e 0005). A tela de IA e o Painel mostram números. Faltava ver
**um atendimento como linha do tempo**: Recepção, assistentes em paralelo e revisão, com tempo e
custo de cada passo, e painéis prontos por modelo, etapa e empresa.

Forças em jogo:

- o rastreamento automático de ferramentas como o LangSmith (ou o `CallbackHandler` do Langfuse no
  LangGraph) envia a entrada e a saída de cada nó, ou seja, **o texto das conversas**, e muitas vezes
  para fora do Brasil (CLAUDE.md, regras 2, 3 e 9);
- toda chamada de modelo já passa pelo `ModelGateway`, que conhece etapa, modelo, tokens e custo;
- o SDK atual do Langfuse (5.x) usa OpenTelemetry e, por padrão, vira o provedor global de traces;
  o FastAPI tem telemetria nativa que, com o OpenTelemetry instalado, pode gravar o corpo das requisições.

## Decisão

- **Langfuse hospedado por nós** (container no perfil `observability`; em produção, na nossa
  infraestrutura). Não é um suboperador novo nem transferência internacional.
- Uma porta, `Telemetry` (`shared/domain/telemetry.py`), chamada pelo `ModelGateway` (uma observação
  por tentativa) e pelo `AgentsService` (um trace por atendimento). Sem as variáveis `LANGFUSE_*`, a
  implementação é `NoTelemetry`.
- **Só metadados**: ids, etapa, provedor, região, modelo, tokens, custo, latência, resultado e códigos
  de erro. Nunca `input`/`output`. Garantido pela porta (sem campo de texto), pelo adaptador (lista
  fechada de metadados) e pela função de mascaramento do SDK.
- **Sem rastreamento automático**: nada de `CallbackHandler` no LangGraph. O Langfuse usa um
  `TracerProvider` próprio e só exporta os spans dele; a telemetria nativa do FastAPI fica desligada.
- Empresa como `user` e conversa como `session` no Langfuse. O cliente final nunca aparece.
- A tela de IA continua lendo o `llm_usage`: o Langfuse é ferramenta interna de operação.

## Consequências

- Ganha: linha do tempo e custo por passo de cada atendimento, filtros por empresa e conversa,
  painéis prontos, sem dado pessoal saindo da nossa infraestrutura, com um ponto só de integração.
- Perde:
  - sem o texto, o Langfuse não serve para revisar **o que** o assistente respondeu (isso fica na tela
    de Conversas, com permissão e auditoria) nem para avaliações automáticas de qualidade;
  - mais seis containers para operar (web, worker, Postgres, ClickHouse, Redis, MinIO) e uns 4 GB de
    memória em desenvolvimento;
  - o custo fica em dois lugares (`llm_usage` e Langfuse), calculado pelo mesmo catálogo;
  - a dependência traz o OpenTelemetry, que precisa ficar contido (provedor próprio, FastAPI desligado).

## Quando rever

- Se a operação quiser avaliar a qualidade das respostas no Langfuse: só com texto **redigido**
  (marcadores no lugar de CPF, telefone etc.), com retenção curta e com o jurídico de acordo.
- Se o volume crescer: Langfuse gerenciado com região no Brasil, ou amostragem (`sample_rate`).
