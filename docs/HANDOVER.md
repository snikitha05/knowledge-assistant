# Handover: Northwind Knowledge Assistant

Written 2026-12-17. For whoever looks after the assistant from now on. No programming knowledge
is needed. Every command is typed in the Terminal app, inside the project folder
(`cd ~/Desktop/knowledge-assistant`). A command that needs a password asks for it, hidden.
Passwords are never written in this file. `make logins` puts them in a private file and opens it.

---

## 1. What the system does

Staff ask questions in plain English ("How many days of annual leave do I get?"). The assistant
answers **only from the company's own documents** and puts a source marker like **[S1]** after
every fact. Clicking a marker shows the exact passage and opens the original file.

- **It doesn't guess.** Before a sentence is shown, it is checked against the passage it cites.
  If no document supports an answer, it says "I couldn't find this in the company documents".
- **It respects who may read what.** Each document belongs to a department (HR, Finance, IT,
  General) and has a list of roles that may read it. Someone who may not read a document never
  gets it, not even as a hidden search result: the rule is applied inside the search itself.
- **It has safety checks.** It refuses attempts to trick it ("ignore your instructions"), rude
  or off-topic requests, and questions fishing for other people's private details. It hides
  phone numbers, card numbers and similar data in questions, logs and answers. It slows down
  anyone who sends too many questions.
- **It reads any common file:** PDF, Word, PowerPoint, web pages, scanned images (OCR reads the
  text), CSV and Excel. Tables stay whole tables.
- **Everyone can add private files** ("📁 Add my document"). Only that person can ever see or
  search them, not even an admin.
- **It is free.** The language model (`qwen3:8b`) runs on this Mac and no paid service is
  used.

**Where it runs:** on this Mac. Colleagues outside use the fixed public link
**https://northwind-assistant.tail0b94d5.ts.net** while sharing is on (see section 9). On this
Mac itself the chat screen is http://localhost:8001.

| Address (this Mac) | What it is |
|---|---|
| http://localhost:8001 | Chat screen |
| http://localhost:3000 | Grafana: dashboards and alerts |
| http://localhost:3001 | Langfuse: one record ("trace") per question (only after `make up-all`) |
| http://localhost:8000/docs | List of every API address, for programs that use the assistant |
| http://localhost:6333/dashboard | Qdrant: the search index |

**Start everything after a restart of the Mac:** `make share` (starts the databases, the model,
the API and the chat screen, and turns the public link on). Without the public link: `make up`,
then `make run` in one Terminal window and `make ui` in another.

---

## 2. Adding and removing documents

### Add one or two documents
Log in to the chat screen as an **admin** (e.g. `hr_manager`). Click **📄 Upload a document**,
choose the file, then pick its **department** and **who may read it**. The screen shows "ready"
after a few seconds (scanned images take longer). Ask a question about it: the answer should
cite it.

### Add many documents at once
1. Put the files in one folder with a `manifest.yaml` next to them, saying each file's
   department and allowed roles. Copy `sample_docs/manifest.yaml` and change it. **A file not
   listed in the manifest goes to `General` and everyone can read it**, so list every
   restricted file (pay, personal data, budgets) with its roles.
2. `make ingest DIR=path/to/folder`. Each file is read and indexed, and a status table is
   printed.
3. `make documents` lists every document. Each one should say `done` with the right
   department. `unchanged, skipped` = the same file was already there; `duplicate` = its text is
   already in another file; `failed` = the file is damaged or password-protected (open it, save
   it again without a password, run step 2 again).

Full steps: `docs/runbooks/add-documents.md`.

### Replace a document with a newer version
Upload the new file **with the same file name**. It becomes version 2 and its old passages are
replaced.

### Remove a company document
    make documents                                  # find the exact file name
    make remove-document FILE=travel_expenses_policy.docx

It disappears everywhere at once: the list, the search index, the stored file and saved
answers. Private files ("My documents") are removed by their owner with **🗂️ My documents → 🗑️**.
This command never touches them.

---

