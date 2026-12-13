# Security check

`make security` (and the **Security** job on GitHub) checks three things:

| What | Tool | Fails on |
|---|---|---|
| Python packages the images install (locked versions) | pip-audit (PyPI advisory database / OSV) | any known vulnerability |
| The three production images (`api`, `worker`, `ui`) | Trivy | HIGH or CRITICAL, when a fix exists |
| The repository | Trivy | committed secrets; HIGH/CRITICAL misconfigurations in Dockerfiles and compose files |

Reports are written to `data/security/` (git-ignored). GitHub scans the images every Monday
(`.github/workflows/images.yml`) and whenever what they are built from changes, so newly
published problems show up even without code changes.

## Hardening already in place

- Images: multi-stage builds (no compilers or `uv` in the final images), non-root user `app`
  (uid 10001), health checks, operating-system security updates applied at build time, base
  image pulled fresh on every build.
- Compose: only Caddy (ports 80/443) is reachable from outside; Grafana is bound to the
  server's own 127.0.0.1; `no-new-privileges` on every container; Caddy runs with only the
  capability to open ports 80/443; every secret comes from `.env` (never in the compose file).
- Caddy: HTTPS only (HSTS), `nosniff`, no framing, `/metrics`, `/docs`, `/openapi.json` and
  `/ready` are not public.

## Findings fixed in Step 10 (2026-12-13)

- **OpenTelemetry 1.44** (`opentelemetry-api`): two denial-of-service bugs in reading the
  `traceparent` / `tracestate` headers of incoming requests (GHSA-xcq7-p3pf-p88h,
  GHSA-mf5v-w3w3-f6cg). The API reads these headers on every request, so one crafted request
  could stall it. Upgraded to 1.45.3. The chat screen's Chainlit → literalai → traceloop-sdk
  still imports an old class name; `ui/otel_compat.py` restores it (OpenTelemetry stays < 1.46,
  which removed another name traceloop imports).
- **Debian 12 packages in the images** (zlib, zstd, util-linux, glibc, PAM; all HIGH with
  fixes): images moved to Debian 13 (`python:3.12-slim-trixie`) with updates applied at build.

## Accepted exceptions

None. An exception would be listed in `.trivyignore` or `security_pip_audit_ignore`
(app/core/config.py), and explained here with its reason and review date; a unit test checks
every accepted ID is explained in this file.
