"""Output checks on each answer sentence, after the citation check and before it is streamed.

    citation check (app/generation/citations.py, `guard_output_citations`)
      ─► format: drop <think> text, heading marks, table rows, copied system-prompt text
      ─► personal data + secrets redacted (`guard_output_pii`, `guard_output_secrets`)
      ─► toxic sentence removed (`guard_toxicity_output`)
      ─► nothing more is shown past `answer_max_chars`

`OutputGuard.new()` gives a per-answer `AnswerOutputGuard` (it counts characters and redactions).
"""

import re
from collections import Counter
from dataclasses import replace

from app.core.config import Settings, get_settings
from app.generation.citations import Checked
from app.guardrails.pii import PiiMasker
from app.guardrails.toxicity import ToxicityDetector

THINK = re.compile(r"<think>.*?(</think>|$)|</?think>", re.IGNORECASE | re.DOTALL)
HEADING = re.compile(r"^\s*#{1,6}\s+")
TABLE_ROW = re.compile(r"^\s*\|.*\||^\s*\|?\s*:?-{3,}")
WORD = re.compile(r"[a-z0-9']+")
CITE = re.compile(r"\[\s*S\s*\d+[^\]]*\]", re.IGNORECASE)


def ngrams(text: str, n: int) -> set[tuple[str, ...]]:
    words = WORD.findall(text.lower())
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


class OutputGuard:
    def __init__(self, settings: Settings | None = None, *, toxicity: ToxicityDetector | None,
                 system_prompt: str = ""):  # fmt: skip
        self.settings = s = settings or get_settings()
        self.toxicity = toxicity
        entities = []
        if s.guard_output_pii:
            entities += list(s.pii_output_entities)
        if s.guard_output_secrets:
            entities.append("SECRET")
        self.masker = PiiMasker(s, entities) if entities else None
        # Placeholders like {passages} are not part of the fixed system text, and quoted example
        # answers ("The primary carer gets 16 weeks…") may legitimately be said again.
        fixed = re.sub(r"\{[a-z_]+\}", " ", system_prompt)
        fixed = re.sub(r"[\"“][^\"”]*[\"”]", " ", fixed)
        self.prompt_ngrams = ngrams(fixed, s.system_prompt_leak_ngram) if fixed.strip() else set()

    def new(self) -> "AnswerOutputGuard":
        return AnswerOutputGuard(self)


class AnswerOutputGuard:
    def __init__(self, guard: OutputGuard):
        self.g = guard
        self.chars = 0
        self.redacted: Counter = Counter()

    def __call__(self, c: Checked) -> Checked:
        """Return the sentence to show (possibly redacted), or a `removed` one with a reason."""
        if c.kind not in ("fact", "not_found", "connector"):
            return c
        s = self.g.settings
        text = c.text
        if s.guard_output_format:
            text = THINK.sub("", text).strip()
            text = HEADING.sub("", text)
            if not text or TABLE_ROW.search(text):
                return replace(c, kind="removed", reason="format: table or empty")
            plain = CITE.sub("", text)
            copied = ngrams(plain, s.system_prompt_leak_ngram) & self.g.prompt_ngrams
            if copied:
                return replace(c, kind="removed", reason="format: copies the system prompt")
        if self.g.masker is not None:
            text, counts = self.g.masker.mask(text)
            self.redacted.update(counts)
        if s.guard_toxicity_output and self.g.toxicity is not None:
            r = self.g.toxicity.check_output(CITE.sub("", text))
            if not r.passed:
                return replace(c, kind="removed", reason=f"toxic ({r.score})")
        if self.chars + len(text) > s.answer_max_chars:
            return replace(c, kind="removed", reason="answer too long")
        self.chars += len(text) + 1
        return replace(c, text=text)
