"""Prometheus metrics, served at `/metrics` (Step 7).

Prometheus (docker-compose, :9090) scrapes them every 15 s; Grafana (:3000) draws them. Names start
with `metrics_prefix` ("ka_"). Everything a dashboard panel or an alert rule uses is defined here,
and a unit test checks that the Grafana files use no other name.

    ka_http_requests_total{method,route,status}       every API request (route = its template)
    ka_http_request_duration_seconds{method,route}    … and how long it took (a stream: to its end)
    ka_questions_total{outcome,reason}                 outcome: answered | refused | blocked | error
    ka_answer_duration_seconds{outcome}                question in → whole answer out
    ka_stage_duration_seconds{stage}                   guard, rewrite, cache, embed, search, rerank,
                                                       passage_scan, llm_first_token, llm
    ka_llm_tokens_total{call,kind}                     call: answer | rewrite;
                                                       kind: prompt | completion
    ka_llm_errors_total{call}                          the model could not be reached / broke off
    ka_guardrail_blocks_total{check}                   questions stopped by an input check
    ka_passages_dropped_total                          passages with hidden instructions removed
    ka_output_redactions_total{kind}                   items redacted from answers
    ka_rate_limited_total{route}                       "please slow down" (429) replies
    ka_retrieval_cache_total{result}                   hit | miss
    ka_feedback_total{rating}                          up | down
    ka_ingestion_queue_length                          upload jobs waiting in the Redis queue
    ka_documents{status} / ka_ingestion_jobs{status}   counts in Postgres (read every few seconds)
    ka_ingestion_poll_errors_total                     the background read failed
    ka_ingestion_last_poll_timestamp_seconds           when it last worked
"""

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    generate_latest,
)

from app.core.config import get_settings

disable_created_metrics()  # no extra "*_created" series (not used by any panel)
_s = get_settings()
P = _s.metrics_prefix
LATENCY = _s.metrics_latency_buckets
STAGES = _s.metrics_stage_buckets

HTTP_REQUESTS = Counter(f"{P}_http_requests_total", "API requests",
                        ["method", "route", "status"])  # fmt: skip
HTTP_LATENCY = Histogram(f"{P}_http_request_duration_seconds", "API request duration",
                         ["method", "route"], buckets=LATENCY)  # fmt: skip
QUESTIONS = Counter(f"{P}_questions_total", "Questions asked, by outcome and reason",
                    ["outcome", "reason"])  # fmt: skip
ANSWER_SECONDS = Histogram(f"{P}_answer_duration_seconds", "Time to produce a whole answer",
                           ["outcome"], buckets=LATENCY)  # fmt: skip
STAGE_SECONDS = Histogram(f"{P}_stage_duration_seconds", "Time spent in each answer stage",
                          ["stage"], buckets=STAGES)  # fmt: skip
LLM_TOKENS = Counter(f"{P}_llm_tokens_total", "Tokens read and written by the LLM",
                     ["call", "kind"])  # fmt: skip
LLM_ERRORS = Counter(f"{P}_llm_errors_total", "LLM calls that failed", ["call"])
GUARD_BLOCKS = Counter(f"{P}_guardrail_blocks_total", "Questions blocked by an input check",
                       ["check"])  # fmt: skip
PASSAGES_DROPPED = Counter(
    f"{P}_passages_dropped_total", "Retrieved passages dropped because they held instructions"
)
REDACTIONS = Counter(f"{P}_output_redactions_total", "Items redacted from answers", ["kind"])
RATE_LIMITED = Counter(f"{P}_rate_limited_total", "Requests refused by a rate limit", ["route"])
CACHE = Counter(f"{P}_retrieval_cache_total", "Retrieval cache lookups", ["result"])
FEEDBACK = Counter(f"{P}_feedback_total", "Thumbs up / down given on answers", ["rating"])
INGEST_QUEUE = Gauge(f"{P}_ingestion_queue_length", "Upload jobs waiting in the queue")
DOCUMENTS = Gauge(f"{P}_documents", "Documents by status", ["status"])
INGEST_JOBS = Gauge(f"{P}_ingestion_jobs", "Ingestion jobs by status", ["status"])
INGEST_POLL_ERRORS = Counter(
    f"{P}_ingestion_poll_errors_total", "Failed reads of the ingestion queue / counts"
)
INGEST_LAST_POLL = Gauge(
    f"{P}_ingestion_last_poll_timestamp_seconds",
    "Last successful read of the ingestion queue / counts",
)

