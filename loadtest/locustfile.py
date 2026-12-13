"""50 people using the assistant at the same time (Step 10, `make loadtest`).

Each simulated person logs in once with a temporary account (made by scripts/loadtest.py), then
does what people do, with 5-20 s of "reading time" between actions:

    ask a question (streamed answer)   weight 4   ← the expensive one: search + language model
    look at the document list          weight 2
    open their past conversations      weight 2
    open "My documents"                weight 1
    the health check                   weight 1

Besides the HTTP timings, two extra lines are reported for questions:
    "chat: first word"  time until the first word of the answer arrives
    "chat: full answer" time until the whole answer has arrived
"""

import json
import os
import random
import time

from locust import HttpUser, between, events, task

USERS_FILE = os.environ["LOADTEST_USERS_FILE"]
QUESTIONS = json.loads(os.environ["LOADTEST_QUESTIONS"])
WAIT_MIN = float(os.environ.get("LOADTEST_WAIT_MIN", "5"))
WAIT_MAX = float(os.environ.get("LOADTEST_WAIT_MAX", "20"))
CHAT_TIMEOUT = float(os.environ.get("LOADTEST_CHAT_TIMEOUT", "600"))
API = os.environ.get("LOADTEST_API_PREFIX", "/api/v1")

with open(USERS_FILE) as f:
    _ACCOUNTS = json.load(f)
_next = 0


def _take_account() -> dict:
    global _next
    account = _ACCOUNTS[_next % len(_ACCOUNTS)]
    _next += 1
    return account


def _fire(name: str, started: float, error: Exception | None = None, length: int = 0) -> None:
    elapsed_ms = (time.perf_counter() - started) * 1000
    events.request.fire(request_type="CHAT", name=name, response_time=elapsed_ms,
                        response_length=length, exception=error, context={})  # fmt: skip


class Employee(HttpUser):
    wait_time = between(WAIT_MIN, WAIT_MAX)

    def on_start(self):
        account = _take_account()
        form = {"username": account["username"], "password": account["password"]}
        r = self.client.post(f"{API}/auth/login", name="login", data=form)
        r.raise_for_status()
        self.client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    @task(4)
    def ask(self):
        question = random.choice(QUESTIONS)
        started = time.perf_counter()
        first = None
        events_seen = 0
        try:
            with self.client.post(f"{API}/chat", name="chat (request)", stream=True,
                                  json={"question": question, "stream": True},
                                  timeout=CHAT_TIMEOUT, catch_response=True) as r:  # fmt: skip
                if r.status_code != 200:
                    r.failure(f"HTTP {r.status_code}")
                    return
                done = False
                for line in r.iter_lines():
                    if not line or not line.startswith(b"data:"):
                        continue
                    event = json.loads(line[5:])
                    events_seen += 1
                    if event["type"] == "token" and first is None:
                        first = time.perf_counter()
                        _fire("chat: first word", started)
                    elif event["type"] == "error":
                        raise RuntimeError(event.get("message", "error event"))
                    elif event["type"] == "done":
                        done = True
                        if first is None:  # a refusal has no token events
                            _fire("chat: first word", started)
                if not done:
                    raise RuntimeError("stream ended without a 'done' event")
                r.success()
            _fire("chat: full answer", started, length=events_seen)
        except Exception as exc:
            _fire("chat: full answer", started, error=exc)

    @task(2)
    def documents(self):
        self.client.get(f"{API}/documents", name="documents")

    @task(2)
    def conversations(self):
        self.client.get(f"{API}/conversations", name="conversations")

    @task(1)
    def my_documents(self):
        self.client.get(f"{API}/my/documents", name="my documents")

    @task(1)
    def health(self):
        self.client.get("/health", name="health")
