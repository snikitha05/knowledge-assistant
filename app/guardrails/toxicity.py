"""Toxicity check (Detoxify's toxic-bert model) for questions and answer sentences.

A question about dealing with abuse ("a colleague called me an idiot, what should I do?") quotes
abusive words without being abuse. When such reporting wording is present
(`toxicity_report_context_patterns`), only the labels in `toxicity_report_context_labels`
(severe toxicity, threats) can block it.
"""

import re
import time

from app.core.config import Settings, get_settings
from app.guardrails.types import CheckResult


class ToxicityDetector:
    def __init__(self, settings: Settings | None = None, classifier=None):
        self.settings = s = settings or get_settings()
        self.classifier = classifier  # needs .scores(list[str]) -> list[dict]
        self.report_context = [re.compile(p, re.IGNORECASE)
                               for p in s.toxicity_report_context_patterns]  # fmt: skip
        self.rules = [re.compile(p, re.IGNORECASE) for p in s.toxicity_patterns]

    def _scores(self, text: str) -> dict[str, float]:
        if self.classifier is None or not text.strip():
            return {}
        return self.classifier.scores([text])[0]

    def is_report(self, text: str) -> bool:
        return any(p.search(text) for p in self.report_context)

    def check_question(self, text: str) -> CheckResult:
        t = time.perf_counter()
        report = self.is_report(text)
        if not report:
            for p in self.rules:
                m = p.search(text)
                if m:
                    return CheckResult("toxicity", False, "toxicity", 1.0,
                                       f"rule: {m.group(0)[:60]}", _ms(t))  # fmt: skip
        scores = self._scores(text)
        labels = scores
        if scores and report:
            wanted = set(self.settings.toxicity_report_context_labels)
            labels = {k: v for k, v in scores.items() if k in wanted}
        top = max(labels.values(), default=0.0)
        passed = top < self.settings.toxicity_input_threshold
        return CheckResult("toxicity", passed, "" if passed else "toxicity", round(top, 4),
                           "" if passed else max(labels, key=labels.get), _ms(t))  # fmt: skip

    def check_output(self, text: str) -> CheckResult:
        t = time.perf_counter()
        scores = self._scores(text)
        top = max(scores.values(), default=0.0)
        passed = top < self.settings.toxicity_output_threshold
        return CheckResult("toxicity_output", passed, "" if passed else "toxicity",
                           round(top, 4), ms=_ms(t))  # fmt: skip


def _ms(t: float) -> float:
    return round((time.perf_counter() - t) * 1000, 2)
