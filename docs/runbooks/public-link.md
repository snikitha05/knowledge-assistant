# Share the app from this Mac (free public link)

**Use when:** someone outside this Mac (e.g. a reviewer) needs to log in and try the assistant,
and there is no cloud server. It costs nothing: a free Cloudflare quick tunnel (no account, no
card) gives a random `https://….trycloudflare.com` address that reaches the app on this Mac.

## Turn it on

    make share

It starts everything (Docker services, Ollama, API, chat screen), opens the tunnel, closes
Sign up, keeps the Mac awake, and writes the link, the `evaluator` login and a ready-to-send
"How to evaluate this project" note into `data/logins.txt`, which it opens. Copy the part
between the dashed lines and send it.

**Cloudflare can take 10–25 minutes to publish a new address** (two tries on 2026-12-16: 11 and 21 minutes), so start
sharing well before sending the link. `make share` waits and says when it answers. Running it
again reuses the same address while the tunnel is running.

## Check it

    make share-status

says whether the link is on and answers. You can also open the link yourself (if this Mac
still says "can't find server", its DNS cache is behind: try from a phone on mobile data).

## Turn it off

    make share-stop

The link stops working at once; the app keeps running on this Mac at http://localhost:8001
(Sign up open again).

## Limits (free quick tunnel)

- The address **changes every time** sharing is turned on again (or Docker restarts the tunnel):
  send the new note from `data/logins.txt`.
- This Mac must stay **on, awake and online**: `make share` prevents sleep while it runs, but
  closing the lid on battery still sleeps. Plug it in.
- No uptime guarantee; at most 200 requests at once; for testing and demos, not production.
- One answer at a time from the local model (about 20 questions a minute in total).

## Safety

- Only the chat screen and the REST API are reachable; `/metrics`, `/docs`, `/openapi.json`
  and `/ready` answer 404, as in production. Nothing opens a port on the Mac or the router.
- Every visitor must log in. The demo passwords live only in `.env` (`DEMO_PASSWORD_*`) and
  `data/logins.txt`; `evaluator` reads every document but can't change company documents.
- Rate limits count each visitor's real address (Cloudflare's `Cf-Connecting-Ip`).
- To change a demo password: delete its `DEMO_PASSWORD_…` line from `.env`, run `make setup`
  (a new one is made) and `make seed-users`, then `make share` (rewrites `data/logins.txt`).
