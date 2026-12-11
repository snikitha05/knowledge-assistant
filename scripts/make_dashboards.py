"""Write the Grafana dashboards and alert rules (Step 7): `make dashboards`.

    infra/grafana/dashboards/overview.json          "Overview"
    infra/grafana/dashboards/pipeline.json          "Answer speed"
    infra/grafana/dashboards/safety_ingestion.json  "Safety and ingestion"
    infra/grafana/provisioning/alerting/rules.yml   the alert rules (thresholds from config.py)

Grafana loads these files when it starts (and re-reads dashboards every 30 s). The files are
committed; a unit test checks they match what this script writes, so edit the script, not the
JSON, and run `make dashboards` (then `docker compose restart grafana` for alert changes).
"""

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.config import Settings, get_settings  # noqa: E402

DASHBOARDS = ROOT / "infra/grafana/dashboards"
ALERTS = ROOT / "infra/grafana/provisioning/alerting/rules.yml"
DS = {"type": "prometheus", "uid": "prometheus"}
FOLDER = "Knowledge Assistant"
# Routes that are polled by machines, left out of error rates and request counts.
POLLED = 'route!~"/metrics|/health|/ready"'


class Layout:
    """Places panels left to right on Grafana's 24-column grid, wrapping to new rows."""

    def __init__(self):
        self.x = self.y = self.row_h = 0
        self.panels: list[dict] = []
        self.next_id = 1

    def add(self, panel: dict, w: int, h: int) -> None:
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        panel["id"] = self.next_id
        panel["gridPos"] = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.next_id += 1
        self.x += w
        self.row_h = max(self.row_h, h)
        self.panels.append(panel)

    def row(self, title: str) -> None:
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        self.panels.append({"id": self.next_id, "type": "row", "title": title, "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})  # fmt: skip
        self.next_id += 1
        self.y += 1


def targets(*queries: tuple[str, str]) -> list[dict]:
    return [{"datasource": DS, "expr": expr, "legendFormat": legend, "refId": chr(65 + i),
             "range": True} for i, (expr, legend) in enumerate(queries)]  # fmt: skip


def stat(title: str, desc: str, expr: str, unit: str = "none", *, decimals: int | None = None,
         thresholds: list[tuple[float | None, str]] | None = None, mappings=None) -> dict:  # fmt: skip
    steps = [{"value": v, "color": c} for v, c in (thresholds or [(None, "blue")])]
    defaults: dict = {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps},
                      "color": {"mode": "thresholds"}, "mappings": mappings or []}  # fmt: skip
    if decimals is not None:
        defaults["decimals"] = decimals
    return {"type": "stat", "title": title, "description": desc, "datasource": DS,
            "targets": targets((expr, "")),
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "background", "graphMode": "none", "textMode": "value",
                        "justifyMode": "center"}}  # fmt: skip


def series(title: str, desc: str, *queries: tuple[str, str], unit: str = "none",
           stack: bool = False, bars: bool = False, min_zero: bool = True) -> dict:  # fmt: skip
    custom = {"drawStyle": "bars" if bars else "line", "lineWidth": 2, "fillOpacity": 25 if stack else 10,
              "showPoints": "auto", "spanNulls": True, "pointSize": 4,
              "stacking": {"mode": "normal" if stack else "none", "group": "A"}}  # fmt: skip
    defaults: dict = {"unit": unit, "custom": custom, "color": {"mode": "palette-classic"}}
    if min_zero:
        defaults["min"] = 0
    return {"type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "targets": targets(*queries), "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "desc"}}}  # fmt: skip


def bars(title: str, desc: str, expr: str, legend: str, unit: str = "none") -> dict:
    return {"type": "bargauge", "title": title, "description": desc, "datasource": DS,
            "targets": [{**targets((expr, legend))[0], "instant": True, "range": False}],
            "fieldConfig": {"defaults": {"unit": unit, "min": 0, "color": {"mode": "continuous-BlYlRd"},
                                         "thresholds": {"mode": "absolute",
                                                        "steps": [{"value": None, "color": "blue"}]}},
                            "overrides": []},
            "options": {"orientation": "horizontal", "displayMode": "gradient", "showUnfilled": True,
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "minVizHeight": 16, "maxVizHeight": 28, "valueMode": "color",
                        "namePlacement": "left", "sizing": "auto"}}  # fmt: skip


