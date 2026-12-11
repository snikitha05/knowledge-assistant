"""Langfuse tracing (Step 7): one trace per question, one timed span per stage.

    chat (trace: user, conversation, prompt version, masked question → answer)
    ├─ input_guard      the Step 6 input checks (decision, masked items, ms per check)
    ├─ rewrite          follow-up rewrite (an LLM generation with tokens when it ran)
    ├─ cache            retrieval cache lookup (hit / miss)
    ├─ embed · search · rerank
    ├─ passage_scan     hidden-instruction scan of the retrieved passages
    ├─ llm              the answer generation: model, prompt version, passages used [S#],
    │                   tokens in/out, time to first token, the model's raw reply
    └─ citation_check   sentences kept / removed (and why), output-guard redactions

The trace ID is the API request's OpenTelemetry trace ID, so a log line, a request and a trace
can be matched. Thumbs up / down on an answer become a `user_feedback` score on its trace.

Personal data: the question is already masked by the input guard, the documents were masked at
ingestion, and the model's reply and the answer are masked again here before they are sent.

If Langfuse is switched off or cannot be reached, every call here does nothing: an answer must
never fail because of monitoring.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger(__name__)


def mask_text(value: Any) -> Any:
    """Mask personal data / secrets in a string (or the strings inside lists and dicts)."""
    from app.guardrails.log_masking import _mask

    try:
        return _mask(value)
    except Exception:
        return "<UNMASKABLE>"


def usage_details(usage: dict | None) -> dict | None:
    """Ollama token counts → Langfuse usage ("input"/"output"), or None when unknown."""
    if not usage:
        return None
    return {"input": int(usage.get("prompt", 0)), "output": int(usage.get("completion", 0))}


class Stage:
    """One span. All methods are safe to call when tracing is off."""

    def __init__(self, obs=None):
        self.obs = obs

    def update(self, **kwargs) -> None:
        if self.obs is None:
            return
        try:
            self.obs.update(**kwargs)
        except Exception as exc:  # pragma: no cover - SDK problems must never break an answer
            log.debug("langfuse_update_failed", error=str(exc))

    def end(self) -> None:
        if self.obs is None:
            return
        try:
            self.obs.end()
        except Exception as exc:  # pragma: no cover
            log.debug("langfuse_end_failed", error=str(exc))
        self.obs = None


class QuestionTrace:
    """The trace of one question. `QuestionTrace()` (no root) is the do-nothing version."""

    def __init__(self, root=None, trace_id: str | None = None, url: str | None = None):
        self.root = root
        self.trace_id = trace_id
        self.url = url

    @property
    def active(self) -> bool:
        return self.root is not None

    def start(self, name: str, *, as_type: str = "span", **kwargs) -> Stage:
        if self.root is None:
            return Stage()
        try:
            return Stage(self.root.start_observation(name=name, as_type=as_type, **kwargs))
        except Exception as exc:
            log.debug("langfuse_span_failed", stage=name, error=str(exc))
            return Stage()

    @contextmanager
    def stage(self, name: str, *, as_type: str = "span", **kwargs) -> Iterator[Stage]:
        """Time a stage: `with trace.stage("search", input=...) as st: … st.update(output=…)`."""
        st = self.start(name, as_type=as_type, **kwargs)
        try:
            yield st
        except BaseException as exc:
            st.update(level="ERROR", status_message=f"{type(exc).__name__}: {exc}"[:500])
            raise
        finally:
            st.end()

    def set_question(self, question: str, conversation_id: str | None = None) -> None:
        """The (masked) question as the trace's input; the conversation groups traces."""
        if self.root is None:
            return
        try:
            from langfuse import LangfuseOtelSpanAttributes as A

            masked = mask_text(question)
            self.root.update(input=masked)
            self.root.set_trace_io(input=masked)
            if conversation_id:
                self.root._otel_span.set_attribute(A.TRACE_SESSION_ID, conversation_id)
        except Exception as exc:
            log.debug("langfuse_input_failed", error=str(exc))

    def record(self, name: str, *, as_type: str = "span", **kwargs) -> None:
        """A stage that has already happened (e.g. the input guard, which ran before the trace)."""
        self.start(name, as_type=as_type, **kwargs).end()

    def finish(self, *, output: Any = None, tags: list[str] | None = None,
               metadata: dict | None = None, level: str | None = None) -> None:  # fmt: skip
        if self.root is None:
            return
        try:
            out = mask_text(output)
            self.root.update(output=out, metadata=metadata or None, level=level)
            self.root.set_trace_io(output=out)
            if tags:
                from langfuse import LangfuseOtelSpanAttributes as A

                self.root._otel_span.set_attribute(A.TRACE_TAGS, sorted(set(tags)))
            self.root.end()
        except Exception as exc:
            log.debug("langfuse_finish_failed", error=str(exc))
        self.root = None


