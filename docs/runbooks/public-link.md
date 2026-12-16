# Share the app from this Mac (free public link)

**Use when:** someone outside this Mac (e.g. a reviewer) needs to log in and try the assistant,
and there is no cloud server. It costs nothing: **Tailscale Funnel** (free Personal plan, no
card; non-commercial use) publishes the app at a fixed address with a real HTTPS certificate:

    https://northwind-assistant.tail0b94d5.ts.net

The address **stays the same every time**, so the reviewer's link keeps working whenever
sharing is on. Visitors see no warning page.

## Turn it on

    make share

It starts everything (Docker services, Ollama, API, chat screen), starts Tailscale, closes
Sign up, keeps the Mac awake, and writes the link, the two reviewer logins (`evaluator`, `evaluator_hr`) and a ready-to-send
"How to evaluate this project" note into `data/logins.txt`, which it opens. Copy the part
between the dashed lines and send it (once: the link doesn't change).

**First time on a new Mac or after `docker volume rm …tailscale_state` only:** it prints
"ACTION NEEDED" with a Tailscale link. Open it, sign in (same Tailscale account) and click
**Connect**. If it then prints an "allow Funnel" link: in the Tailscale admin console, **DNS**
page → **Enable HTTPS**; Funnel itself is allowed by the default access rules.
If the machine shows up as `northwind-assistant-1`, an old machine with the same name exists:
remove the old one on the **Machines** page (⋯ → Remove…), then run `make share` again.

## Check it

    make share-status     # on, and does it answer?
    make share-check      # the whole reviewer journey from outside (about 2 minutes)

`make share-check` logs in as both reviewers, asks the note's three questions, checks the
salary and budget questions are refused for `evaluator` and answered for `evaluator_hr`, opens
the source links, tries an attack, uploads a small private file, asks about it and deletes it, and checks
the hidden pages and the Northwind branding. Every line should say PASS.

## Turn it off

    make share-stop

The link stops working at once (visitors get an error); the app keeps running on this Mac at
http://localhost:8001 (Sign up open again). The Tailscale login is kept for next time.

## Limits

- This Mac must stay **on, awake, online and plugged in**: `make share` prevents sleep while
  it runs, but closing the lid on battery still sleeps.
- Tailscale Funnel is in beta, with unpublished bandwidth limits (fine for a demo).
- One answer at a time from the local model (about 20 questions a minute in total); answers
  take 5–25 seconds.

## Safety

- Only the chat screen and the REST API are reachable; `/metrics`, `/docs`, `/openapi.json`
  and `/ready` answer 404, as in production. Nothing opens a port on the Mac or the router.
- Every visitor must log in. The demo passwords live only in `.env` (`DEMO_PASSWORD_*`) and
  `data/logins.txt`; `evaluator` reads General + IT (staff), `evaluator_hr` every document (HR
  manager); neither can change company documents.
- Rate limits count each visitor's real address (Caddy trusts only Tailscale's
  `X-Forwarded-For`, read from the right, so a visitor can't fake one).
- To change a demo password: delete its `DEMO_PASSWORD_…` line from `.env`, run `make setup`
  (a new one is made) and `make seed-users`, then `make share` (rewrites `data/logins.txt`).

## Why Tailscale (checked 2026-12-16)

Cloudflare quick tunnels (tried first) give a random address each time, took up to 21 minutes
to publish it, and Chrome flagged trycloudflare.com as a deceptive site. ngrok's free plan
and zrok's free plan (without a card) show their own warning page to every visitor.
