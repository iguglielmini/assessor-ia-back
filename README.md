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
make seed        # Aurora Calçados e as pessoas de demonstração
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
| italo.guglielmini@gmail.com | `demoAdmin` | Administrador |
| marina@auroracalcados.com.br | `demo` | Gerente |
| bianca@auroracalcados.com.br | `demo` | Gerente |
| carlos@auroracalcados.com.br | `demo` | Funcionário |
| diego@auroracalcados.com.br | `vemo-4827-tasu` | Funcionário no primeiro acesso |
| paula@auroracalcados.com.br | `demo` | Funcionária desativada |

O seed recusa rodar com `ENVIRONMENT=production`.

## Comandos

| Comando | O que faz |
|---|---|
| `make test` | testes com cobertura (falha abaixo de 90%) |
| `make test-all` | inclui a integração com Postgres (`TEST_DATABASE_URL`, banco descartável) |
| `make lint` / `make format` | Ruff |
| `make typecheck` | mypy em modo estrito |
| `make check` | tudo que o CI roda |
