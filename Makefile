# Simple commands for the Enterprise Knowledge Assistant. Run `make help` to list them.
export PATH := $(HOME)/.local/bin:$(PATH)
COMPOSE := docker compose
UV := uv
LLM_MODEL ?= qwen3:8b

.DEFAULT_GOAL := help
.PHONY: help setup up up-all langfuse-off down run worker ui test test-all test-worker lint format eval eval-full eval-accept eval-focus eval-points sweep dspy promptfoo redteam logs ps mem model wait sample-docs migrate ingest documents index reindex search seed-users create-user demo-retrieval ask demo-answers dashboards demo-monitoring logins metrics demo-cleanup \
	backup backups restore-check restore loadtest loadtest-api security ci-check ci-accept \
	remove-document disable-user \
	prod-build prod-up prod-up-local prod-down prod-ps prod-logs prod-backup prod-restore-check prod-restore prod-rollback prod-versions \
	share share-stop share-status share-check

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

langfuse-off: ## Stop only Langfuse (frees ~3 GB; traces are kept, `make up-all` starts it again)
	$(COMPOSE) stop langfuse-web langfuse-worker clickhouse minio

down: ## Stop all Docker services (data is kept)
	$(COMPOSE) --profile observability down

# Running containers must be healthy; a stopped container only counts for the services
# `make up` starts (Langfuse stopped by `make langfuse-off` is not a failure).
wait: ## Wait until every running container is healthy
	@core="$$($(COMPOSE) config --services)"; for i in $$(seq 1 60); do \
	  if ! { $(COMPOSE) ps --format '{{.Status}}'; $(COMPOSE) ps -a --format '{{.Status}}' $$core; } \
	    | grep -qE 'starting|unhealthy|Restarting|Exited'; then echo "All services healthy."; exit 0; fi; \
	  sleep 3; \
	done; echo "Some services are not healthy:"; $(COMPOSE) ps -a; exit 1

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

# Q, USER and ROLE are read by the shell, so questions may contain quotes and apostrophes.
# USER is the demo user to search as. It defaults to hr_manager (the shell's own $$USER is ignored).
SEARCH_USER := $(if $(filter command line,$(origin USER)),$(USER),hr_manager)
export Q ROLE SEARCH_USER
search: ## Passages a user gets: make search Q="..." USER=staff_member (no Q: type questions; ROLE=x: raw preview)
	@if [ -n "$$ROLE" ]; then $(UV) run python scripts/search.py --role "$$ROLE" "$$Q"; \
	else $(UV) run python scripts/search.py --user "$$SEARCH_USER" "$$Q"; fi

seed-users: migrate ## Create the demo users (hr_manager, staff_member) with demo passwords; safe to repeat
	$(UV) run python scripts/seed_users.py

# DEPTS, not DEPARTMENTS: make puts command-line variables in the environment, and DEPARTMENTS
# would override the `departments` setting. The password is asked for (hidden).
create-user: migrate ## Create/update a user: make create-user NAME=alex ROLES=hr DEPTS=HR,General
	@$(UV) run python scripts/create_user.py "$(NAME)" --roles "$(ROLES)" --departments "$(DEPTS)"

disable-user: migrate ## Stop a user logging in (their data is kept; make create-user NAME=… switches them back on)
	@$(UV) run python scripts/create_user.py "$(NAME)" --deactivate

remove-document: migrate ## Remove one company document everywhere: make remove-document FILE=old_policy.pdf
	@$(UV) run python scripts/remove_document.py "$(FILE)"

demo-cleanup: migrate ## Delete expired demo accounts (from Sign up) and their files (the API also does it hourly)
	$(UV) run python scripts/demo_cleanup.py

demo-retrieval: ## Same 5 questions as hr_manager and staff_member, plus a follow-up and a cache hit
	$(UV) run python scripts/demo_retrieval.py

ask: ## Ask one question, answer streamed with sources: make ask Q="..." USER=staff_member
	@$(UV) run python scripts/ask.py --user "$${SEARCH_USER:-hr_manager}" "$$Q"

demo-answers: ## Eight questions answered with citations (two the documents can't answer)
	$(UV) run python scripts/demo_answers.py

dashboards: ## Rewrite the Grafana dashboards + alert rules from scripts/make_dashboards.py, reload Grafana
	$(UV) run python scripts/make_dashboards.py
	@$(COMPOSE) restart grafana >/dev/null && echo "Grafana reloaded: http://localhost:3000"

