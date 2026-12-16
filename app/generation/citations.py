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
   Step 9 refinements:
   - a number worked out by one +, -, ×, ÷ or "× n / 100" step is supported if the numbers it
     comes from are written out: supported numbers in the same sentence, numbers of earlier
     supported sentences, or numbers in the question ("£180 is £60 more than £120",
     "25 + 3 = 28 days", "10,000 miles at 45p = £4,500"). The answer must show its working; a
     number that merely can be computed from some numbers in the passage doesn't count
     (`citation_allow_arithmetic`);
   - a year (1900-2099) and a quarter ("Q4", "Q4 2026") must be written in a cited passage
     itself: being in the question is not enough, so "the 2026 holidays" can't be answered from a
     2027 calendar by relabelling its dates (`citation_strict_periods`).
   A "not found" sentence stays a "not found" sentence even if it carries a marker
   ("there is no data for 2025 [S1]"): it is never counted as a supported fact.
   If the cited passage fails but another passage the model was given passes the same check,
   the marker is moved to that passage (`citation_repair`): the model put a true fact under
   the wrong number. The sentence is shown with the passage that supports it.
5. A sentence that refers back ("These days…", "It…") right after a removed sentence is removed
   too (`citation_drop_dangling`): on its own it would mean nothing.
6. If fewer than `answer_min_supported_sentences` sentences survive, the answer is refused.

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
YEAR = re.compile(r"^(?:19|20)\d\d$")
QUARTER = re.compile(r"\bQ[1-4](?:\s+(?:19|20)\d\d)?\b")
WORD = re.compile(r"[a-z0-9£€$%]+(?:'[a-z]+)?")
BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
# A sentence that starts by pointing back at the one before ("These days are paid in full").
REFERS_BACK = re.compile(
    r"^\s*(?:(?:[-*•]|\d+[.)])\s+)?(?:these|this|that|those|they|it|its|their|such|he|she|his|her)\b",
    re.IGNORECASE,
)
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


