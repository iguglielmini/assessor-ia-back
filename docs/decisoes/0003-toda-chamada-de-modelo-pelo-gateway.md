# 0003. Toda chamada de modelo passa pelo `ModelGateway`

- Estado: Aceita
- Data: 2026-12-01

## Contexto

Vários módulos usam modelo: a Recepção, os especialistas, a leitura de imagem dos documentos e os
vetores de busca. Cada empresa escolhe o modelo principal e o reserva de cada etapa, tem um
orçamento mensal e precisa ver quanto gastou e para onde os dados foram (transferência
internacional, LGPD).

## Decisão

- Os módulos pedem pela porta **`LanguageModel`** (`shared/domain/llm.py`), dizendo a etapa
  (`router`, `specialists`, `ocr`, `embeddings`) num `CallContext`. Nunca chamam um provedor direto.
- O **`ModelGateway`** (`modules/ai/application/gateway.py`) lê a configuração da empresa e:
  - tenta o modelo principal e, se falhar, demorar demais ou o provedor estiver sem chave, o reserva;
  - com o orçamento estourado e `onLimit = downgrade`, usa o modelo mais barato da etapa;
  - grava cada tentativa em `llm_usage`: etapa, provedor, região, modelo, tokens, latência, se foi
    reserva, erro, custo em reais, versão da tabela de preços e cotação. **Nunca o texto.**
- Os erros dos provedores viram um código curto (`timeout`, `rate_limited`, `quota_exceeded`,
  `refused`…), nunca o conteúdo.

## Consequências

- Ganha: uma regra só para reserva, orçamento e registro de custo; trocar o modelo de uma etapa na
  tela vale na hora; o Painel e a tela de IA saem dos mesmos registros.
- Perde: uma leitura de configuração por chamada (barata, mas existe). Recursos específicos de um
  provedor só entram se couberem no contrato comum (`LlmRequest`).

## Quando rever

Se uma etapa precisar de um recurso que só um provedor tem (por exemplo, ferramentas do servidor),
o contrato `LlmRequest` ganha um campo opcional, em vez de a etapa chamar o provedor direto.