def dashboard(uid: str, title: str, desc: str, layout: Layout, links: list[str]) -> dict:
    return {"uid": uid, "title": title, "description": desc, "tags": ["knowledge-assistant"],
            "timezone": "browser", "schemaVersion": 41, "version": 1, "editable": True,
            "graphTooltip": 1, "refresh": "30s", "time": {"from": "now-6h", "to": "now"},
            "timepicker": {}, "templating": {"list": []}, "annotations": {"list": []},
            "links": [{"type": "dashboards", "tags": ["knowledge-assistant"], "asDropdown": False,
                       "title": "Other dashboards", "includeVars": False, "keepTime": True}],
            "panels": layout.panels}  # fmt: skip


# ---------------------------------------------------------------- shared PromQL pieces
def eq(**labels: str) -> str:
    """eq(outcome="refused") → 'outcome="refused"' (a PromQL label matcher)."""
    return ",".join(f'{k}="{v}"' for k, v in labels.items())


def inc(metric: str, labels: str = "", by: str = "", window: str = "$__range") -> str:
    sel = f"{metric}{{{labels}}}" if labels else metric
    grouping = f" by ({by})" if by else ""
    return f"sum{grouping}(increase({sel}[{window}]))"


ASKED = 'outcome=~"answered|refused"'  # questions that reached the documents (not blocked)
REFUSAL_RATE = (f'{inc("ka_questions_total", eq(outcome="refused"))}'
                f' / clamp_min({inc("ka_questions_total", ASKED)}, 1)')  # fmt: skip


def quantile(
    q: float, metric: str, labels: str = "", by: str = "", window="$__rate_interval"
) -> str:
    sel = f"{metric}_bucket{{{labels}}}" if labels else f"{metric}_bucket"
    keys = f"le, {by}" if by else "le"
    return f"histogram_quantile({q}, sum by ({keys}) (rate({sel}[{window}])))"


def error_rate(window: str) -> str:
    bad = (
        f'(sum(rate(ka_http_requests_total{{status=~"5..",{POLLED}}}[{window}])) or vector(0))'
        f' + (sum(rate(ka_questions_total{{outcome="error"}}[{window}])) or vector(0))'
    )
    return f"({bad}) / clamp_min(sum(rate(ka_http_requests_total{{{POLLED}}}[{window}])), 1e-9)"


