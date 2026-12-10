# Progress

**Current status:** Setup complete. Next: **Step 0: project skeleton**.

## Checklist
- [x] Setup: tools installed, models chosen, git initialised, plan written (2026-12-11)
- [ ] Step 0: Project skeleton (FastAPI, uv, Docker Compose, /health, /ready, JSON logs, Makefile)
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
