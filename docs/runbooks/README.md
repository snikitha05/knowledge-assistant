# Runbooks

Short, step-by-step instructions for looking after the Knowledge Assistant. Each one says
**when** to use it, **what to type**, and **how to check it worked**.

| Situation | Runbook |
|---|---|
| Something is stuck, slow or not answering | [restart.md](restart.md) |
| Data was lost or damaged; going back to last night | [restore-backup.md](restore-backup.md) |
| Adding many company documents at once | [add-documents.md](add-documents.md) |
| A new version broke something | [rollback.md](rollback.md) |
| Someone outside needs to try it, without a server (free public link, Tailscale Funnel) | [public-link.md](public-link.md) |
| Removing a company document, adding a user, locking someone out, what an alert means | [../HANDOVER.md](../HANDOVER.md) (sections 2, 3 and 5) |

Adding users and what to do when an alert fires are in `docs/HANDOVER.md`. The cloud server
(deploy over SSH, rotating secrets on a server) was replaced by the free public link from this
Mac, so those runbooks were not needed.

## Two places the assistant can run

- **This Mac (development):** `make up` starts the databases, `make run` the API and `make ui`
  the chat screen at http://localhost:8001.
- **The server (production):** everything runs in Docker from `docker-compose.prod.yml`,
  started with `make prod-up`; people use it at `https://<your address>`. Commands that start
  with `make prod-` are for the server (run them in the project folder on the server).

Every command is typed in a terminal, in the project folder.
