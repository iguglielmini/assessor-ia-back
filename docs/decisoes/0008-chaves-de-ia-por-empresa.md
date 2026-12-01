# 0008. Chaves dos provedores de IA por empresa

- Estado: Aceita
- Data: 2026-12-01

## Contexto

Um comentário no front diz que as chaves dos provedores são "da plataforma". O `CLAUDE.md` diz que "a
escolha de provedor é da empresa". No MVP, o administrador pertence à empresa (um painel por
empresa) e não existe um administrador global da plataforma.

## Decisão

- Chaves, modelo por etapa e orçamento são guardados **por empresa** (`ai_provider_keys`,
  `ai_stages`, `ai_budgets`).
- A chave é validada no provedor antes de salvar (listar modelos), fica cifrada e volta para a tela
  só mascarada (`prefixo••••últimos 4`).
- Em desenvolvimento, o seed conecta à Aurora as chaves que estiverem no `.env`
  (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`).

## Consequências

- Ganha: o custo de cada empresa fica separado desde o início; uma empresa pode usar a própria conta
  do provedor.
- Perde: se a plataforma quiser uma conta única de IA para todas as empresas, as chaves precisam
  passar a ser globais.

## Quando rever

Quando existir o administrador global da plataforma (pendência no `ARCHITECTURE.md`).