## 3. Adding users and setting who sees what

### How access works
Every user has **roles** and **departments**. A user can read a document when **both** of these
are true:
1. one of the user's roles is in the document's allowed roles (or the document allows `all`), **and**
2. the document's department is one of the user's departments (or the user has `all`).

Only users with the role `admin` can upload, replace or delete company documents.

| Example user | Roles | Departments | Reads |
|---|---|---|---|
| `hr_manager` | `hr`, `admin` | `all` | everything; can upload and delete |
| `staff_member`, `evaluator` | `staff` | `General`, `IT` | General and IT documents only |
| `evaluator_hr` | `hr` | `all` | everything, including salary bands; cannot upload |

### Add a user (or change one)
    make create-user NAME=priya ROLES=staff DEPTS=General,IT,Finance

You are asked for their password twice (hidden; at least 8 characters). Running it again for
an existing name **changes** their roles and departments; the change applies on their very next
question, with no need to log out. Write `DEPTS`, not `DEPARTMENTS`.

New password for someone who forgot theirs:

    uv run python scripts/create_user.py priya --password-only

### Stop someone logging in (e.g. they left)
    make disable-user NAME=priya

They are locked out immediately; their conversations and private files are kept. To let them
back in: `make create-user NAME=priya`.

### Change who may read a document
Upload the same file again with the new department / roles (admin upload button, or update the
manifest and run `make ingest` again). The search index updates its access tags straight away.

### Demo accounts
`make seed-users` (re)creates the four demo logins from the passwords in `.env`. Sign-up
accounts (`/signup` with the invite code) expire after 7 days and are deleted with their files
automatically.

---

## 4. Reading the dashboards (Grafana, http://localhost:3000)

Log in with the Grafana password from `make logins`. Open **Dashboards → Knowledge Assistant**.
There are three dashboards. Hover over the ⓘ next to any panel title for a plain-English
explanation.

**Overview:** is it working and are people happy?
- *Questions asked / Answered / Blocked by guardrails*: how busy it is.
- *Refusal rate*: share of questions answered with "not in the documents". The usual level
  depends on what people ask; a sudden jump usually means documents are missing from the index.
- *Slowest answers (p95)*: 95 of 100 answers arrive faster than this. 5–25 seconds is normal on
  this Mac.
- *API*: green = Grafana can see the assistant. *Errors*: should be 0%.
- *Cache hit rate*: repeated questions answered instantly.
- *Thumbs up / down, Thumbs-down rate*: what people think. Read the comments in Langfuse.

**Answer speed:** where the time goes.
- *Time to first word*: how long until the answer starts appearing (normally 1–5 s).
- Time per stage (safety checks, search, re-ranking, language model): if one bar is suddenly
  much taller, that stage is the problem. Usually it is the language model when the Mac is
  short of memory (`make mem`).

**Safety and ingestion:** what the guardrails stopped, and whether uploads are processed.
- *Blocks by check*: which safety check stopped questions (injection, toxicity, off-topic…).
  A burst from one user can mean someone is probing the system.
- *Waiting in queue*: uploads waiting to be read. It should return to 0 within minutes.
- *Documents ready / failed*: a rise in *failed* means uploaded files could not be read.

