# AssessorIA API

Backend do AssessorIA: atendimento multi-agente para qualquer tipo de empresa, em **Python 3.13 +
FastAPI**, com **arquitetura hexagonal por módulo**. Veja [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Rodando local

Pré-requisitos: [uv](https://docs.astral.sh/uv/) e Docker (para o Postgres).

```bash
cp .env.example .env
make install     # dependências
make db          # Postgres com pgvector em localhost:5432
make migrate     # cria as tabelas
make seed        # Aurora Calçados: pessoas, chat do site, conversas, agentes, bases e documentos
                 # ou: make seed-vazio (só a empresa, o administrador, o chat do site e as chaves de IA do .env)
make dev         # http://localhost:8000 (documentação em /docs)
```

Para ligar o front nesta API, no `.env.local` do front:

```
API_URL=http://localhost:8000
NEXT_PUBLIC_API_MOCK=false
```

## Pessoas de demonstração (`make seed`)

| E-mail | Senha | Perfil |
|---|---|---|
| admin@assessoria.example | `demoAdmin` | Administrador |
| marina@auroracalcados.com.br | `demo` | Gerente |
| bianca@auroracalcados.com.br | `demo` | Gerente |
| carlos@auroracalcados.com.br | `demo` | Funcionário |
| diego@auroracalcados.com.br | `vemo-4827-tasu` | Funcionário no primeiro acesso |
| paula@auroracalcados.com.br | `demo` | Funcionária desativada |

O seed recusa rodar com `ENVIRONMENT=production`.

O seed também cria o chat do site da Aurora: o widget usa a chave `wk_aurora_demo` e aceita
chamadas de `http://localhost:3000` e `http://localhost:5173`.

## Agentes e provedores de IA

O seed cria a Recepção e três assistentes da Aurora (Vendas e Trocas no ar, na versão 1).
Para o atendimento responder de verdade, a Aurora precisa de pelo menos uma chave de provedor:

- pela tela **Inteligência artificial** (entre como administrador), ou
- em desenvolvimento, colocando `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` ou `GEMINI_API_KEY` no `.env` antes do `make seed`.

As chaves ficam cifradas no banco e a tela só mostra os 4 últimos caracteres. Sem nenhuma chave, o
widget responde que vai chamar alguém e a conversa vai para a fila. Os testes nunca chamam um
provedor de verdade.

## Conhecimento

O seed cria as bases da Aurora e documentos escritos (preços, frete, trocas, promoções). Ao subir, a API
lê cada documento, divide em trechos e gera os vetores de busca. Para isso, a Aurora precisa de uma chave
da **OpenAI ou do Gemini** (a Anthropic não tem embeddings); sem ela, o documento fica com erro e dá para
reprocessar na tela depois de conectar. CPF e cartão nunca viram trecho.

## Chaves de privacidade

Mensagens, nomes e identificadores dos clientes ficam cifrados no banco. Em produção, defina
`FIELD_CIPHER_KEY` e `BLIND_INDEX_KEY` (diferentes entre si; veja o `.env.example` para gerar).
Sem elas, a API não sobe em produção. Em desenvolvimento são usadas chaves fixas.

**Atenção:** trocar essas chaves (ou passar a defini-las no `.env`) deixa ilegível o que já foi cifrado com as
anteriores. Em desenvolvimento, recrie o banco e rode `make migrate` e `make seed` de novo.

## Produção

Antes do primeiro deploy, leia [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#deploy-em-produção-obrigatório).
Dois itens são obrigatórios e a API não avisa quando faltam:

- `FORWARDED_ALLOW_IPS` com o endereço do servidor do Next. Sem ele, o limite de tentativas de login conta
  todos os visitantes como um IP só, e poucas senhas erradas bloqueiam o login de todo mundo.
- No Cloud Run, `GET /ready` como startup e readiness probe, e `GET /health` como liveness.

## Comandos

| Comando | O que faz |
|---|---|
| `make test` | testes com cobertura (falha abaixo de 90%) |
| `make test-all` | inclui a integração com Postgres (`TEST_DATABASE_URL`, banco descartável) |
| `make lint` / `make format` | Ruff |
| `make typecheck` | mypy em modo estrito |
| `make eval` | memória da conversa e intenções pelo atendimento inteiro; falha se algum caso piorar |
| `make audit` | vulnerabilidades conhecidas nas dependências do `uv.lock` (pip-audit, o mesmo do CI) |
| `make check` | lint, tipos e todos os testes (o que o CI roda antes da imagem) |

## CI e segurança da pipeline

O CI (`.github/workflows/ci.yml`) roda em todo PR, em todo push na `main` e toda segunda às 9h17 UTC
(6h17 em Fortaleza), do erro mais barato para o mais caro:

```text
qualidade ─┬─> docker (build → scan com Trivy → /health) ──> testes
           └─> memoria (make eval)
dependencias (pip-audit), em paralelo
```

| Camada | O que faz |
|---|---|
| **Dependabot** (`.github/dependabot.yml`) | toda semana, PRs para pacotes Python, actions e imagens base do `Dockerfile` |
| **pip-audit** (job `dependencias`, `make audit`) | falha se uma dependência travada no `uv.lock` tem vulnerabilidade com correção |
| **Trivy** (job `docker`) | falha se a imagem tem vulnerabilidade CRITICAL ou HIGH com correção; o relatório vai para a aba Security |

Regras para quem mexe no CI:

- Toda action entra fixada pelo **SHA completo do commit**, com a versão em comentário
  (`uses: dono/action@<sha> # vX.Y.Z`). Tag pode ser reapontada; SHA, não.
- Vulnerabilidade se corrige atualizando. Exceção só no `.pip-audit-ignore` ou no `.trivyignore`, **com
  motivo e data de revisão** (a exceção vence na data e o job volta a falhar).

O que fazer quando um desses jobs falha está em
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#segurança-na-pipeline), e o porquê em
[`docs/decisoes/0019`](docs/decisoes/0019-seguranca-da-pipeline.md).
