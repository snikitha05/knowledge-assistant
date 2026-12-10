# Progress

**Current status:** Step 0 complete. Next: **Step 1: document ingestion**.

## Checklist
- [x] Setup: tools installed, models chosen, git initialised, plan written (2026-12-11)
- [x] Step 0: Project skeleton (FastAPI, uv, Docker Compose, /health, /ready, JSON logs, Makefile) (2026-12-11)
- [ ] Step 1: Document ingestion (Docling, Tesseract OCR, pandas, worker, skip unchanged, department and access)
- [ ] Step 2: Chunking by section, bge-m3 embeddings, Qdrant dense + sparse with access tags
- [ ] Step 3: Retrieval (follow-up rewrite, hybrid search, re-ranking, permission filters, cut-off, cache)
- [ ] Step 4: Answers with [S1] citations, citation checker, polite refusals
- [ ] Step 5: REST API and Chainlit chat screen (sources, thumbs up/down, login with roles)
- [ ] Step 6: Guardrails (prompt injection, PII masking, toxicity, topic limits, rate limits, red-team tests)
- [ ] Step 7: Monitoring (Langfuse, OpenTelemetry, Prometheus, Grafana dashboards and alerts)
- [ ] Step 8: Automated evaluation (golden set, Ragas metrics, scorecard, quality gate)
- [ ] Step 9: Prompt optimisation (versioned prompts, promptfoo, DSPy, settings sweep)
- [ ] Step 10: Deployment (production Dockerfiles, CI/CD, HTTPS cloud server, backups, runbooks)

## Notes / decisions log
- **2026-12-11, machine:** macOS 27, Apple Silicon, 16 GB RAM, 342 GB free. Git, Docker (8 GB allotted) and Make were already installed.
- **2026-12-11, installed:** uv 0.13.14 and Python 3.12.16 (via uv), Ollama 0.40.21 (in `~/Applications`, command in `~/.local/bin`).
- **2026-12-11, LLM:** `qwen3:8b` via Ollama, run natively so it uses the Mac GPU (Docker on Mac has no GPU). Tested: replies in about 5 s.
- **2026-12-11, embeddings:** `BAAI/bge-m3` (dense + sparse in one model). Re-ranker: `BAAI/bge-reranker-v2-m3`. Fallbacks are listed in PLAN.md.
- **2026-12-11, OCR:** Tesseract goes inside the worker Docker image, so Homebrew isn't needed on the Mac.
- **2026-12-11, Langfuse:** runs under an optional Docker Compose profile to save memory.
- **Ollama auto-start:** the Ollama app's first-run window wasn't completed, so the server was started with `ollama serve`. After a reboot, Claude restarts it (see CLAUDE.md).
- **2026-12-11, Step 0 done:** `/health` and `/ready` work and every service reports `ok`. 15 tests pass (14 unit + 1 integration).
  - Stopping Redis makes `/ready` return 503 with `redis` shown as `error`.
  - Ports, all bound to 127.0.0.1: API 8000, Grafana 3000, Langfuse 3001, Qdrant 6333/6334, Postgres 5432, Redis 6379, Prometheus 9090, MinIO 9002/9003.
  - Images: qdrant v1.15.4, postgres:17-alpine, redis:7-alpine, prom/prometheus v3.5.0, grafana 12.1.1, clickhouse 25.3, langfuse 3.
  - **`minio/minio` is no longer on Docker Hub.** We use `cgr.dev/chainguard/minio` instead.
  - The Langfuse profile (`make up-all`) was started and answered on :3001, then stopped to save RAM.
  - Postgres has a second database, `langfuse`. It is created by `infra/postgres/init/` on the first start only.
  - Qdrant has no API key locally (only reachable from this Mac). Add one in Step 10.
  - Prometheus already scrapes `host.docker.internal:8000/metrics`. That target shows "down" until Step 7 adds `/metrics`.
- **2026-12-11, 16 GB Mac tuning (after Step 0):**
  - Removed the `ollama` Docker service. Ollama runs only natively on the Mac. Containers use `OLLAMA_DOCKER_BASE_URL` (http://host.docker.internal:11434); an integration test checks this works.
  - Added a `mem_limit` to every Docker service. The default services are capped at about 2.5 GB, and the Langfuse profile adds about 3.5 GB.
  - langfuse-web crashed (out of memory) at a 768 MB cap. It now has a 1.25 GB cap with 768 MB for Node.js.
  - Fixed `make wait`, which treated containers without a healthcheck as failures.
  - Added `make mem`.
  - Measured with everything running at once: Docker containers 2.7 GB (the default services alone use about 0.4 GB), the Docker VM process about 1 GB more, qwen3:8b 5.6 GB on the GPU.
  - The Mac was already using about 15 GB of RAM and about 12 GB of swap, partly because of other open apps.
  - Decision: keep Langfuse off by default and start it only for Step 7 work.