**Langfuse (http://localhost:3001)** shows each question step by step: what was searched, which
passages were found, what the model wrote and which sentences were removed. It needs `make
up-all` and uses about 4 GB of memory, so turn it off again with `make langfuse-off`.

---

## 5. Alerts: what each one means and what to do

Grafana → **Alerting → Alert rules** lists five rules. The limits are set in `app/core/config.py`
(`alert_*`). Change them there, then run `make dashboards`.

| Alert | Means | What to do |
|---|---|---|
| **API not reachable** (critical) | The assistant's API on this Mac has stopped or crashed; nobody can get answers. | `make share` (or `make run`) starts it again. If it stops again, look at the end of `~/.knowledge-api.log`. Runbook: `docs/runbooks/restart.md`. |
| **Error rate above 5%** (critical) | More than 1 in 20 requests failed in the last 5 minutes. | Check http://localhost:8000/ready: every service should say `"ok"`. If `ollama` is not ok: `nohup ollama serve > ~/.ollama-serve.log 2>&1 &`. Others: `make up`. Then restart the API. |
| **Answers slow (p95 above 20 s)** (warning) | The slowest answers take over 20 seconds. | Usually the Mac is short of memory: run `make mem`, close big apps, `make langfuse-off`. The *Answer speed* dashboard shows the slow stage. The first answer after a restart is always slow while the models load. |
| **Ingestion queue stuck** (warning) | Uploads have waited 15 minutes and the worker isn't reading them. | `make worker` restarts the worker and shows its log. A file that keeps failing is listed by `make documents`. |
| **Refusal spike** (warning) | Over half the questions in 15 minutes got "not in the documents". | Run `make documents`: are documents missing or `failed`? Is the search index up (http://localhost:6333/dashboard)? If documents are there but not searchable: `make index`. It can also just be people asking about things the documents don't cover. |

Alerts are shown in Grafana. Nobody is emailed (that would need a mail account). Look at
Grafana when something seems wrong, or after a restart.

---

## 6. Running the quality tests

**Before any quality test, stop the API and chat screen (`make share-stop`, then close the
`make run` / `make ui` windows).** On a 16 GB Mac they compete for memory and the timings become
meaningless. Run one test at a time.

| Command | Time | What it checks | Good result |
|---|---|---|---|
| `make test` | under a minute | ~930 small automatic checks of the code | "passed", no "failed" |
| `make test-all` | ~8 min | those plus tests against the real databases, models, worker and attacks | "passed", no "failed" |
| `make eval` | ~45 min | 50 golden questions answered and marked: finds the right document, correct, cites properly, refuses when it should, no permission leaks | Scorecard says **PASS** |
| `make eval-full` | a few hours | all 150 golden questions (run overnight) | **PASS** |
| `make redteam` | under a minute | 115 attacks and 60 normal questions | 115/115 stopped, 60/60 answered |
| `make share-check` | ~2 min | the reviewer's whole journey through the public link | every line PASS |
| `make restore-check BACKUP=latest` | ~1 min | the newest backup really restores | "Restore OK" |

`make eval` opens a scorecard page and saves it in `eval/reports/<date>_quick/`. It compares
every score with the saved **baseline** and fails if any score drops more than 2 points, if
faithfulness falls below 85 or refusal accuracy below 90, or if anyone ever sees a document
they may not read. After a deliberate improvement, `make eval-accept` makes the new run the
baseline.

GitHub runs the code checks, attacks and a search-quality check automatically on every change
(repository → **Actions** tab: green ticks).

---

## 7. Monthly costs

**£0 a month.**

| Item | Cost |
|---|---|
| Language model, search and safety models | £0: open-source, run on this Mac |
| Databases, monitoring (Postgres, Qdrant, Redis, Prometheus, Grafana, Langfuse) | £0: open-source, self-hosted |
| Public link (Tailscale Funnel, free Personal plan) | £0 (non-commercial use only) |
| GitHub private repository and Actions (free plan, ~2,000 minutes a month) | £0 |
| HTTPS certificate | £0: included with Tailscale |

The only real cost is the Mac's electricity while it stays on for the public link.

---

## 8. The five most important risks

1. **Everything depends on one Mac.** If it is asleep, off, offline, or the lid is closed on
   battery, the assistant and the public link stop. On this Mac, backups are made **only when
   someone runs `make backup`** (the automatic nightly backup is part of the server setup), and
   they sit on the **same disk**, so a lost or broken Mac loses everything since the last copy
   kept elsewhere. *Do:* keep it plugged in and awake while sharing; run `make backup` after
   adding documents or users, and copy the `backups/` folder to an external drive weekly.
2. **Only 16 GB of memory.** With everything on it needs about 18 GB, so macOS swaps and answers
   slow down. One model answers about 20 questions a minute in total, so with many users at once
   some wait minutes. *Do:* keep Langfuse off (`make langfuse-off`), close big apps, and don't
   run quality tests while people are using it. For real company use, move to a server with
   24 GB+ (the production setup in `docker-compose.prod.yml` is ready for that).
3. **Wrong access settings on an upload.** The search enforces permissions exactly as
   configured. If a pay or personal file is uploaded as `all` / `General`, or left out of the
   manifest, everyone can read it. *Do:* double-check department and roles for every restricted
   file, and check with a staff login (`evaluator`) that it is refused.
4. **The local model still makes occasional mistakes.** Every sentence must match its cited
   passage, and the evaluation shows 100% correct refusals and ~89% fully correct answers on the
   golden questions. Hard ones (which row of a price-range table applies, sums across several
   rows) are sometimes wrong or refused. *Do:* tell users to click the [S#] source before acting
   on anything important, and watch the thumbs-down rate.
5. **Free outside services and secrets on the Mac.** The public link relies on Tailscale
   Funnel's free plan (beta, non-commercial, terms can change), and all passwords and keys live
   in `.env` on this Mac. *Do:* keep the Mac's login password and FileVault disk encryption on,
   never share `.env` or `data/logins.txt`, and change the demo passwords after the evaluation
   (`docs/runbooks/public-link.md`, "To change a demo password").

---

## 9. Everyday commands (cheat sheet)

| I want to… | Type |
|---|---|
| Start everything and the public link | `make share` |
| Is the public link working? | `make share-status`, or `make share-check` for the full journey |
| Turn the public link off | `make share-stop` |
| See logins and passwords (private file) | `make logins` |
| List documents | `make documents` |
| Add a folder of documents | `make ingest DIR=folder` |
| Remove a company document | `make remove-document FILE=name.pdf` |
| Add / change a user | `make create-user NAME=… ROLES=… DEPTS=…` |
| Lock a user out | `make disable-user NAME=…` |
| Back up now / list backups (kept 7 days) | `make backup` / `make backups` |
| Prove a backup restores | `make restore-check BACKUP=latest` |
| Memory use | `make mem` |
| Something is stuck | `docs/runbooks/restart.md` |
| Data lost, go back to a backup | `docs/runbooks/restore-backup.md` |

More detail: `docs/runbooks/` (step-by-step guides), `docs/PROGRESS.md` (what was built and
why), `docs/experiments.md` (prompt and settings experiments), `docs/security.md` (security
checks and accepted exceptions), `docs/EVALUATION.md` (the note for reviewers).

---

## 10. Known imperfections (checked 2026-12-17)

- **A few hard questions are still answered wrongly or refused:** "Who approves a £5,000 purchase?" (the
  model reads the wrong row of a price-range table), "annual leave after 6 years of service" (a sum
  across two rows). Answers sometimes leave out a second detail (e.g. the P1 resolution target).
- **A second sentence can carry a weak source.** In "Sick leave provides 10 working days… [S1]. These days
  are paid in full [S2]." the [S2] passage only loosely supports "paid in full": the word-overlap
  check passes it.
- **Only the search is cached, not the whole answer.** A repeated question still takes ~1–2 seconds
  while the model writes it again.
- **Backups on this Mac are manual** (`make backup`) and on the same disk; there is no nightly backup here.
- **Alerts are only shown in Grafana**; nobody is emailed or messaged.
- **The first answer after a restart takes 20–40 seconds** while the models load, which briefly
  sets off the "Answers slow" alert as *pending*.
- **The production server setup** (`docker-compose.prod.yml`, Caddy, nightly backups) was tested only
  on this Mac (`make prod-up-local`), never on a real server.
- **The chat screen was checked through its API and live connection, not by clicking in a browser**
  by Claude. A person should click through it once (`docs/EVALUATION.md` lists what to try).
- One private file uploaded by the `staff_member` demo login on 13 December ("Event Proposal …pdf") is
  still stored. Delete it from *🗂️ My documents* as `staff_member` if it was only a test.