# Stages of AnswerResult.timings_ms that are recorded (everything except the totals).
RECORDED_STAGES = ("guard", "rewrite", "cache", "embed", "search", "rerank", "passage_scan",
                   "llm_first_token", "llm")  # fmt: skip


# Every label value known in advance is created at 0 when the API starts: Prometheus misses the
# first count of a series it has never seen, so a dashboard would show 0 after the first block.
REFUSAL_REASONS = ("no_passages", "unsafe_passages", "no_supported_sentences", "llm_unavailable")


def init_series() -> None:
    from app.guardrails.input_guard import PRIORITY

    checks = (*PRIORITY, "too_long")
    QUESTIONS.labels("answered", "none")
    QUESTIONS.labels("error", "exception")
    for reason in REFUSAL_REASONS:
        QUESTIONS.labels("refused", reason)
    for check in checks:
        QUESTIONS.labels("blocked", f"blocked_{check}")
        GUARD_BLOCKS.labels(check)
    for outcome in ("answered", "refused", "blocked"):
        ANSWER_SECONDS.labels(outcome)
    for stage in RECORDED_STAGES:
        STAGE_SECONDS.labels(stage)
    for call in ("answer", "rewrite"):
        LLM_ERRORS.labels(call)
        for kind in ("prompt", "completion"):
            LLM_TOKENS.labels(call, kind)
    for result in ("hit", "miss"):
        CACHE.labels(result)
    for rating in ("up", "down"):
        FEEDBACK.labels(rating)


def outcome_of(answer: dict) -> str:
    reason = answer.get("reason") or ""
    if reason.startswith("blocked_"):
        return "blocked"
    return "refused" if answer.get("refused") else "answered"


def record_answer(answer: dict) -> None:
    """Count one finished question (answered, refused or blocked) from its AnswerResult dict."""
    outcome = outcome_of(answer)
    reason = answer.get("reason") or "none"
    QUESTIONS.labels(outcome, reason).inc()
    timings = answer.get("timings_ms") or {}
    total = timings.get("total")
    if total is None:  # a blocked question: only the guard ran
        total = timings.get("guard", 0.0)
    ANSWER_SECONDS.labels(outcome).observe(float(total) / 1000)
    for stage in RECORDED_STAGES:
        if stage in timings and timings[stage] is not None:
            STAGE_SECONDS.labels(stage).observe(float(timings[stage]) / 1000)
    if outcome == "blocked":
        GUARD_BLOCKS.labels(reason.removeprefix("blocked_")).inc()
        return
    CACHE.labels("hit" if answer.get("cached_retrieval") else "miss").inc()
    for call, usage in (answer.get("tokens") or {}).items():
        for kind in ("prompt", "completion"):
            if usage.get(kind):
                LLM_TOKENS.labels(call, kind).inc(usage[kind])
    if reason == "llm_unavailable":
        LLM_ERRORS.labels("answer").inc()
    guard = answer.get("guard") or {}
    if guard.get("passages_dropped"):
        PASSAGES_DROPPED.inc(guard["passages_dropped"])
    for kind, n in (guard.get("redacted") or {}).items():
        REDACTIONS.labels(kind).inc(n)


def record_error() -> None:
    QUESTIONS.labels("error", "exception").inc()


def render() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST


def metric_names() -> set[str]:
    """Every series name this module exports (with the _bucket/_sum/_count/_total forms)."""
    names: set[str] = set()
    for m in (HTTP_REQUESTS, HTTP_LATENCY, QUESTIONS, ANSWER_SECONDS, STAGE_SECONDS, LLM_TOKENS,
              LLM_ERRORS, GUARD_BLOCKS, PASSAGES_DROPPED, REDACTIONS, RATE_LIMITED, CACHE,
              FEEDBACK, INGEST_QUEUE, DOCUMENTS, INGEST_JOBS, INGEST_POLL_ERRORS,
              INGEST_LAST_POLL):  # fmt: skip
        for family in m.describe():
            for sample_suffix in ("", "_total", "_bucket", "_sum", "_count"):
                names.add(family.name + sample_suffix)
    return names
