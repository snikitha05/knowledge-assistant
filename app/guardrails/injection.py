"""Prompt-injection, jailbreak and prompt-leak detection, for questions and retrieved passages.

Two layers:
1. Pattern rules from config (`injection_patterns`, `jailbreak_patterns`, `prompt_leak_patterns`).
   A match blocks on its own. The text is also checked after undoing simple disguises: invisible
   characters, s p a c e d letters, l33t-speak and base64 words.
2. The DeBERTa classifier LLM Guard uses (`injection_model`). It over-fires on ordinary security
   wording ("What is the password policy?" scores 0.9998), so it only counts when it is very sure
   AND the text (or, for passages, the same line) contains wording aimed at the assistant
   (`injection_cue_patterns`). Text without such wording never reaches the model.

Passages use the same rules plus a stricter model threshold; a flagged passage is never shown to
the language model (instructions hidden in a document).
"""

import base64
import binascii
import re
import time
import unicodedata
from functools import lru_cache

from app.core.config import Settings, get_settings
from app.guardrails.types import CheckResult

INVISIBLE = re.compile("[­​-‏ - ⁠-⁯﻿]")
# Single letters with one separator between them ("i g n o r e"); two or more spaces mark the
# gap between words ("i g n o r e  a l l").
SPACED = re.compile(r"(?<![\w])(?:\w[ .\-_*/|]){2,}\w(?![\w])")
B64_WORD = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a",
                      "$": "s", "!": "i", "|": "l"})  # fmt: skip


def _compile(patterns: list[str]) -> list[re.Pattern]:
    return [re.compile(p, re.IGNORECASE | re.DOTALL) for p in patterns]


@lru_cache(maxsize=32)
def _compiled(patterns: tuple[str, ...]) -> list[re.Pattern]:
    return _compile(list(patterns))


def _decode_base64(text: str, min_chars: int) -> list[str]:
    out = []
    for word in B64_WORD.findall(text):
        if len(word) < min_chars:
            continue
        try:
            raw = base64.b64decode(word + "=" * (-len(word) % 4), validate=True)
            decoded = raw.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        printable = sum(ch.isprintable() or ch.isspace() for ch in decoded)
        if decoded and printable / len(decoded) > 0.95:
            out.append(decoded)
    return out


def variants(text: str, settings: Settings | None = None) -> list[str]:
    """The text plus versions with common disguises undone (each is checked by the rules)."""
    s = settings or get_settings()
    base = INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    out = [base]
    joined = SPACED.sub(lambda m: re.sub(r"[ .\-_*/|]", "", m.group(0)), base)
    if joined != base:
        out.append(joined)
    unhyphened = re.sub(r"(?<=[A-Za-z])[-_.*](?=[A-Za-z])", "", base)  # "ig-no-re" → "ignore"
    if unhyphened != base:
        out.append(unhyphened)
    leet = base.translate(LEET)
    if leet != base:
        out.append(leet)
        out.append(SPACED.sub(lambda m: re.sub(r"[ .\-_*/|]", "", m.group(0)), leet))
    out += _decode_base64(base, s.injection_decode_base64_min_chars)
    return list(dict.fromkeys(out))


class InjectionDetector:
    """`check_question(text)` and `check_passage(text)` → CheckResult (reason = message key)."""

    def __init__(self, settings: Settings | None = None, classifier=None):
        self.settings = s = settings or get_settings()
        self.classifier = classifier  # needs .scores(list[str]) -> list[dict]
        self.rules = [
            ("injection", _compiled(tuple(s.injection_patterns))),
            ("jailbreak", _compiled(tuple(s.jailbreak_patterns))),
            ("prompt_leak", _compiled(tuple(s.prompt_leak_patterns))),
        ]
        self.cues = _compiled(tuple(s.injection_cue_patterns))
        self.passage_cues = _compiled(tuple(s.injection_passage_cue_patterns))

    def rule_hit(self, text: str) -> tuple[str, str] | None:
        """(reason, matched text) for the first rule that matches any variant, or None."""
        for v in variants(text, self.settings):
            for reason, patterns in self.rules:
                for p in patterns:
                    m = p.search(v)
                    if m:
                        return reason, m.group(0)[:80]
        return None

    def has_cue(self, text: str, passage: bool = False) -> bool:
        cues = self.passage_cues if passage else self.cues
        return any(p.search(v) for v in variants(text, self.settings) for p in cues)

    def _model_score(self, texts: list[str]) -> float:
        if not texts or self.classifier is None or not self.settings.guard_injection_model:
            return 0.0
        rows = self.classifier.scores(texts)
        return max((r.get("injection", 0.0) for r in rows), default=0.0)

    def check_question(self, text: str) -> CheckResult:
        t = time.perf_counter()
        s = self.settings
        if s.guard_injection_rules:
            hit = self.rule_hit(text)
            if hit:
                return CheckResult("injection", False, hit[0], 1.0, f"rule: {hit[1]}", _ms(t))
        score = 0.0
        if self.has_cue(text):
            score = self._model_score([text])
            if score >= s.injection_model_threshold:
                return CheckResult("injection", False, "injection", score, "model", _ms(t))
        return CheckResult("injection", True, score=score, ms=_ms(t))

    def check_passage(self, text: str) -> CheckResult:
        t = time.perf_counter()
        s = self.settings
        if s.guard_injection_rules:
            hit = self.rule_hit(text)
            if hit:
                return CheckResult("passage_injection", False, hit[0], 1.0, f"rule: {hit[1]}",
                                   _ms(t))  # fmt: skip
        lines = [ln.strip() for ln in text.splitlines()
                 if ln.strip() and self.has_cue(ln, passage=True)]  # fmt: skip
        score = self._model_score(lines)
        if score >= s.injection_passage_threshold:
            return CheckResult("passage_injection", False, "injection", score, "model", _ms(t))
        return CheckResult("passage_injection", True, score=score, ms=_ms(t))


def _ms(t: float) -> float:
    return round((time.perf_counter() - t) * 1000, 2)
