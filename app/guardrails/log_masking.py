"""structlog processor: masks personal data and secrets in chosen log fields.

The chat route already logs only the masked question; this is the safety net for every other log
line (fields in `log_mask_fields`, e.g. `question`, `answer`, `text`). Strings inside lists and
dicts of those fields are masked too.
"""

from functools import lru_cache

from app.core.config import get_settings


@lru_cache(maxsize=1)
def _masker():
    from app.guardrails.pii import PiiMasker

    s = get_settings()
    return PiiMasker(s, s.pii_input_entities, s.pii_input_min_score)


def _mask(value):
    if isinstance(value, str):
        return _masker().mask(value)[0] if value else value
    if isinstance(value, list | tuple):
        return [_mask(v) for v in value]
    if isinstance(value, dict):
        return {k: _mask(v) for k, v in value.items()}
    return value


def mask_log_fields(_logger, _method, event_dict: dict) -> dict:
    s = get_settings()
    if not s.guard_log_masking:
        return event_dict
    for key in s.log_mask_fields:
        if key in event_dict:
            try:
                event_dict[key] = _mask(event_dict[key])
            except Exception:  # never lose a log line because masking failed
                event_dict[key] = "<UNMASKABLE>"
    return event_dict
