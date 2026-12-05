# 0010. Catálogo de modelos versionado e modelos padrão das etapas

- Estado: Aceita; as etapas padrão foram substituídas pela 0016
- Data: 2026-12-01

## Contexto

A tela de IA mostra os modelos de cada provedor, o custo estimado por mil conversas, e deixa
escolher o principal e o reserva de cada etapa. O mock do front usava nomes de modelos antigos. Os
preços mudam sem aviso.

## Decisão

- O catálogo fica em código (`modules/ai/domain/catalog.py`), com os **ids reais** dos modelos e os
  preços conferidos nas páginas dos provedores, versionados por data (`PRICE_VERSION`). Cada linha
  de `llm_usage` guarda a versão usada no cálculo.
- Etapas padrão de uma empresa nova:
  - Recepção e Assistentes: `claude-opus-5-5`, com `gpt-6.2-sol` de reserva;
  - leitura de imagens: `claude-opus-5-5`;
  - vetores de busca: `text-embedding-3-small` (a Anthropic não tem embeddings).
- Nos modelos Claude que aceitam, a reserva do próprio servidor da Anthropic para recusas por
  segurança fica ligada (`fallbacks: "default"`); a reserva entre provedores continua sendo do
  `ModelGateway`.

## Consequências

- Ganha: o custo é calculado no backend com preço conhecido e rastreável; a empresa troca de modelo
  na tela, sem deploy.
- Perde: atualizar preço ou incluir modelo exige mudar o código; o padrão em Opus prioriza qualidade
  e custa mais que Haiku ou Sonnet.
- No ambiente de desenvolvimento, a conta da OpenAI estava sem crédito, e a etapa de vetores foi
  trocada para `gemini-embedding-2` pela tela.

## Quando rever

- Conferir preços e ids antes de produção e a cada mudança dos provedores.
- Se o custo pesar, medir a qualidade da Recepção com um modelo menor (Haiku ou Sonnet) antes de
  trocar o padrão.
