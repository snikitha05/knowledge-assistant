"""Check the model's citations and keep only sentences the cited passages support.

The answer prompt numbers the passages [S1]..[Sn] and asks for a marker after every sentence.
For each sentence (or bullet line) of the model's reply:

1. Find its markers: `[S2]`, `[S1][S3]`, `[S1, S3]`, `[s2]`.
2. Remove markers that point to a passage that doesn't exist (e.g. `[S9]` with 5 passages).
3. A sentence with no valid marker is removed, except:
   - a "not found" sentence ("I couldn't find … in the documents"): it states no facts;
   - a short lead-in ending in ":" with no numbers ("The hotel limits are:"): kept only if a
     supported sentence follows it.
4. Support check (optional, on by default): every number in the sentence must appear in a cited
   passage (or in the question: restating "£25,000" from the question is fine), so must every
   capitalised name ("Daniel Reyes", "Finance Director"), and at least
   `citation_min_word_overlap` of its content words must appear in a cited passage too.
   A "not found" sentence stays a "not found" sentence even if it carries a marker
   ("there is no data for 2025 [S1]"): it is never counted as a supported fact.
5. If fewer than `answer_min_supported_sentences` sentences survive, the answer is refused.

`CitationFilter` works on one sentence at a time, so streamed answers are checked as they come
in and a removed sentence is never shown. `SentenceSplitter` cuts the streamed text into
sentences, waiting until a sentence's trailing markers have arrived.
"""

import re
from dataclasses import dataclass, field

from app.core.config import Settings, get_settings

# One marker group: [S1] / [S1, S3] / [S1;S2] / [s 2] / [S1, 3]
CITE_GROUP = re.compile(r"\[\s*S\s*\d+(?:\s*[,;]\s*S?\s*\d+)*\s*\]", re.IGNORECASE)
CITE_NUM = re.compile(r"\d+")
# A sentence ends at . ! ? (plus closing quotes/brackets and any trailing markers), when the next
# text starts after a space. The lookahead needs that next character, so a streamed sentence is
# only cut once we know no more markers follow it.
BOUNDARY = re.compile(r"""[.!?]["'”’)]*(?:\s*\[\s*S[^\]]*\])*(?=\s+[^\s\[])""", re.IGNORECASE)
ABBREVIATIONS = {
    "e.g", "i.e", "etc", "mr", "mrs", "ms", "dr", "no", "vs", "approx", "ext", "st", "inc",
    "ltd", "co", "dept", "fig", "max", "min", "tel", "jan", "feb", "mar", "apr", "jun", "jul",
    "aug", "sep", "sept", "oct", "nov", "dec",
}  # fmt: skip
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
WORD = re.compile(r"[a-z0-9£€$%]+(?:'[a-z]+)?")
BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
NOT_FOUND = re.compile(
    r"(couldn'?t|could not|can'?t|cannot|unable to|did not|didn'?t) (find|locate|see)"
    r"|(is|are) not (mentioned|covered|included|stated|given|specified|provided|available)"
    r"|(do|does|did)(n'?t| not) (contain|mention|cover|include|say|specify|provide|state)"
    r"|no (information|details|mention|data) (about|on|of|regarding|for)"
    r"|not (found|covered) in the (company )?(documents|passages|sources)",
    re.IGNORECASE,
)
STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "of", "to", "in", "on", "at", "by", "for",
    "with", "from", "as", "is", "are", "was", "were", "be", "been", "being", "it", "its",
    "this", "that", "these", "those", "there", "their", "they", "them", "you", "your", "yours",
    "we", "our", "i", "my", "me", "he", "she", "his", "her", "has", "have", "had", "do", "does",
    "did", "will", "would", "can", "could", "should", "may", "might", "must", "shall", "not",
    "no", "yes", "so", "than", "then", "also", "which", "who", "whom", "what", "when", "where",
    "how", "all", "any", "each", "per", "up", "out", "about", "into", "over", "after", "before",
    "within", "only", "more", "most", "less", "such", "other", "s", "according", "states",
    "stated", "says", "document", "documents", "policy", "passage", "source", "company",
    "employee", "employees", "you're", "it's", "there's",
}  # fmt: skip


@dataclass
class Segment:
    """One sentence or bullet line of the reply. `new_line`: it starts a new line."""

    text: str
    new_line: bool = False


@dataclass
class Checked:
    text: str  # the sentence with only valid, tidied markers
    kind: str  # fact | not_found | connector | removed
    cited: list[int] = field(default_factory=list)
    reason: str = ""  # why it was removed
    new_line: bool = False