demo-monitoring: ## Ask 10 questions through the chat API (with feedback) so Langfuse and Grafana show data
	$(UV) run python scripts/demo_monitoring.py

logins: ## Write the Grafana / Langfuse / chat addresses and logins to data/logins.txt (private) and open it
	@$(UV) run python scripts/write_logins.py

metrics: ## Show the API's Prometheus numbers (ka_*)
	@curl -s http://localhost:8000/metrics | grep '^ka_' | grep -v '_bucket'

documents: ## Show every stored document and its status
	$(UV) run python scripts/ingest_folder.py --list

ui: ## Run the chat screen (Chainlit) on http://localhost:8001 (needs `make run`)
	$(UV) run python -m ui.run --host 127.0.0.1 --port 8001 --headless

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

eval: ## Evaluate the 50 quick golden questions: scorecard, report in eval/reports/, quality gate (SUBSET=all for every question)
	$(UV) run python -m eval.run --subset $(or $(SUBSET),quick)

eval-full: ## Evaluate all ~150 golden questions (takes a few hours)
	$(UV) run python -m eval.run --subset all

eval-accept: ## Make the latest evaluation run the new baseline (SUBSET=all for the full set)
	$(UV) run python -m eval.run --accept $(or $(SUBSET),quick)

eval-focus: ## Re-run, answers only, the questions that were weak in a run (RUN=<run folder name>)
	$(UV) run python -m eval.run --failed-from $(RUN) --no-judge

eval-points: ## Write key points for golden questions that have none (used to judge correctness; review them)
	$(UV) run python -m eval.points

sweep: ## Settings sweep: passages fetched/kept and relevance cut-off (CHUNKS=250,400 also tries chunk sizes)
	$(UV) run python -m eval.sweep --chunks $(or $(CHUNKS),400)

dspy: ## DSPy few-shot optimisation on the training questions, scored on the quick set (about 30 min)
	$(UV) run python -m eval.dspy_optimize

promptfoo: ## promptfoo tests of the answer prompts, old and new side by side (results in data/promptfoo_results.json)
	PROMPTFOO_DISABLE_TELEMETRY=1 PROMPTFOO_DISABLE_UPDATE=1 PROMPTFOO_DISABLE_SHARING=1 \
	PROMPTFOO_PYTHON=.venv/bin/python PROMPTFOO_CONFIG_DIR=$(CURDIR)/data/promptfoo \
	npx -y promptfoo@latest eval -c promptfooconfig.yaml --no-cache -j 1 -o data/promptfoo_results.json

redteam: ## Run every attack in eval/redteam.jsonl (and the normal questions) and print the scorecard
	$(UV) run pytest tests/redteam -m redteam -q -s -p no:cacheprovider

logs: ## Follow logs of the Docker services
	$(COMPOSE) logs -f --tail=100

ps: ## Show Docker services and their health
	$(COMPOSE) ps

mem: ## Show memory used by each Docker service and by Ollama
	@docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}'
	@ollama ps

# ---------- Step 10: backups, load test, security, production ----------

backup: ## Back up Postgres, Qdrant and uploaded files now (kept 7 days; `make backups` lists them)
	$(UV) run python scripts/backup.py

backups: ## List the backups
	@$(UV) run python scripts/backup.py --list

restore-check: ## Prove a backup works: restore it into scratch copies and compare (BACKUP=latest)
	$(UV) run python scripts/restore.py --check $(or $(BACKUP),latest)

restore: ## Put a backup back over the real data: make restore BACKUP=<folder> (stop `make run` first)
	@test -n "$(BACKUP)" || { echo "Say which backup: make restore BACKUP=<folder from make backups>"; exit 1; }
	$(COMPOSE) stop worker
	$(UV) run python scripts/restore.py --live $(BACKUP); status=$$?; $(COMPOSE) start worker; exit $$status

# All simulated people share this computer's IP address, so the per-IP limits are raised for the
# test API only (per-user limits stay). Stop `make run` first; Ctrl+C stops this one.
loadtest-api: ## Run the API for a load test (per-IP limits raised, no auto-reload)
	RATE_LIMIT_LOGIN_IP="1000/minute" RATE_LIMIT_CHAT_IP="1000/10 seconds;6000/minute" \
	  $(UV) run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log