class Tracer:
    """Creates question traces and feedback scores. `client` is a Langfuse client (or a fake)."""

    def __init__(self, settings: Settings | None = None, client=None):
        self.settings = settings or get_settings()
        self.client = client

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def start_question(self, *, user: str, prompt_version: str,
                       metadata: dict | None = None) -> QuestionTrace:  # fmt: skip
        """Start the trace as the question arrives (before the input checks). The question is
        added with `QuestionTrace.set_question` once it has been masked."""
        if self.client is None:
            return QuestionTrace()
        try:
            from langfuse import LangfuseOtelSpanAttributes as A

            from app.observability.otel import current_ids

            ids = current_ids()
            trace_id = ids[0] if ids else self.client.create_trace_id()
            root = self.client.start_observation(
                trace_context={"trace_id": trace_id}, name=self.settings.langfuse_trace_name,
                as_type="chain", version=prompt_version,
                metadata={"prompt_version": prompt_version, **(metadata or {})},
            )  # fmt: skip
            otel = root._otel_span
            otel.set_attribute(A.TRACE_NAME, self.settings.langfuse_trace_name)
            otel.set_attribute(A.TRACE_USER_ID, user)
            otel.set_attribute(A.VERSION, prompt_version)
            s = self.settings
            url = f"{s.langfuse_host}/project/{s.langfuse_init_project_id}/traces/{trace_id}"
            return QuestionTrace(root, trace_id, url)
        except Exception as exc:
            log.warning("langfuse_trace_failed", error=str(exc))
            return QuestionTrace()

    def score_feedback(self, trace_id: str | None, rating: str, comment: str | None) -> bool:
        """Attach a thumbs up (1) / down (0) to the answer's trace."""
        if self.client is None or not trace_id:
            return False
        try:
            self.client.create_score(
                name=self.settings.langfuse_feedback_score_name, trace_id=trace_id,
                value=1.0 if rating == "up" else 0.0, data_type="NUMERIC",
                comment=mask_text(comment) if comment else None,
                score_id=f"{trace_id}-feedback",  # clicking again updates the same score
            )  # fmt: skip
            return True
        except Exception as exc:
            log.warning("langfuse_score_failed", error=str(exc))
            return False

    def flush(self) -> None:
        if self.client is not None:
            try:
                self.client.flush()
            except Exception as exc:  # pragma: no cover
                log.debug("langfuse_flush_failed", error=str(exc))


def make_client(settings: Settings):
    """A real Langfuse client, or None when switched off / keys missing."""
    s = settings
    secret = s.langfuse_secret_key.get_secret_value()
    if not (s.langfuse_enabled and s.langfuse_public_key and secret):
        return None
    try:
        from langfuse import Langfuse

        from app.observability.otel import get_provider

        return Langfuse(public_key=s.langfuse_public_key, secret_key=secret,
                        base_url=s.langfuse_host, timeout=s.langfuse_timeout_seconds,
                        flush_at=s.langfuse_flush_at,
                        flush_interval=s.langfuse_flush_interval_seconds,
                        environment=s.app_env, tracer_provider=get_provider(s))  # fmt: skip
    except Exception as exc:
        log.warning("langfuse_unavailable", error=str(exc))
        return None


@lru_cache
def get_tracer() -> Tracer:
    s = get_settings()
    return Tracer(s, make_client(s))
