"""Personal-data masking with Presidio's pattern recognizers (no large NLP model needed).

Masked by default: payment cards, bank accounts (IBAN), national insurance / social security
numbers, NHS numbers, passport numbers and personal (webmail) email addresses.
Work contact details (company emails, office phone numbers) are kept, because answering
"who do I contact?" is part of the assistant's job. The list is in config (`pii_entities`).
"""

import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from app.core.config import Settings, get_settings

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)\b")


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    entity: str
    score: float


@lru_cache(maxsize=1)
def _recognizers() -> dict[str, object]:
    from presidio_analyzer.predefined_recognizers import (
        CreditCardRecognizer,
        IbanRecognizer,
        NhsRecognizer,
        PhoneRecognizer,
        UkNinoRecognizer,
        UkPassportRecognizer,
        UsSsnRecognizer,
    )

    return {
        "CREDIT_CARD": CreditCardRecognizer(),
        "IBAN_CODE": IbanRecognizer(),
        "UK_NINO": UkNinoRecognizer(),
        "UK_NHS": NhsRecognizer(),
        "US_SSN": UsSsnRecognizer(),
        "UK_PASSPORT": UkPassportRecognizer(),
        "PHONE_NUMBER": PhoneRecognizer(supported_regions=("GB", "IE", "DE", "US")),
    }


@lru_cache(maxsize=8)
def _secret_patterns(patterns: tuple[str, ...]) -> list[re.Pattern]:
    return [re.compile(p) for p in patterns]


class PiiMasker:
    """`entities` defaults to the document list (`pii_entities`); questions use
    `pii_input_entities` and answers `pii_output_entities`. "SECRET" masks keys, tokens and
    written-out passwords (`secret_patterns`)."""

    def __init__(self, settings: Settings | None = None, entities: list[str] | None = None,
                 min_score: float | None = None):  # fmt: skip
        s = settings or get_settings()
        self.entities = list(entities if entities is not None else s.pii_entities)
        self.min_score = s.pii_min_score if min_score is None else min_score
        self.secret_patterns = _secret_patterns(tuple(s.secret_patterns))
        self.phone_fallback = re.compile(s.phone_fallback_pattern)
        self.phone_digits = (s.phone_fallback_min_digits, s.phone_fallback_max_digits)
        self.template = s.pii_mask_template
        self.personal_domains = {d.lower() for d in s.pii_personal_email_domains}
        self.context_window = s.pii_context_window_chars
        self.context_boost = s.pii_context_boost

    def _context_boost(self, text: str, start: int, recognizer) -> float:
        """Raise the score when a hint word ("passport", "NI number"...) is just before it.

        Presidio does this with a spaCy model; a word search is enough for these patterns.
        """
        window = text[max(0, start - self.context_window) : start].lower()
        words = getattr(recognizer, "context", None) or []
        return self.context_boost if any(w.lower() in window for w in words) else 0.0

    def find(self, text: str) -> list[Span]:
        spans: list[Span] = []
        recognizers = _recognizers()
        for entity in self.entities:
            if entity == "PERSONAL_EMAIL":
                spans += [
                    Span(m.start(), m.end(), entity, 1.0)
                    for m in _EMAIL.finditer(text)
                    if m.group(1).lower() in self.personal_domains
                ]
                continue
            if entity == "SECRET":
                spans += [Span(m.start(), m.end(), entity, 1.0)
                          for p in self.secret_patterns for m in p.finditer(text)
                          if m.end() > m.start()]  # fmt: skip
                continue
            if entity == "PHONE_NUMBER":
                for m in self.phone_fallback.finditer(text):
                    digits = sum(ch.isdigit() for ch in m.group(0))
                    if self.phone_digits[0] <= digits <= self.phone_digits[1]:
                        spans.append(Span(m.start(), m.end(), entity, self.min_score))
            recognizer = recognizers.get(entity)
            if recognizer is None:
                raise ValueError(f"Unknown PII entity in config: {entity}")
            results = recognizer.analyze(
                text, entities=list(recognizer.supported_entities), nlp_artifacts=None
            )
            for r in results or []:
                score = r.score + self._context_boost(text, r.start, recognizer)
                if score >= self.min_score:
                    spans.append(Span(r.start, r.end, entity, min(score, 1.0)))
        # Keep the strongest / longest span where spans overlap.
        spans.sort(key=lambda sp: (-sp.score, -(sp.end - sp.start)))
        kept: list[Span] = []
        for sp in spans:
            if all(sp.end <= k.start or sp.start >= k.end for k in kept):
                kept.append(sp)
        return sorted(kept, key=lambda sp: sp.start)

    def mask(self, text: str) -> tuple[str, Counter]:
        counts: Counter = Counter()
        if not text:
            return text, counts
        spans = self.find(text)
        for sp in reversed(spans):
            text = text[: sp.start] + self.template.format(entity=sp.entity) + text[sp.end :]
            counts[sp.entity] += 1
        return text, counts


def mask_document(doc, settings: Settings | None = None) -> dict[str, int]:
    """Mask personal data in every heading, paragraph and table cell. Returns counts."""
    masker = PiiMasker(settings)
    total: Counter = Counter()

    def m(text: str) -> str:
        masked, counts = masker.mask(text)
        total.update(counts)
        return masked

    for section in doc.sections:
        if section.heading:
            section.heading = m(section.heading)
            section.heading_path = [m(h) for h in section.heading_path]
        for block in section.blocks:
            if block.table is not None:
                block.table.headers = [m(h) for h in block.table.headers]
                block.table.rows = [[m(c) for c in row] for row in block.table.rows]
                block.text = block.table.to_markdown()
            else:
                block.text = m(block.text)
    return dict(total)
