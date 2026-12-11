"""Input checks on every question, before it is saved, logged, searched or sent to the model.

    length (cheap, first) ─► all at the same time (asyncio.gather, each in a worker thread):
                             • personal data + secrets masked   (guard_pii_input)
                             • prompt injection / jailbreak     (guard_injection_rules / _model)
                             • toxicity                         (guard_toxicity_input)
                             • off-topic                        (guard_topic)
                             • other people's details or pay    (guard_pii_fishing)

(Rate limits are applied to the route itself, before any of this; see `rate_limit.py`.)
Every check is switched on/off in config. The decision carries the masked question, which is the
only form of the question used from here on.
"""

import asyncio
import re
import time
from collections import Counter
from functools import lru_cache

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.guardrails.injection import InjectionDetector
from app.guardrails.messages import GuardMessages, load_messages
from app.guardrails.pii import PiiMasker
from app.guardrails.topic import TopicGuard
from app.guardrails.toxicity import ToxicityDetector
from app.guardrails.types import CheckResult, GuardDecision

log = get_logger(__name__)

MASK_TOKEN = re.compile(r"<[A-Z_]+>")
SENTENCE = re.compile(r"[^.!?]+(?:[.!?]+|$)")


def without_masked_sentences(question: str) -> str:
    """Drop sentences holding a mask token, unless that would leave nothing."""
    if not MASK_TOKEN.search(question):
        return question
    kept = [s.strip() for s in SENTENCE.findall(question)
            if s.strip() and not MASK_TOKEN.search(s)]  # fmt: skip
    return " ".join(kept) if kept else question


# When several checks fail, the user is told about the first of these.
PRIORITY = ["injection", "jailbreak", "prompt_leak", "pii_fishing", "toxicity", "off_topic"]


class InputGuard:
    def __init__(self, settings: Settings | None = None, *, injection: InjectionDetector,
                 toxicity: ToxicityDetector, topic: TopicGuard, masker: PiiMasker,
                 messages: GuardMessages):  # fmt: skip
        self.settings = settings or get_settings()
        self.injection, self.toxicity, self.topic = injection, toxicity, topic
        self.masker, self.messages = masker, messages

    def too_long(self, question: str) -> bool:
        return (self.settings.guard_input_length
                and len(question) > self.settings.chat_question_max_chars)  # fmt: skip

    async def check(self, question: str, roles: tuple[str, ...] | list[str] = ()) -> GuardDecision:
        s = self.settings
        started = time.perf_counter()
        if self.too_long(question):
            msg = self.messages.get("too_long", max_chars=s.chat_question_max_chars)
            cut = question[: s.chat_question_max_chars]
            return GuardDecision(allowed=False, masked_question=cut, search_question=cut,
                                 reason="too_long", message=msg,
                                 checks=[CheckResult("length", False, "too_long")])  # fmt: skip

        jobs: list = []
        masked: tuple[str, dict] = (question, {})
        if s.guard_pii_input:

            def mask() -> CheckResult:
                nonlocal masked
                t = time.perf_counter()
                text, counts = self.masker.mask(question)
                masked = (text, dict(Counter(counts)))
                return CheckResult("pii", True, detail=",".join(sorted(counts)), ms=_ms(t))

            jobs.append(mask)
        if s.guard_injection_rules or s.guard_injection_model:
            jobs.append(lambda: self.injection.check_question(question))
        if s.guard_toxicity_input:
            jobs.append(lambda: self.toxicity.check_question(question))
        if s.guard_topic:
            jobs.append(lambda: self.topic.check_topic(question))
        if s.guard_pii_fishing:
            jobs.append(lambda: self.topic.check_pii_fishing(question, roles))

        checks: list[CheckResult] = list(
            await asyncio.gather(*(asyncio.to_thread(job) for job in jobs))
        )
        failed = [c for c in checks if not c.passed]
        reason = ""
        if failed:
            reasons = {c.reason for c in failed}
            reason = next((r for r in PRIORITY if r in reasons), failed[0].reason)
        search = masked[0]
        if s.guard_search_without_masked_sentences:
            search = without_masked_sentences(search)
        decision = GuardDecision(
            allowed=not failed, masked_question=masked[0], search_question=search, reason=reason,
            message=self.messages.get(reason) if reason else "", masked=masked[1], checks=checks,
            timings_ms={**{c.name: c.ms for c in checks},
                        "total": _ms(started)},
        )  # fmt: skip
        log.info("guard_input", allowed=decision.allowed, reason=reason,
                 failed=[f"{c.name}:{c.detail or c.reason}" for c in failed],
                 masked=decision.masked, timings_ms=decision.timings_ms)  # fmt: skip
        return decision


def _ms(t: float) -> float:
    return round((time.perf_counter() - t) * 1000, 2)


@lru_cache
def get_input_guard() -> InputGuard:
    """The real input guard (loads the DeBERTa and toxicity models on first use)."""
    from app.guardrails.classifier import get_injection_classifier, get_toxicity_classifier

    s = get_settings()
    return InputGuard(
        s,
        injection=InjectionDetector(s, get_injection_classifier()),
        toxicity=ToxicityDetector(s, get_toxicity_classifier()),
        topic=TopicGuard(s),
        masker=PiiMasker(s, s.pii_input_entities, s.pii_input_min_score),
        messages=load_messages(),
    )
