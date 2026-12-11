# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini README.md ./
RUN uv sync --locked --no-dev

# Mesmo Python do estágio de build: o .venv copiado aponta para o python3.13 desta imagem.
FROM python:3.13-slim-bookworm AS runtime
WORKDIR /app
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && python -m pip uninstall --yes pip \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 1000 app
COPY --from=build --chown=app:app /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
# Aplica as migrações e sobe a API.
CMD ["sh", "-c", "alembic upgrade head && uvicorn assessoria.main:app --factory --host 0.0.0.0 --port 8000 --proxy-headers"]