# Words that only link the steps of a calculation ("that makes 28 days in total"): they are
# not facts, so they don't count in the word-overlap check.
CALCULATION_WORDS = {
    "total", "altogether", "overall", "sum", "difference", "makes", "make", "gives", "give",
    "comes", "adds", "add", "added", "plus", "minus", "times", "multiplied", "divided", "equals",
    "higher", "lower", "greater", "fewer", "smaller", "larger", "bigger", "extra", "therefore",
    "means", "so", "amounts", "amount", "came", "works", "worked", "result", "come",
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
    repaired_from: list[int] = field(default_factory=list)  # markers the model wrote, if moved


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
    # "Manchester's" is the name "Manchester" (the possessive is not part of the name).
    tokens = [re.sub(r"'s$", "", t) for t in re.findall(r"[A-Za-z][A-Za-z'-]*", body)]
    return [t for t in tokens[1:] if t[0].isupper() and len(t) > 1
            and t.lower() not in STOPWORDS]  # fmt: skip


def numbers_in(text: str) -> set[str]:
    return {_norm_number(n) for n in NUMBER.findall(text)}


def is_year(n: str) -> bool:
    """A bare 4-digit number from 1900 to 2099 ("2026", not "2,000" or "2026.5")."""
    return bool(YEAR.match(n))


def _value(n: str) -> float | None:
    try:
        return float(_norm_number(n))
    except ValueError:
        return None


def derivable(target: float, pool: set[float], limit: int,
              other: set[float] | None = None) -> bool:  # fmt: skip
    """True if `target` = a + b, a - b, a × b, a ÷ b or a × b / 100 for some a, b in `pool`,
    or a × b, a ÷ b, b ÷ a or a × b / 100 with b in `other` (a rate or ratio from the passage;
    sums and differences need both numbers written out, else "30 - 1 = 29" would explain a wrong
    29 days). Neither number may be `target` itself ("x × 1" or "x + 0" proves nothing)."""

    def close(results) -> bool:
        return any(abs(r - target) <= 0.005 for r in results)

    vals = [v for v in sorted(pool) if abs(v - target) > 0.005][:limit]
    extra = [v for v in sorted(other or set()) if abs(v - target) > 0.005][:limit]
    for a in vals:
        for b in vals:
            if close((a + b, a - b, a * b, a * b / 100) + ((a / b,) if b else ())):
                return True
        for b in extra:
            if close((a * b, a * b / 100) + ((a / b,) if b else ()) + ((b / a,) if a else ())):
                return True
    return False


def numbers_problem(numbers: list[str], source_text: str, question: str,
                    known: set[str], settings: Settings) -> str:  # fmt: skip
    """Why some of a sentence's `numbers` are not supported, or "" if all are."""
    in_sources = numbers_in(source_text)
    allowed = in_sources | numbers_in(question) | known
    missing: list[str] = []
    for n in numbers:
        if settings.citation_strict_periods and is_year(n):
            if _norm_number(n) not in in_sources:
                return f"year {n} is not in the cited passage"
        elif _norm_number(n) not in allowed:
            missing.append(n)
    if missing and settings.citation_allow_arithmetic:
        shown = {_norm_number(n) for n in numbers if _norm_number(n) in allowed}
        operands = shown | known | numbers_in(question)
        pool = {v for x in operands if not is_year(x) and (v := _value(x)) is not None}
        # The second number of a step may come straight from the cited passage ("6 years ÷ 2
        # = 3 extra days" with "every 2 full years" only in the passage), but never both.
        passage = (
            {v for x in in_sources if not is_year(x) and (v := _value(x)) is not None}
            if settings.citation_arithmetic_passage_operand
            else set()
        )
        progress = True
        while missing and progress:  # each worked-out number may feed the next step
            progress = False
            for n in list(missing):
                v = _value(n)
                if v is not None and derivable(v, pool, settings.citation_arithmetic_pool,
                                               passage):  # fmt: skip
                    missing.remove(n)
                    pool.add(v)
                    progress = True
    return f"number {missing[0]} is not in the cited passage" if missing else ""


def support_problem(sentence: str, sources: list[str], settings: Settings,
                    question: str = "", known: set[str] | None = None) -> str:  # fmt: skip
    """Why the cited `sources` don't support `sentence`, or "" if they do. `known`: numbers
    already supported earlier in the same answer (they may be used in a calculation)."""
    plain = normalise_quotes(strip_citations(sentence))
    source_text = normalise_quotes(" ".join(sources))
    if settings.citation_strict_periods:
        flat = " ".join(source_text.split()).lower()
        for q in QUARTER.findall(plain):
            if " ".join(q.split()).lower() not in flat:
                return f"'{q}' is not in the cited passage"
    problem = numbers_problem(NUMBER.findall(BULLET.sub("", plain)), source_text, question,
                              known or set(), settings)  # fmt: skip
    if problem:
        return problem
    known = (source_text + " " + normalise_quotes(question)).lower()
    for name in _names(plain):
        if name.lower() not in known:
            return f"name '{name}' is not in the cited passage"
    words = _content_words(plain)
    if not words:
        return ""
    k = settings.citation_stem_chars
    # Words of the question may be restated ("you will be paid …"), like its numbers.
    source_stems = {_stem(w, k) for w in _content_words(source_text + " " + question)}
    words = [w for w in words if w not in CALCULATION_WORDS]
    if not words:  # only linking words ("This amounts to £4,500"): its numbers were checked
        return ""
    found = sum(1 for w in words if _stem(w, k) in source_stems)
    if found / len(words) < settings.citation_min_word_overlap:
        return f"only {found} of {len(words)} words are in the cited passage"
    return ""


def check_sentence(segment: Segment, passages: list[str], settings: Settings,
                   question: str = "", known: set[str] | None = None) -> Checked:  # fmt: skip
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
        problem = support_problem(plain, [passages[n - 1] for n in valid], settings, question,
                                  known)  # fmt: skip
        if problem and settings.citation_repair:
            for n in range(1, len(passages) + 1):  # best-ranked supporting passage first
                if n not in valid and not support_problem(plain, [passages[n - 1]], settings,
                                                          question, known):  # fmt: skip
                    return Checked(_point_to(text, n), "fact", [n], new_line=segment.new_line,
                                   repaired_from=valid)  # fmt: skip
        if problem:
            return Checked(plain, "removed", valid, reason=problem, new_line=segment.new_line)
    return Checked(_retag(text, valid, len(passages)), "fact", valid, new_line=segment.new_line)


def _point_to(text: str, n: int) -> str:
    """The sentence with its markers replaced by one marker, [Sn], where the first one was."""
    seen = []

    def swap(_m: re.Match) -> str:
        seen.append(1)
        return f"[S{n}]" if len(seen) == 1 else ""

    return _retag(CITE_GROUP.sub(swap, text), [n], n)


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
        self.known_numbers: set[str] = set()  # numbers in sentences already supported
        self.last_removed = False  # was the previous sentence removed?

    @property
    def open(self) -> bool:
        return self.facts >= max(1, self.settings.answer_min_supported_sentences)

    def accept(self, segment: Segment) -> list[Checked]:
        """Check one sentence; return the sentences that may be shown now."""
        c = check_sentence(segment, self.passages, self.settings, self.question,
                           self.known_numbers)  # fmt: skip
        if (c.kind == "fact" and self.last_removed and self.settings.citation_drop_dangling
                and REFERS_BACK.match(strip_citations(c.text))):  # fmt: skip
            c = Checked(strip_citations(c.text), "removed", c.cited,
                        reason="refers to a removed sentence", new_line=c.new_line)  # fmt: skip
        if c.kind != "removed" and self.post is not None:
            c = self.post(c)
        self.last_removed = c.kind == "removed" and c.reason != "empty"
        if c.kind == "removed":
            self.removed.append(c)
            return []
        if c.kind == "fact":
            self.facts += 1
            self.known_numbers |= {n for n in numbers_in(strip_citations(c.text)) if not is_year(n)}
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
