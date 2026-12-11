"""OpenTelemetry (Step 7): FastAPI, httpx (calls to Ollama) and Redis are traced automatically.

- One TracerProvider per process, shared with Langfuse, so a question's Langfuse trace has the
  same trace ID as its API request.
- Every log line gets `trace_id` and `span_id` next to `request_id` (`add_trace_ids`), and each
  response carries the trace ID in `trace_id_header`.
- Where spans go is set by `otel_exporter`: "none" (IDs only; nothing extra runs locally),
  "console", or "otlp" (`otel_otlp_endpoint`). Langfuse only receives its own spans.
"""

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger(__name__)
_provider: TracerProvider | None = None
_libraries_done = False


def get_provider(settings: Settings | None = None) -> TracerProvider | None:
    """The process's TracerProvider (created and made global on first use), or None if off."""
    global _provider
    s = settings or get_settings()
    if not s.otel_enabled:
        return None
    if _provider is None:
        resource = Resource.create({"service.name": s.otel_service_name,
                                    "deployment.environment": s.app_env})  # fmt: skip
        provider = TracerProvider(resource=resource)
        exporter = None
        if s.otel_exporter == "console":
            exporter = ConsoleSpanExporter()
        elif s.otel_exporter == "otlp":
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(endpoint=s.otel_otlp_endpoint)
        elif s.otel_exporter != "none":
            raise ValueError(f"otel_exporter must be none, console or otlp: {s.otel_exporter!r}")
        if exporter is not None:
            provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _provider = provider
    return _provider


def instrument(app: FastAPI, settings: Settings | None = None) -> None:
    """Trace this app's requests, and (once per process) httpx and Redis calls."""
    global _libraries_done
    s = settings or get_settings()
    provider = get_provider(s)
    if provider is None:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider,
                                       excluded_urls=s.otel_excluded_urls)  # fmt: skip
    if not _libraries_done:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.redis import RedisInstrumentor

        HTTPXClientInstrumentor().instrument(tracer_provider=provider)
        RedisInstrumentor().instrument(tracer_provider=provider)
        _libraries_done = True


def current_ids() -> tuple[str, str] | None:
    """(trace_id, span_id) of the active span as hex, or None outside a trace."""
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return None
    return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")


def add_trace_ids(_logger, _method, event_dict: dict) -> dict:
    """structlog processor: link every log line to its trace."""
    ids = current_ids()
    if ids is not None:
        event_dict.setdefault("trace_id", ids[0])
        event_dict.setdefault("span_id", ids[1])
    return event_dict
