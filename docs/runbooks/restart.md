# Restart the assistant

**Use when:** the chat screen doesn't load, answers never arrive, or a health check is red.
Restarting is safe: no documents, users or conversations are lost.

## On the server

1. See what is unhealthy:

       make prod-ps

   Every line should say `healthy`. Note any that say `unhealthy`, `restarting` or `exited`.
2. Restart only the broken part (replace `api` with the name from step 1):

       docker compose -f docker-compose.prod.yml restart api

   Names: `caddy` (the web address / HTTPS), `ui` (chat screen), `api` (answers), `worker`
   (reads uploaded files), `ollama` (the language model), `qdrant` (search index),
   `postgres` (database), `redis` (queue), `backup`.
3. If that didn't help, restart everything (about 2 minutes; people see an error page meanwhile):

       make prod-down
       make prod-up

4. **Check:** open `https://<your address>` and ask "What is the VPN server address?" You should
   get an answer with a source in a few seconds. `make prod-ps` shows every line `healthy`.

**Still broken?** Look at the last messages of the broken part:

    docker compose -f docker-compose.prod.yml logs --tail=100 api

Common causes: the server's disk is full (`df -h`; delete old Docker images with
`docker image prune`), or out of memory (`docker stats --no-stream`).
After the API starts, the first answer takes longer while its models load (up to a minute).

## On this Mac

1. Stop the API and chat screen windows (Ctrl+C in each), then:

       make down
       make up

2. Start them again: `make run` (API) and `make ui` (chat screen).
3. **Check:** http://localhost:8000/ready shows every service `"ok"`; ask a question at
   http://localhost:8001.

If Ollama isn't answering (http://localhost:11434 doesn't open):

    nohup ollama serve > ~/.ollama-serve.log 2>&1 &
