"""JSON logging with structlog. Every line carries the current request_id (via contextvars)."""

import logging
import sys

import structlog

_SHARED_PROCESSORS = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
    structlog.processors.StackInfoRenderer(),
    structlog.processors.format_exc_info,
]


def _mask_fields(logger, method, event_dict):
    from app.guardrails.log_masking import mask_log_fields

    return mask_log_fields(logger, method, event_dict)


def _trace_ids(logger, method, event_dict):
    from app.observability.otel import add_trace_ids

    return add_trace_ids(logger, method, event_dict)


_SHARED_PROCESSORS.insert(1, _trace_ids)  # right after request_id (Step 7)


def configure_logging(level: str = "INFO", stream=None) -> None:
    """Route both structlog and standard-library logging (uvicorn etc.) to JSON on stdout."""
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_SHARED_PROCESSORS,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())

    # uvicorn installs its own handlers; make it use ours.
    # Its access log is replaced by our request-ID middleware.
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True

    structlog.configure(
        processors=[
            *_SHARED_PROCESSORS,
            _mask_fields,  # personal data / secrets in question, answer… fields (Step 6)
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
