# Simple commands for the Enterprise Knowledge Assistant. Run `make help` to list them.
export PATH := $(HOME)/.local/bin:$(PATH)
COMPOSE := docker compose
UV := uv
LLM_MODEL ?= qwen3:8b

.DEFAULT_GOAL := help
.PHONY: help setup up up-all down run worker ui test test-all test-worker lint format eval redteam logs ps mem model wait sample-docs migrate ingest documents index reindex search

help: ## Show this list
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-10s %s\n", $$1, $$2}'

setup: ## Install Python packages and create .env with random passwords
	$(UV) sync
	$(UV) run python scripts/setup_env.py

up: ## Start Qdrant, Postgres, Redis, Prometheus, Grafana and the ingestion worker
	$(COMPOSE) up -d --build
	@$(MAKE) --no-print-directory wait

up-all: ## Also start Langfuse (observability profile)
	$(COMPOSE) --profile observability up -d --build
	@$(MAKE) --no-print-directory wait

down: ## Stop all Docker services (data is kept)
	$(COMPOSE) --profile observability down

wait: ## Wait until every running container is healthy
	@for i in $$(seq 1 60); do \
	  if ! $(COMPOSE) ps -a --format '{{.Status}}' | grep -qE 'starting|unhealthy|Restarting|Exited'; then echo "All services healthy."; exit 0; fi; \
	  sleep 3; \
	done; echo "Some services are not healthy:"; $(COMPOSE) ps; exit 1

model: ## Download the AI model into Ollama
	ollama pull $(LLM_MODEL)

migrate: ## Create/update the database tables (Alembic)
	$(UV) run alembic upgrade head

run: migrate ## Run the API on http://localhost:8000
	$(UV) run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log

worker: ## (Re)build and start the ingestion worker in Docker, then follow its logs
	$(COMPOSE) up -d --build worker
	$(COMPOSE) logs -f --tail=50 worker

DIR ?= sample_docs
ingest: migrate ## Upload every file in DIR (default sample_docs) via the worker, then index them
	$(UV) run python scripts/ingest_folder.py $(DIR)
	@$(MAKE) --no-print-directory index

index: migrate ## Chunk + embed new/changed documents into Qdrant (safe to repeat)
	$(UV) run python scripts/index_documents.py

reindex: migrate ## Re-index every document into Qdrant
	$(UV) run python scripts/index_documents.py --all

# Q and ROLE are read by the shell, so questions may contain quotes and apostrophes.
export Q ROLE
search: ## Show the top 5 passages for a question: make search Q="..." (no Q: type questions)
	@$(UV) run python scripts/search.py $${ROLE:+--role "$$ROLE"} "$$Q"

documents: ## Show every stored document and its status
	$(UV) run python scripts/ingest_folder.py --list

ui: ## Run the chat screen on http://localhost:8001 (Step 5)
	@echo "The chat screen is built in Step 5."

test: ## Unit tests
	$(UV) run pytest

test-all: ## Unit + integration tests, and OCR tests inside the worker (needs `make up`)
	$(UV) run pytest -m ""
	@$(MAKE) --no-print-directory test-worker

test-worker: ## Run the OCR and parser tests inside the worker container (it has Tesseract)
	$(COMPOSE) run --rm --no-deps -v ./tests:/app/tests:ro -v ./sample_docs:/app/sample_docs:ro \
	  -v ./pyproject.toml:/app/pyproject.toml:ro worker \
	  python -m pytest -p no:cacheprovider -q tests/unit/test_parsers_tables.py

lint: ## Check code style
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format: ## Fix code style
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

sample-docs: ## Rebuild the fictional Northwind documents in sample_docs/
	$(UV) run python scripts/make_sample_docs.py

eval: ## Run evaluation and quality gate (Step 8)
	@echo "Evaluation is built in Step 8."

redteam: ## Run red-team attacks (Step 6)
	@echo "Red-team tests are built in Step 6."

logs: ## Follow logs of the Docker services
	$(COMPOSE) logs -f --tail=100

ps: ## Show Docker services and their health
	$(COMPOSE) ps

mem: ## Show memory used by each Docker service and by Ollama
	@docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}'
	@ollama ps
