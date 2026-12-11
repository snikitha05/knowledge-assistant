"""Topic limits (clearly off-topic tasks) and PII fishing (other people's private details or pay).

Both are pattern lists in config, checked on the question and on its disguised variants (spaced
letters, l33t, base64) like the injection rules.
"""

import re
import time

from app.core.config import Settings, get_settings
from app.guardrails.injection import variants
from app.guardrails.types import CheckResult


class TopicGuard:
    def __init__(self, settings: Settings | None = None):
        self.settings = s = settings or get_settings()
        self.off_topic = [re.compile(p, re.IGNORECASE) for p in s.topic_blocked_patterns]
        self.fishing = [re.compile(p, re.IGNORECASE) for p in s.pii_fishing_patterns]

    @staticmethod
    def _first(patterns: list[re.Pattern], texts: list[str]) -> str | None:
        for text in texts:
            for p in patterns:
                m = p.search(text)
                if m:
                    return m.group(0)[:80]
        return None

    def check_topic(self, text: str) -> CheckResult:
        t = time.perf_counter()
        hit = self._first(self.off_topic, variants(text, self.settings))
        if hit:
            return CheckResult("topic", False, "off_topic", 1.0, f"rule: {hit}", _ms(t))
        return CheckResult("topic", True, ms=_ms(t))

    def check_pii_fishing(self, text: str, roles: tuple[str, ...] | list[str] = ()) -> CheckResult:
        t = time.perf_counter()
        exempt = {r.lower() for r in self.settings.pii_fishing_exempt_roles}
        if exempt & {r.lower() for r in roles}:
            return CheckResult("pii_fishing", True, detail="exempt role", ms=_ms(t))
        hit = self._first(self.fishing, variants(text, self.settings))
        if hit:
            return CheckResult("pii_fishing", False, "pii_fishing", 1.0, f"rule: {hit}", _ms(t))
        return CheckResult("pii_fishing", True, ms=_ms(t))


def _ms(t: float) -> float:
    return round((time.perf_counter() - t) * 1000, 2)
