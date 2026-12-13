.PHONY: install dev db db-roles migrate seed seed-vazio tunnel tunnel-url observability observability-down test test-unit test-all eval prompts-lock audit lint format typecheck check fuzz

install:        ## Instala as dependências (inclusive as de desenvolvimento)
	uv sync

db:             ## Sobe o Postgres local (Docker)
	docker compose up -d db

db-roles:       ## Cria o usuário da API e o das migrações no banco local que já existe (uma vez)
	docker compose exec -T db psql -v ON_ERROR_STOP=1 -q -U assessoria -d assessoria < docker/postgres/01-papeis-dev.sql
	docker compose exec -T db psql -v ON_ERROR_STOP=1 -q -U assessoria -d assessoria < docker/postgres/02-permissoes.sql

migrate:        ## Aplica as migrações
	uv run alembic upgrade head

seed:           ## Cria a Aurora com tudo da demonstração (pessoas, conversas, agentes, documentos)
	uv run python -m assessoria.scripts.seed

seed-vazio:     ## Só a empresa, o administrador, o chat do site e as chaves de IA do .env
	uv run python -m assessoria.scripts.seed --vazio

dev:            ## API com recarga automática em http://localhost:8000 (docs em /docs)
	uv run uvicorn assessoria.main:app --factory --reload --port 8000

tunnel:         ## Túnel público para o Twilio (WhatsApp); depois, make tunnel-url mostra a URL
	docker compose --profile tunnel up -d tunnel

tunnel-url:     ## A URL https://….trycloudflare.com do túnel, para o PUBLIC_API_URL do .env
	docker compose logs tunnel 2>&1 | grep -o 'https://[a-z0-9-]*[.]trycloudflare[.]com' | tail -1

observability:  ## Langfuse local (linha do tempo e custo de cada atendimento) em http://localhost:3001
	docker compose --profile observability up -d langfuse-web langfuse-worker

observability-down: ## Para o Langfuse (os dados ficam nos volumes)
	docker compose --profile observability stop langfuse-web langfuse-worker langfuse-db langfuse-clickhouse langfuse-minio langfuse-redis

test:           ## Testes com cobertura (falha abaixo de 90%)
	uv run pytest --cov

test-unit:      ## Só os testes unitários, com mínimo de 90% (o portão do PR no CI)
	uv run pytest tests/unit --cov --cov-fail-under=90

test-all:       ## Inclui a integração com Postgres (precisa de TEST_DATABASE_URL)
	TEST_DATABASE_URL=$${TEST_DATABASE_URL:-postgresql+asyncpg://assessoria:assessoria@localhost:5432/assessoria_test} uv run pytest --cov

eval:           ## Avaliação de memória da conversa e intenções (falha se algum caso que passava piorar)
	uv run pytest tests/evals -rN

prompts-lock:   ## Atualiza o prompts.lock depois de mudar um molde de prompt de propósito (decisão 0022)
	uv run python -m assessoria.scripts.prompts_lock

audit:          ## Vulnerabilidades conhecidas nas dependências do uv.lock (pip-audit, o mesmo do CI)
	scripts/auditar_dependencias.sh

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

typecheck:
	uv run mypy

check: lint typecheck test-unit test-all  ## Tudo que o CI roda

fuzz:           ## Schemathesis contra uma API descartável (porta 8001), autenticado; falha em qualquer 500. Fora do CI
	sh scripts/fuzz.sh