loadtest: ## 50 people at once for 3 minutes (needs `make loadtest-api`; USERS=, MINUTES=, HOST=)
	$(UV) run --group load python scripts/loadtest.py \
	  $(if $(USERS),--users $(USERS)) $(if $(MINUTES),--minutes $(MINUTES)) $(if $(HOST),--host $(HOST))

security: ## Check Python packages (pip-audit) and the images + repository (Trivy) for known problems
	$(UV) run python scripts/security_check.py

ci-check: ## The quick quality check GitHub runs (search quality on CPU, no language model)
	EMBEDDING_DEVICE=cpu RERANKER_DEVICE=cpu $(UV) run python -m eval.ci_check

ci-accept: ## Save a new baseline for the GitHub quality check
	EMBEDDING_DEVICE=cpu RERANKER_DEVICE=cpu $(UV) run python -m eval.ci_check --accept

# Production stack (docker-compose.prod.yml). VERSION = image tag, by default the current commit.
# LOCAL=1 adds docker-compose.prod.local.yml: the trial on this Mac (`make prod-up-local`).
PROD := docker compose -f docker-compose.prod.yml $(if $(LOCAL),-f docker-compose.prod.local.yml)
VERSION ?= $(shell git rev-parse --short HEAD)

prod-build: ## Build the production images (api, worker, ui) tagged VERSION (default: this commit)
	APP_VERSION=$(VERSION) $(PROD) build --pull --build-arg SECURITY_UPDATES=$$(date +%F) api worker ui

prod-up: ## Start the production stack with images VERSION (remembers the previous one for rollback)
	@python3 scripts/prod_version.py set $(VERSION)
	$(PROD) up -d --wait --remove-orphans
	@$(PROD) ps

prod-up-local: ## Trial of the production stack on this Mac at https://localhost (stop `make up` first)
	@$(MAKE) --no-print-directory prod-up LOCAL=1 DOMAIN=localhost

prod-down: ## Stop the production stack (data is kept)
	$(PROD) down

prod-ps: ## Show the production containers and their health
	@$(PROD) ps

prod-logs: ## Follow the production logs
	$(PROD) logs -f --tail=100

prod-backup: ## Production: back up now (the backup service also does it nightly)
	$(PROD) exec backup python -m scripts.backup

prod-restore-check: ## Production: prove a backup works without touching real data (BACKUP=latest)
	$(PROD) exec backup python -m scripts.restore --check $(or $(BACKUP),latest)

prod-restore: ## Production: put a backup back: make prod-restore BACKUP=<folder> (stops api/worker/ui meanwhile)
	@test -n "$(BACKUP)" || { echo "Say which backup: make prod-restore BACKUP=<folder>"; exit 1; }
	$(PROD) stop caddy ui worker api
	$(PROD) exec backup python -m scripts.restore --live $(BACKUP); status=$$?; \
	  $(PROD) up -d --wait; exit $$status

prod-rollback: ## Go back to the previous images (or VERSION=<tag>); data is not changed
	@v="$(if $(filter command line,$(origin VERSION)),$(VERSION),$$(python3 scripts/prod_version.py previous))"; \
	  test -n "$$v" || { echo "No previous version recorded; give one: make prod-rollback VERSION=<tag> (see make prod-versions)"; exit 1; }; \
	  docker image inspect knowledge-assistant-api:$$v >/dev/null || { echo "No images for version $$v (see make prod-versions)"; exit 1; }; \
	  python3 scripts/prod_version.py set $$v && $(PROD) up -d --wait --remove-orphans && echo "Now running version $$v"

prod-versions: ## List the production image versions on this machine (newest first)
	@docker images knowledge-assistant-api --format '{{.Tag}}\t{{.CreatedSince}}' | grep -v '<none>'

share: ## Free public link to the app on this Mac (Cloudflare quick tunnel); note + login in data/logins.txt
	$(UV) run python -u scripts/share.py start

share-stop: ## Turn the public link off (the app keeps running on this Mac)
	$(UV) run python -u scripts/share.py stop

share-status: ## Is the public link on, and does it answer?
	$(UV) run python -u scripts/share.py status

share-check: ## Test the public link from outside like the reviewer (login, questions, upload, branding)
	$(UV) run python -u scripts/share_check.py
