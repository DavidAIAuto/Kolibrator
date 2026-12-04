API_DIR := services/api
HOST_DB_URL := postgresql+asyncpg://aether:aether_pass@localhost:5432/aether_quant

.PHONY: up down infra migrate migrate-host migrate-sql seed universe test test-integration lint psql install api web web-build types train-forex train-stocks train-sports test-all

install:
	cd $(API_DIR) && uv sync

up:
	docker compose up -d --build

infra:
	docker compose up -d db redis

down:
	docker compose down

migrate:
	docker compose run --rm api alembic upgrade head

migrate-host:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) uv run alembic upgrade head

migrate-sql:
	cd $(API_DIR) && uv run alembic upgrade head --sql

test:
	cd $(API_DIR) && uv run pytest tests/unit

test-integration:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) uv run pytest tests/integration

lint:
	cd $(API_DIR) && uv run ruff check . && uv run mypy app

psql:
	docker compose exec db psql -U aether -d aether_quant

seed:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) uv run python -m scripts.seed_instruments

universe:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) REDIS_URL=redis://localhost:6379/0 uv run python -m scripts.sync_universe

api:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) REDIS_URL=redis://localhost:6379/0 uv run uvicorn app.main:app --reload --port 8000

web:
	cd apps/web && npm run dev

web-build:
	cd apps/web && npm run typecheck && npm run lint && npm run build

types:
	cd $(API_DIR) && JWT_SECRET_KEY=x uv run python -c "import json; from app.main import app; print(json.dumps(app.openapi()))" > /tmp/aq-openapi.json
	cd apps/web && npx openapi-typescript /tmp/aq-openapi.json -o src/lib/types.generated.ts

train-forex:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) REDIS_URL=redis://localhost:6379/0 uv run python -m scripts.train_forex --backfill

train-stocks:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) REDIS_URL=redis://localhost:6379/0 uv run python -m scripts.train_stocks --backfill

train-sports:
	cd $(API_DIR) && DATABASE_URL=$(HOST_DB_URL) REDIS_URL=redis://localhost:6379/0 uv run python -m scripts.train_sports --sync

test-all:
	cd $(API_DIR) && uv run pytest tests/unit tests/guardrails -q