# ---------------------------------------------------------------- dashboards
def overview(s: Settings) -> dict:
    L = Layout()
    L.row("At a glance (for the time range at the top right)")
    L.add(stat("Questions asked", "Every question typed in the chat or sent to the API, "
               "including blocked ones.", f'round({inc("ka_questions_total")})'), 4, 4)  # fmt: skip
    L.add(stat("Answered", "Questions answered from the documents, with citations.",
               f'round({inc("ka_questions_total", eq(outcome="answered"))})',
               thresholds=[(None, "green")]), 4, 4)  # fmt: skip
    L.add(stat("Refusal rate", "Share of questions (not counting blocked ones) where the assistant "
               "said the documents don't contain the answer. A sudden rise usually means "
               "documents are missing or search broke.", REFUSAL_RATE, "percentunit", decimals=0,
               thresholds=[(None, "green"), (0.3, "orange"), (s.alert_refusal_rate, "red")]), 4, 4)  # fmt: skip
    L.add(stat("Blocked by guardrails", "Questions stopped by the safety checks (prompt "
               "injection, salaries of others, toxic or off-topic…).",
               f'round({inc("ka_questions_total", eq(outcome="blocked"))})',
               thresholds=[(None, "purple")]), 4, 4)  # fmt: skip
    L.add(stat("Slowest answers (p95)", "95 out of 100 answers arrived faster than this "
               "(blocked questions not counted).",
               quantile(0.95, "ka_answer_duration_seconds", 'outcome!="blocked"', window="$__range"),
               "s", decimals=1,
               thresholds=[(None, "green"), (s.alert_p95_answer_seconds / 2, "orange"),
                           (s.alert_p95_answer_seconds, "red")]), 4, 4)  # fmt: skip
    L.add(stat("API", "Is Prometheus able to read the API's numbers right now?",
               'max(up{job="knowledge-api"})', thresholds=[(None, "red"), (1, "green")],
               mappings=[{"type": "value", "options": {"0": {"text": "DOWN"}, "1": {"text": "UP"}}}]), 4, 4)  # fmt: skip
    L.add(stat("Errors", "Share of API requests that failed (5xx) or answers that broke off. "
               "Alert above " + f"{s.alert_error_rate:.0%}.", error_rate("$__range"), "percentunit",
               decimals=1, thresholds=[(None, "green"), (s.alert_error_rate, "red")]), 4, 4)  # fmt: skip
    L.add(stat("Cache hit rate", "Share of searches answered from the Redis cache (same question, "
               "same access groups).",
               f'{inc("ka_retrieval_cache_total", eq(result="hit"))}'
               f' / clamp_min({inc("ka_retrieval_cache_total")}, 1)', "percentunit", decimals=0), 4, 4)  # fmt: skip
    L.add(stat("Thumbs up", "Answers people rated as helpful.",
               f'round({inc("ka_feedback_total", eq(rating="up"))})',
               thresholds=[(None, "green")]), 4, 4)  # fmt: skip
    L.add(stat("Thumbs down", "Answers people rated as not helpful. Open Langfuse and filter on "
               "the user_feedback score = 0 to read them.",
               f'round({inc("ka_feedback_total", eq(rating="down"))})',
               thresholds=[(None, "orange")]), 4, 4)  # fmt: skip
    L.add(stat("Thumbs-down rate", "Share of ratings that were thumbs down.",
               f'{inc("ka_feedback_total", eq(rating="down"))}'
               f' / clamp_min({inc("ka_feedback_total")}, 1)', "percentunit", decimals=0,
               thresholds=[(None, "green"), (0.25, "orange"), (0.5, "red")]), 4, 4)  # fmt: skip
    L.add(stat("Tokens used", "Words-pieces read and written by the language model (answers and "
               "follow-up rewrites).", f'round({inc("ka_llm_tokens_total")})', "short"), 4, 4)  # fmt: skip

    L.row("Over time")
    L.add(series("Questions per minute, by outcome", "answered = with citations; refused = "
                 "not in the documents; blocked = stopped by a guardrail; error = broke.",
                 ('sum by (outcome) (rate(ka_questions_total[$__rate_interval])) * 60', "{{outcome}}"),
                 unit="short", stack=True), 12, 8)  # fmt: skip
    L.add(series("Answer time", "How long people waited for a whole answer. The red line in the "
                 f"alert is {s.alert_p95_answer_seconds:.0f} s at p95.",
                 (quantile(0.5, "ka_answer_duration_seconds", 'outcome!="blocked"'), "median (p50)"),
                 (quantile(0.95, "ka_answer_duration_seconds", 'outcome!="blocked"'), "slowest 5% (p95)"),
                 unit="s"), 12, 8)  # fmt: skip
    L.add(series("Refusal rate", "Share of questions the documents could not answer, per 15 "
                 "minutes.", (REFUSAL_RATE.replace("$__range", "15m"), "refusal rate"),
                 unit="percentunit"), 8, 8)  # fmt: skip
    L.add(bars("Why questions were refused", "no_passages = nothing relevant found; "
               "no_supported_sentences = the model's sentences were not backed by the documents; "
               "llm_unavailable = the model could not be reached.",
               inc("ka_questions_total", 'outcome="refused"', "reason"), "{{reason}}"), 8, 8)  # fmt: skip
    L.add(series("Feedback", "Thumbs up and down given in the chat.",
                 ('sum by (rating) (increase(ka_feedback_total[$__rate_interval]))', "{{rating}}"),
                 unit="short", bars=True), 8, 8)  # fmt: skip
    L.add(series("Tokens per minute", "Language-model work: prompt = text read (question + "
                 "passages); completion = text written.",
                 ('sum by (call, kind) (rate(ka_llm_tokens_total[$__rate_interval])) * 60',
                  "{{call}} {{kind}}"), unit="short", stack=True), 12, 8)  # fmt: skip
    L.add(series("Errors", "Failed requests and broken answers, as a share of all requests.",
                 (error_rate("$__rate_interval"), "error rate"), unit="percentunit"), 12, 8)  # fmt: skip
    return dashboard("ka-overview", "Overview",
                     "How many questions, how many answered, how fast, and what people think.",
                     L, [])  # fmt: skip


