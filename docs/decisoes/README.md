# Decisões de arquitetura

Cada arquivo registra **uma** decisão: o contexto, o que foi decidido, o que se ganha e o que se
perde, e quando vale rever. O `docs/ARCHITECTURE.md` descreve **como** o sistema é; aqui fica
**por que** ele é assim.

Uma decisão não é apagada quando muda: ela ganha o estado "Substituída por NNNN" e uma nova decisão
explica a mudança. Assim dá para entender o histórico.

| Nº | Decisão | Estado |
|---|---|---|
| [0001](0001-hexagonal-por-modulo.md) | Arquitetura hexagonal por módulo, em fatias verticais | Aceita |
| [0002](0002-sdks-oficiais-e-langgraph-sem-langchain.md) | SDKs oficiais dos provedores e LangGraph só para orquestrar, sem LangChain | Aceita |
| [0003](0003-toda-chamada-de-modelo-pelo-gateway.md) | Toda chamada de modelo passa pelo `ModelGateway` | Aceita |
| [0004](0004-rag-com-pgvector-no-postgres.md) | Busca nos documentos (RAG) com pgvector no próprio Postgres | Aceita |
| [0005](0005-privacidade-por-padrao.md) | Privacidade por padrão: redigir antes do modelo e cifrar em repouso | Aceita |
| [0006](0006-dado-pessoal-nos-documentos.md) | CPF e cartão sempre redigidos nos documentos; contato da empresa fica | Aceita |
| [0007](0007-processamento-de-documentos-dentro-da-api.md) | Processamento de documentos em segundo plano dentro da API | Aceita |
| [0008](0008-chaves-de-ia-por-empresa.md) | Chaves dos provedores de IA por empresa | Aceita |
| [0009](0009-custo-em-reais-pela-ptax-do-dia.md) | Custo em reais pela PTAX de venda do dia | Aceita |
| [0010](0010-modelos-padrao-e-catalogo.md) | Catálogo de modelos versionado e modelos padrão das etapas | Aceita; etapas padrão substituídas pela 0016 |
| [0011](0011-roteamento-pelo-conteudo-e-regras-de-conduta.md) | Recepção olha o conteúdo das bases; regras de conduta com revisão | Aceita |
| [0012](0012-telegram-por-leitura-continua.md) | Telegram lido por `getUpdates` dentro da API, não por webhook | Aceita |
| [0013](0013-whatsapp-por-webhook-com-resposta-em-segundo-plano.md) | WhatsApp pelo Sandbox do Twilio: webhook assinado, resposta em segundo plano, túnel | Aceita |
| [0014](0014-avisos-de-transbordo-por-consulta-e-sem-conteudo.md) | Avisos de transbordo por consulta periódica, deduzidos do estado e sem conteúdo | Aceita |
| [0015](0015-observabilidade-no-langfuse-so-com-metadados.md) | Observabilidade no Langfuse hospedado por nós, só com metadados | Aceita |
| [0016](0016-padrao-rapido-e-economico-para-empresa-nova.md) | Padrão rápido e econômico para empresa nova; a tela de IA decide | Aceita |
| [0017](0017-nenhuma-imagem-ou-arquivo-do-cliente.md) | Nenhuma imagem ou arquivo do cliente é lido, baixado, guardado ou mostrado | Aceita |
| [0018](0018-audio-do-cliente-transcrito-e-descartado.md) | Áudio do cliente é transcrito e descartado; ouvir o áudio fica para a mídia guardada | Aceita |
| [0019](0019-seguranca-da-pipeline.md) | Segurança da pipeline: actions por SHA, pip-audit, Trivy e Dependabot | Aceita |
| [0020](0020-limite-de-tentativas-de-login.md) | Limite de tentativas de login por e-mail e por IP, no Postgres | Aceita |
| [0021](0021-busca-hibrida-com-termos-em-hmac.md) | Busca híbrida: vetor e palavra-chave com termos em HMAC, juntos por RRF | Aceita |
| [0022](0022-versao-dos-moldes-e-das-publicacoes.md) | Versão dos moldes de prompt e das publicações dos agentes | Aceita |
| [0023](0023-raio-x-do-atendimento.md) | Raio-x do atendimento na conversa | Aceita |
| [0024](0024-qualidade-e-avisos.md) | Qualidade por assistente, números por versão e avisos | Aceita |
| [0025](0025-protecao-contra-prompt-injection.md) | Proteção contra prompt injection | Aceita |

## Modelo para uma decisão nova

Copie e numere em sequência (`0011-titulo-curto.md`):

```markdown
# NNNN. Título no infinitivo ou como afirmação

- Estado: Proposta | Aceita | Substituída por NNNN
- Data: AAAA-MM-DD

## Contexto
O problema e as forças em jogo (o que pesa a favor e contra).

## Decisão
O que foi decidido, em uma ou duas frases, e como fica no código.

## Consequências
O que se ganha e o que se perde, sem esconder o custo.

## Quando rever
O que mudaria a decisão.
```