def normalise_quotes(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')


def cited_numbers(text: str) -> list[int]:
    """Passage numbers cited in `text`, in order, without repeats."""
    out: list[int] = []
    for group in CITE_GROUP.findall(text):
        for n in CITE_NUM.findall(group):
            if int(n) not in out:
                out.append(int(n))
    return out


def strip_citations(text: str) -> str:
    out = re.sub(r"[ \t]{2,}", " ", CITE_GROUP.sub("", text))
    return re.sub(r"\s+([.,;!?])", r"\1", out).strip()


def is_not_found(text: str) -> bool:
    return bool(NOT_FOUND.search(normalise_quotes(text)))


def _is_abbreviation(text: str, dot: int) -> bool:
    words = re.findall(r"[A-Za-z.]+$", text[:dot])
    if not words:
        return False
    w = words[0].lower().rstrip(".")
    return w in ABBREVIATIONS or (len(w) == 1 and w.isalpha())


def _cut_line(line: str, final: bool) -> tuple[list[str], str]:
    """Split one line into finished sentences and an unfinished tail."""
    out, start = [], 0
    for m in BOUNDARY.finditer(line):
        if line[m.start()] == "." and _is_abbreviation(line, m.start()):
            continue
        sentence = line[start : m.end()].strip()
        if sentence:
            out.append(sentence)
        start = m.end()
    tail = line[start:]
    if final:
        if tail.strip():
            out.append(tail.strip())
        tail = ""
    return out, tail


class SentenceSplitter:
    """Feed streamed text in; get whole sentences (`Segment`s) out as soon as they're complete."""

    def __init__(self):
        self.buf = ""
        self.new_line = True  # the next sentence starts a new line

    def _emit(self, sentences: list[str]) -> list[Segment]:
        out = []
        for s in sentences:
            out.append(Segment(s, self.new_line))
            self.new_line = False
        return out

    def feed(self, piece: str) -> list[Segment]:
        self.buf += piece
        out: list[Segment] = []
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            sentences, _ = _cut_line(line, final=True)
            out += self._emit(sentences)
            if line.strip():
                self.new_line = True
        sentences, self.buf = _cut_line(self.buf, final=False)
        return out + self._emit(sentences)

    def flush(self) -> list[Segment]:
        sentences, self.buf = _cut_line(self.buf, final=True)
        return self._emit(sentences)


def split_sentences(text: str) -> list[Segment]:
    sp = SentenceSplitter()
    return sp.feed(text) + sp.flush()


def _stem(word: str, n: int) -> str:
    return word[:n]


def _content_words(text: str) -> list[str]:
    words = WORD.findall(normalise_quotes(text).lower())
    # Anything with a digit ("£25", "45p", "g4") is left to the number check.
    return [w for w in words
            if w not in STOPWORDS and not any(ch.isdigit() for ch in w) and len(w) > 1]  # fmt: skip


def _norm_number(n: str) -> str:
    n = n.replace(",", "")
    return n[:-2] if n.endswith(".00") else n


def _names(text: str) -> list[str]:
    """Capitalised words that are not the first word of the sentence (or of a bullet)."""
    body = BULLET.sub("", text)
    tokens = re.findall(r"[A-Za-z][A-Za-z'-]*", body)
    return [t for t in tokens[1:] if t[0].isupper() and len(t) > 1
            and t.lower() not in STOPWORDS]  # fmt: skip


def numbers_in(text: str) -> set[str]:
    return {_norm_number(n) for n in NUMBER.findall(text)}


def support_problem(sentence: str, sources: list[str], settings: Settings,
                    question: str = "") -> str:  # fmt: skip
    """Why the cited `sources` don't support `sentence`, or "" if they do."""
    plain = normalise_quotes(strip_citations(sentence))
    source_text = normalise_quotes(" ".join(sources))
    source_numbers = numbers_in(source_text) | numbers_in(question)
    for n in NUMBER.findall(BULLET.sub("", plain)):
        if _norm_number(n) not in source_numbers:
            return f"number {n} is not in the cited passage"
    known = (source_text + " " + normalise_quotes(question)).lower()
    for name in _names(plain):
        if name.lower() not in known:
            return f"name '{name}' is not in the cited passage"
    words = _content_words(plain)
    if not words:
        return ""
    k = settings.citation_stem_chars
    source_stems = {_stem(w, k) for w in _content_words(source_text)}
    found = sum(1 for w in words if _stem(w, k) in source_stems)
    if found / len(words) < settings.citation_min_word_overlap:
        return f"only {found} of {len(words)} words are in the cited passage"
    return ""


def check_sentence(segment: Segment, passages: list[str], settings: Settings,
                   question: str = "") -> Checked:  # fmt: skip
    """Check one sentence against the numbered passages (`passages[0]` is [S1])."""
    text = segment.text
    cited = cited_numbers(text)
    valid = [n for n in cited if 1 <= n <= len(passages)]
    plain = strip_citations(text)
    if not re.search(r"[A-Za-z0-9]", plain):
        return Checked("", "removed", reason="empty", new_line=segment.new_line)
    if is_not_found(plain):
        return Checked(plain, "not_found", new_line=segment.new_line)
    if not settings.guard_output_citations:  # citation check switched off: keep the sentence
        return Checked(_retag(text, valid, len(passages)), "fact", valid, new_line=segment.new_line)
    if not valid:
        if plain.endswith(":") and not NUMBER.search(plain):
            return Checked(plain, "connector", new_line=segment.new_line)
        reason = "cites a source that doesn't exist" if cited else "no citation"
        return Checked(plain, "removed", reason=reason, new_line=segment.new_line)
    if settings.citation_overlap_check:
        problem = support_problem(plain, [passages[n - 1] for n in valid], settings, question)
        if problem:
            return Checked(plain, "removed", valid, reason=problem, new_line=segment.new_line)
    return Checked(_retag(text, valid, len(passages)), "fact", valid, new_line=segment.new_line)


def _retag(text: str, valid: list[int], count: int) -> str:
    """Rewrite each marker group to `[S1][S3]` with only existing passages; drop the rest."""

    def fix(m: re.Match) -> str:
        nums = [int(n) for n in CITE_NUM.findall(m.group(0)) if 1 <= int(n) <= count]
        return "".join(f"[S{n}]" for n in dict.fromkeys(nums))

    out = CITE_GROUP.sub(fix, text)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([.,;!?])", r"\1", out)  # "days [S1] ." → "days [S1]."
    out = re.sub(r"(\])(?=[A-Za-z])", r"\1 ", out)
    return out.strip()


class CitationFilter:
    """Decide, sentence by sentence, what may be shown. Nothing is released until enough
    sentences are supported; a lead-in (":") is released only before a supported sentence."""

    def __init__(self, passages: list[str], settings: Settings | None = None,
                 question: str = "", post=None):  # fmt: skip
        self.passages = passages
        self.question = question
        self.settings = settings or get_settings()
        # Output guardrails, run on each sentence that passed (Checked → Checked).
        self.post = post
        self.facts = 0
        self.pending: list[Checked] = []  # held back until enough facts are supported
        self.shown: list[Checked] = []
        self.removed: list[Checked] = []
        self.cited: list[int] = []

    @property
    def open(self) -> bool:
        return self.facts >= max(1, self.settings.answer_min_supported_sentences)

    def accept(self, segment: Segment) -> list[Checked]:
        """Check one sentence; return the sentences that may be shown now."""
        c = check_sentence(segment, self.passages, self.settings, self.question)
        if c.kind != "removed" and self.post is not None:
            c = self.post(c)
        if c.kind == "removed":
            self.removed.append(c)
            return []
        if c.kind == "fact":
            self.facts += 1
            self.cited += [n for n in c.cited if n not in self.cited]
            self.pending.append(c)
            return self._release() if self.open else []
        if c.kind == "not_found" and self.open:
            self.shown.append(c)
            return [c]
        self.pending.append(c)  # connector, or "not found" before any fact
        return []

    def _release(self) -> list[Checked]:
        out = self.pending
        self.pending = []
        self.shown += out
        return out

    def finish(self) -> list[Checked]:
        """At the end: release trailing "not found" notes (not dangling lead-ins)."""
        if not self.open:
            return []
        out = [c for c in self.pending if c.kind == "not_found"]
        self.removed += [c for c in self.pending if c.kind == "connector"]
        self.pending = []
        self.shown += out
        return out

    @property
    def refused(self) -> bool:
        return not self.open

    def text(self) -> str:
        return join_checked(self.shown)


def join_checked(items: list[Checked]) -> str:
    out = ""
    for c in items:
        if out:
            out += "\n" if c.new_line else " "
        out += c.text
    return out


def filter_answer(raw: str, passages: list[str], settings: Settings | None = None,
                  question: str = "") -> CitationFilter:  # fmt: skip
    """Check a whole reply at once (the same rules as streaming)."""
    f = CitationFilter(passages, settings, question)
    for seg in split_sentences(raw):
        f.accept(seg)
    f.finish()
    return f