def pipeline(s: Settings) -> dict:
    L = Layout()
    stages = 'stage!="llm_first_token"'
    L.row("Where the time goes")
    L.add(bars("Average time per stage", "For each step of answering a question, the average "
               "time it took in the selected period. The language model (llm) is normally the "
               "longest.",
               'sum by (stage) (increase(ka_stage_duration_seconds_sum[$__range])) / '
               'clamp_min(sum by (stage) (increase(ka_stage_duration_seconds_count[$__range])), 1)',
               "{{stage}}", "s"), 12, 10)  # fmt: skip
    L.add(stat("Time to first word (p95)", "How long until the model starts writing. Above about "
               "10 s, people think the assistant is stuck.",
               quantile(0.95, "ka_stage_duration_seconds", 'stage="llm_first_token"', window="$__range"),
               "s", decimals=1, thresholds=[(None, "green"), (5, "orange"), (10, "red")]), 6, 5)  # fmt: skip
    L.add(stat("Whole answer (p95)", "95 out of 100 answers were complete within this time.",
               quantile(0.95, "ka_answer_duration_seconds", 'outcome!="blocked"', window="$__range"),
               "s", decimals=1,
               thresholds=[(None, "green"), (s.alert_p95_answer_seconds / 2, "orange"),
                           (s.alert_p95_answer_seconds, "red")]), 6, 5)  # fmt: skip
    L.add(stat("Words written per answer", "Average tokens the model wrote per answer.",
               f'{inc("ka_llm_tokens_total", eq(call="answer", kind="completion"))}'
               f' / clamp_min({inc("ka_stage_duration_seconds_count", eq(stage="llm"))}, 1)',
               "short", decimals=0), 6, 5)  # fmt: skip
    L.add(stat("Model errors", "Times the language model (Ollama) could not be reached or broke off.",
               f'round({inc("ka_llm_errors_total")}) or vector(0)',
               thresholds=[(None, "green"), (1, "red")]), 6, 5)  # fmt: skip
    L.row("Each stage over time")
    L.add(series("Slowest 5% per stage (p95)", "guard = safety checks on the question; rewrite = "
                 "turning a follow-up into a full question; cache, embed, search, rerank = finding "
                 "passages; passage_scan = checking passages for hidden instructions; llm = writing.",
                 (quantile(0.95, "ka_stage_duration_seconds", stages, "stage"), "{{stage}}"),
                 unit="s"), 12, 9)  # fmt: skip
    L.add(series("Median per stage (p50)", "The typical time of each stage.",
                 (quantile(0.5, "ka_stage_duration_seconds", stages, "stage"), "{{stage}}"),
                 unit="s"), 12, 9)  # fmt: skip
    L.add(series("Time to first word", "Median and p95 time until the model's first word.",
                 (quantile(0.5, "ka_stage_duration_seconds", 'stage="llm_first_token"'), "median"),
                 (quantile(0.95, "ka_stage_duration_seconds", 'stage="llm_first_token"'), "p95"),
                 unit="s"), 12, 8)  # fmt: skip
    L.add(series("Tokens per minute", "prompt = read, completion = written.",
                 ('sum by (call, kind) (rate(ka_llm_tokens_total[$__rate_interval])) * 60',
                  "{{call}} {{kind}}"), unit="short"), 12, 8)  # fmt: skip
    L.row("API requests")
    L.add(series("Request time per route (p95)", "How long each API address takes. The chat "
                 "route includes the whole streamed answer.",
                 (quantile(0.95, "ka_http_request_duration_seconds", POLLED, "route"), "{{route}}"),
                 unit="s"), 12, 8)  # fmt: skip
    L.add(series("Requests per minute, by status", "200 = fine, 401 = not logged in, 429 = too "
                 "fast, 5xx = server error.",
                 (f'sum by (status) (rate(ka_http_requests_total{{{POLLED}}}[$__rate_interval])) * 60',
                  "{{status}}"), unit="short", stack=True), 12, 8)  # fmt: skip
    return dashboard("ka-pipeline", "Answer speed",
                     "How long each step of answering takes, and the language model's work.",
                     L, [])  # fmt: skip


