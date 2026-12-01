.PHONY: install dev db migrate seed seed-vazio test test-all lint format typecheck check

install:        ## Instala as dependências (inclusive as de desenvolvimento)
	uv sync

db:             ## Sobe o Postgres local (Docker)
	docker compose up -d db

migrate:        ## Aplica as migrações
	uv run alembic upgrade head

seed:           ## Cria a Aurora com tudo da demonstração (pessoas, conversas, agentes, documentos)
	uv run python -m assessoria.scripts.seed

seed-vazio:     ## Só a empresa, o administrador, o chat do site e as chaves de IA do .env
	uv run python -m assessoria.scripts.seed --vazio

dev:            ## API com recarga automática em http://localhost:8000 (docs em /docs)
	uv run uvicorn assessoria.main:app --factory --reload --port 8000

test:           ## Testes com cobertura (falha abaixo de 90%)
	uv run pytest --cov

test-all:       ## Inclui a integração com Postgres (precisa de TEST_DATABASE_URL)
	TEST_DATABASE_URL=$${TEST_DATABASE_URL:-postgresql+asyncpg://assessoria:assessoria@localhost:5432/assessoria_test} uv run pytest --cov

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

typecheck:
	uv run mypy

check: lint typecheck test-all  ## Tudo que o CI roda
