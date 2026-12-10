# Simple commands for the Enterprise Knowledge Assistant. Run `make help` to list them.
export PATH := $(HOME)/.local/bin:$(PATH)
COMPOSE := docker compose
UV := uv
LLM_MODEL ?= qwen3:8b

.DEFAULT_GOAL := help
.PHONY: help setup up up-all down run worker ui test test-all lint format eval redteam logs ps mem model wait sample-docs

help: ## Show this list
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-10s %s\n", $$1, $$2}'

setup: ## Install Python packages and create .env with random passwords
	$(UV) sync
	$(UV) run python scripts/setup_env.py

up: ## Start Qdrant, Postgres, Redis, Prometheus, Grafana
	$(COMPOSE) up -d
	@$(MAKE) --no-print-directory wait

up-all: ## Also start Langfuse (observability profile)
	$(COMPOSE) --profile observability up -d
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

run: ## Run the API on http://localhost:8000
	$(UV) run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log

worker: ## Run the ingestion worker (Step 1)
	@echo "The ingestion worker is built in Step 1."

ui: ## Run the chat screen on http://localhost:8001 (Step 5)
	@echo "The chat screen is built in Step 5."

test: ## Unit tests
	$(UV) run pytest

test-all: ## Unit + integration tests (needs `make up`)
	$(UV) run pytest -m ""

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