def safety_ingestion(s: Settings) -> dict:
    L = Layout()
    L.row("Guardrails")
    L.add(bars("Blocked questions, by check", "injection = trying to override the instructions; "
               "pii_fishing = asking for other people's private details or pay; toxicity, "
               "off_topic…", inc("ka_guardrail_blocks_total", by="check"), "{{check}}"), 8, 8)  # fmt: skip
    L.add(series("Blocked questions over time", "Questions stopped by each safety check.",
                 ('sum by (check) (increase(ka_guardrail_blocks_total[$__rate_interval]))', "{{check}}"),
                 unit="short", bars=True, stack=True), 16, 8)  # fmt: skip
    L.add(stat("Rate-limited requests", "\"Please slow down\" replies (too many questions too "
               "fast, or too many login attempts).", f'round({inc("ka_rate_limited_total")}) or vector(0)',
               thresholds=[(None, "green"), (1, "orange")]), 6, 5)  # fmt: skip
    L.add(stat("Unsafe passages dropped", "Document passages that contained hidden instructions "
               "and were kept away from the model.", f'round({inc("ka_passages_dropped_total")}) or vector(0)',
               thresholds=[(None, "green"), (1, "red")]), 6, 5)  # fmt: skip
    L.add(stat("Items redacted from answers", "Personal data or secrets removed from answers "
               "before they were shown.", f'round({inc("ka_output_redactions_total")}) or vector(0)',
               thresholds=[(None, "green"), (1, "orange")]), 6, 5)  # fmt: skip
    L.add(stat("Blocked share", "Share of all questions stopped by a guardrail.",
               f'{inc("ka_questions_total", eq(outcome="blocked"))}'
               f' / clamp_min({inc("ka_questions_total")}, 1)', "percentunit", decimals=0,
               thresholds=[(None, "purple")]), 6, 5)  # fmt: skip
    L.row("Document ingestion")
    L.add(stat("Waiting in queue", "Uploads waiting for the worker. It should go back to 0 within "
               f"a minute or two; the alert fires after {s.alert_queue_stuck_minutes} minutes.",
               "max(ka_ingestion_queue_length)",
               thresholds=[(None, "green"), (1, "orange"), (10, "red")]), 6, 5)  # fmt: skip
    L.add(stat("Documents ready", "Documents processed and searchable.",
               'sum(ka_documents{status="done"})', thresholds=[(None, "green")]), 6, 5)  # fmt: skip
    L.add(stat("Documents failed", "Documents the worker could not read. The documents page in "
               "the chat (admin) shows the error.", 'sum(ka_documents{status="failed"})',
               thresholds=[(None, "green"), (1, "red")]), 6, 5)  # fmt: skip
    L.add(stat("Last check", "Seconds since the API last read the queue and the document counts "
               f"(every {s.metrics_poll_seconds:.0f} s).",
               "time() - max(ka_ingestion_last_poll_timestamp_seconds)", "s", decimals=0,
               thresholds=[(None, "green"), (s.metrics_poll_seconds * 4, "red")]), 6, 5)  # fmt: skip
    L.add(series("Queue length", "Uploads waiting for the worker over time.",
                 ("max(ka_ingestion_queue_length)", "waiting"), unit="short"), 8, 8)  # fmt: skip
    L.add(bars("Documents by status", "done = searchable; duplicate = same content as another "
               "file; failed = could not be read.", "sum by (status) (ka_documents)", "{{status}}"), 8, 8)  # fmt: skip
    L.add(bars("Upload jobs by status", "Every upload is a job. skipped_unchanged = the same file "
               "was uploaded again.", "sum by (status) (ka_ingestion_jobs)", "{{status}}"), 8, 8)  # fmt: skip
    return dashboard("ka-safety", "Safety and ingestion",
                     "What the guardrails stopped, and whether uploaded documents are processed.",
                     L, [])  # fmt: skip


# ---------------------------------------------------------------- alert rules
def rule(uid: str, title: str, expr: str, op: str, value: float, for_: str, window_s: int,
         summary: str, description: str, severity: str, no_data: str = "OK") -> dict:  # fmt: skip
    return {
        "uid": uid, "title": title, "condition": "C",
        "data": [
            {"refId": "A", "relativeTimeRange": {"from": window_s, "to": 0},
             "datasourceUid": DS["uid"],
             "model": {"refId": "A", "expr": expr, "instant": True, "range": False,
                       "datasource": DS, "intervalMs": 15000, "maxDataPoints": 43200}},
            {"refId": "B", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
             "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": "last",
                       "settings": {"mode": "dropNN"}, "datasource": {"type": "__expr__", "uid": "__expr__"}}},
            {"refId": "C", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
             "model": {"refId": "C", "type": "threshold", "expression": "B",
                       "conditions": [{"evaluator": {"type": op, "params": [value]}}],
                       "datasource": {"type": "__expr__", "uid": "__expr__"}}},
        ],
        "noDataState": no_data, "execErrState": "Error", "for": for_,
        "annotations": {"summary": summary, "description": description},
        "labels": {"severity": severity, "service": "knowledge-assistant"},
        "isPaused": False,
    }  # fmt: skip


