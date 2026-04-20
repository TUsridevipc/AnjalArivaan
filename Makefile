# AnjalArivaan — developer Makefile
# One-stop commands for the local dev loop.

SHELL := /bin/bash
COMPOSE := docker compose -f infra/docker-compose.yml

# Use the venv's Python if one is active, else fall back to `python3`.
# Invoking tools as `$(PYTHON) -m <tool>` (rather than calling `alembic`
# bare) gives a readable "No module named alembic" instead of the cryptic
# shell-level `command not found` when deps aren't installed yet.
PYTHON ?= python3

.PHONY: help install up down logs ps clean \
        backend-install backend-test backend-lint backend-run backend-migrate \
        frontend-install frontend-test frontend-lint frontend-run frontend-build \
        test lint seed seed-admin

help: ## Show this help
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z0-9_.-]+:.*?## / {printf "  \033[36m%-24s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ---------------------------------------------------------------------------
# Docker Compose — shared infra
# ---------------------------------------------------------------------------
up: ## Start all supporting services (postgres, redis, minio, qdrant)
	$(COMPOSE) up -d postgres redis minio qdrant mailhog minio-setup

up-all: ## Start everything incl. backend + frontend
	$(COMPOSE) up -d

down: ## Stop all containers
	$(COMPOSE) down

logs: ## Tail logs from all services
	$(COMPOSE) logs -f

ps: ## Show running containers
	$(COMPOSE) ps

clean: ## Stop + wipe volumes (DESTRUCTIVE)
	$(COMPOSE) down -v

# ---------------------------------------------------------------------------
# Backend
# ---------------------------------------------------------------------------
backend-install: ## Install backend Python deps
	cd backend && pip install -r requirements.txt -r requirements-dev.txt

backend-migrate: ## Run alembic migrations
	@cd backend && $(PYTHON) -c "import alembic" 2>/dev/null || { \
	  echo "\033[31m✗ alembic is not installed in $$($(PYTHON) -c 'import sys;print(sys.executable)')\033[0m"; \
	  echo "  Fix one of:"; \
	  echo "    1. Docker (recommended): 'make up-all' (runs migrations on boot), or"; \
	  echo "       'docker compose -f infra/docker-compose.yml exec backend alembic upgrade head'"; \
	  echo "    2. Bare metal: 'cd backend && python3 -m venv .venv && source .venv/bin/activate && make backend-install'"; \
	  exit 1; \
	}
	cd backend && $(PYTHON) -m alembic upgrade head

backend-test: ## Run backend test suite
	cd backend && pytest -v

backend-lint: ## Lint + type-check backend
	cd backend && ruff check app tests && mypy app

backend-run: ## Run backend (uvicorn with reload)
	cd backend && uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

backend-cov: ## Run tests with coverage report
	cd backend && pytest --cov=app --cov-report=term-missing

# ---------------------------------------------------------------------------
# Frontend
# ---------------------------------------------------------------------------
frontend-install: ## Install frontend npm deps
	cd frontend && npm install

frontend-test: ## Run frontend tests
	cd frontend && npm test

frontend-lint: ## Lint + type-check frontend
	cd frontend && npm run lint && npm run typecheck

frontend-run: ## Run Next.js dev server
	cd frontend && npm run dev

frontend-build: ## Production build
	cd frontend && npm run build

# ---------------------------------------------------------------------------
# Umbrella targets
# ---------------------------------------------------------------------------
install: backend-install frontend-install ## Install everything

test: backend-test frontend-test ## Run all tests

lint: backend-lint frontend-lint ## Lint everything

seed: ## Load demo data (wraps seed-admin for now; add demo data later)
	cd backend && $(PYTHON) -m app.workers.seed

seed-admin: ## Ensure a super-admin exists (idempotent; reads SEED_ADMIN_* env)
	cd backend && $(PYTHON) -m app.cli.seed_admin

# Run the seeder inside the backend container (use after `make up-all`).
seed-admin-docker: ## Run seed-admin inside the running backend container
	$(COMPOSE) exec backend python -m app.cli.seed_admin

# Run the test suite inside the backend container. The prod image only
# installs `requirements.txt`, so we pip-install `requirements-dev.txt`
# (pytest etc.) on the fly — idempotent, cached after the first run.
backend-test-docker: ## Run backend tests inside the running backend container
	$(COMPOSE) exec backend sh -c "pip install -q -r requirements-dev.txt && pytest -v"

# Rotate the seeded admin's password to whatever is in SEED_ADMIN_PASSWORD.
# Rebuilds + recreates the backend container first so new dependencies
# (e.g. bcrypt after a requirements.txt bump) and new env vars both apply.
seed-admin-reset-docker: ## Force-reset admin password (rebuild + recreate backend, reset=true)
	$(COMPOSE) up -d --build --force-recreate backend
	$(COMPOSE) exec -e SEED_ADMIN_RESET_PASSWORD=true backend python -m app.cli.seed_admin

.DEFAULT_GOAL := help