def alert_rules(s: Settings) -> dict:
    asked = f"sum(increase(ka_questions_total{{{ASKED}}}[15m]))"
    refused = 'sum(increase(ka_questions_total{outcome="refused"}[15m]))'
    rules = [
        rule("ka-error-rate", f"Error rate above {s.alert_error_rate:.0%}", error_rate("5m"), "gt", s.alert_error_rate,
             "2m", 600, f"More than {s.alert_error_rate:.0%} of requests are failing.",
             "API requests answered with a server error (5xx), or answers that broke off, over "
             "the last 5 minutes. Look at ~/.knowledge-api.log and the Errors panel.", "critical"),
        rule("ka-slow-answers", f"Answers slow (p95 above {s.alert_p95_answer_seconds:.0f} s)",
             quantile(0.95, "ka_answer_duration_seconds", 'outcome!="blocked"', window="10m"),
             "gt", s.alert_p95_answer_seconds, "5m", 900,
             f"The slowest 5% of answers take longer than {s.alert_p95_answer_seconds:.0f} s.",
             "Usually Ollama is overloaded or the Mac is short of memory (`make mem`). The 'Answer "
             "speed' dashboard shows which stage is slow.", "warning"),
        rule("ka-queue-stuck", "Ingestion queue stuck",
             f"min_over_time(max(ka_ingestion_queue_length)[{s.alert_queue_stuck_minutes}m:])",
             "gt", 0, "1m", s.alert_queue_stuck_minutes * 60 + 300,
             f"Uploads have been waiting for {s.alert_queue_stuck_minutes} minutes.",
             "The queue has not been empty for a while: the worker is probably stopped or stuck. "
             "Check `docker compose ps` and `docker compose logs worker`.", "warning"),
        rule("ka-refusal-spike", "Refusal spike",
             f"({refused} / clamp_min({asked}, 1)) and on() ({asked} >= {s.alert_refusal_min_questions})",
             "gt", s.alert_refusal_rate, "5m", 1200,
             f"More than {s.alert_refusal_rate:.0%} of questions were refused in 15 minutes.",
             "The assistant keeps saying the documents don't contain the answer. Check that "
             "documents are indexed (`make documents`) and that Qdrant is up.", "warning"),
        rule("ka-api-down", "API not reachable", 'max(up{job="knowledge-api"})', "lt", 1, "2m",
             300, "Prometheus cannot reach the API's /metrics.",
             "The API on port 8000 is stopped or crashed. Start it with `make run`.", "critical",
             no_data="Alerting"),
    ]  # fmt: skip
    return {"apiVersion": 1,
            "groups": [{"orgId": 1, "name": "knowledge-assistant", "folder": FOLDER,
                        "interval": "1m", "rules": rules}]}  # fmt: skip


class _NoAliases(yaml.SafeDumper):
    """Write repeated values in full (no &id001 anchors), so the file reads plainly."""

    def ignore_aliases(self, data) -> bool:
        return True


HEADER = ("# Written by `make dashboards` (scripts/make_dashboards.py); thresholds come from\n"
          "# app/core/config.py (alert_*). Edit the script, not this file.\n")  # fmt: skip


def render_all(s: Settings) -> dict[Path, str]:
    out = {DASHBOARDS / f"{name}.json": json.dumps(fn(s), indent=2, ensure_ascii=False) + "\n"
           for name, fn in (("overview", overview), ("pipeline", pipeline),
                            ("safety_ingestion", safety_ingestion))}  # fmt: skip
    out[ALERTS] = HEADER + yaml.dump(alert_rules(s), Dumper=_NoAliases, sort_keys=False, allow_unicode=True,
                                          width=100)  # fmt: skip
    return out


def main() -> int:
    for path, text in render_all(get_settings()).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
