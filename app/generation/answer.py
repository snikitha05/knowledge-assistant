"""Answer a question from the passages the user may read, with checked citations, streamed.

    retrieve (Step 3) → no passages? → polite refusal (the model is not called)
                      → number passages [S1]..[Sn] → qwen3 streams its reply
                      → cut into sentences → CitationFilter keeps supported ones
                      → kept sentences are streamed word by word
                      → nothing kept? → polite refusal

`Answerer.stream()` yields events (plain dicts, ready to send as JSON / server-sent events):

    {"type": "retrieval", "standalone_question": ..., "passages": 5, "rewritten": false}
    {"type": "token", "text": "Annual "}          ← many of these, one per word
    {"type": "done", "answer": {...AnswerResult...}}

A removed sentence is never streamed: each sentence is checked before its words are sent.
"""

import asyncio
import re
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from functools import lru_cache

from app.core.access import AccessScope
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.generation.citations import Checked, CitationFilter, SentenceSplitter, join_checked
from app.generation.llm import LLMError
from app.generation.prompts import Prompt, load_prompt
from app.retrieval.retriever import Passage, RetrievalResult

log = get_logger(__name__)
WORDS = re.compile(r"\S+\s*")


@dataclass
class Source:
    id: str  # "S1": the marker used in the answer
    number: int
    doc_id: str
    title: str
    source: str  # file name
    heading_path: list[str]
    page: int | None
    snippet: str
    url: str  # link to the original file (the API turns it into a signed, absolute link)
    score: float  # re-ranker score
    text: str = ""  # the whole passage, shown when the citation is clicked


@dataclass
class AnswerResult:
    question: str
    standalone_question: str
    answer: str
    refused: bool
    # no_passages | unsafe_passages | no_supported_sentences | llm_unavailable | blocked_<check>
    reason: str = ""
    sources: list[Source] = field(default_factory=list)  # only the passages the answer cites
    passages_given: int = 0
    removed: list[dict] = field(default_factory=list)  # sentences taken out, and why
    raw_answer: str = ""  # the model's reply before checking (for logs and evaluation)
    prompt: str = ""
    cached_retrieval: bool = False
    timings_ms: dict[str, float] = field(default_factory=dict)
    # Guardrail summary: input decision, passages dropped as unsafe, items redacted in the answer.
    guard: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def passage_label(p: Passage) -> str:
    pl = p.payload
    where = pl.get("heading_text") or pl.get("title") or pl.get("source") or ""
    page = f" (page {pl['page']})" if pl.get("page") else ""
    return f"{pl.get('source', '')} — {where}{page}"


def passage_text(p: Passage) -> str:
    """What the model sees for one passage, and what the support check compares against."""
    pl = p.payload
    heading = pl.get("heading_text") or pl.get("title") or ""
    text = p.text
    return f"{heading}\n{text}" if heading and not text.startswith(heading) else text


def format_passages(passages: list[Passage]) -> str:
    return "\n\n".join(
        f"[S{i}] Source: {passage_label(p)}\n{passage_text(p)}" for i, p in enumerate(passages, 1)
    )


def make_source(n: int, p: Passage, settings: Settings) -> Source:
    pl = p.payload
    text = " ".join(p.text.split())
    limit = settings.source_snippet_chars
    snippet = text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"
    doc_id = str(pl.get("doc_id", ""))
    return Source(
        id=f"S{n}", number=n, doc_id=doc_id, title=pl.get("title") or pl.get("source", ""),
        source=pl.get("source", ""), heading_path=list(pl.get("heading_path") or []),
        page=pl.get("page"), snippet=snippet,
        url=settings.source_file_url.format(doc_id=doc_id) if doc_id else "",
        score=round(p.rerank_score, 4), text=p.text[: settings.source_text_max_chars],
    )  # fmt: skip


def words_of(items: list[Checked], started: bool) -> list[str]:
    """Split released sentences into word tokens, with the right space/newline in front."""
    out: list[str] = []
    for i, c in enumerate(items):
        sep = ("\n" if c.new_line else " ") if (started or i) else ""
        pieces = WORDS.findall(c.text)
        if pieces:
            pieces[0] = sep + pieces[0]
            pieces[-1] = pieces[-1].rstrip()
            out += pieces
    return out


class Answerer:
    def __init__(self, retriever, llm, settings: Settings | None = None,
                 prompt: Prompt | None = None, *, output_guard=None,
                 passage_guard=None):  # fmt: skip
        self.retriever = retriever
        self.llm = llm
        # Step 6 guardrails (None = not used, e.g. in unit tests of the answer logic):
        # output_guard: OutputGuard (per-sentence redaction, toxicity, format, length);
        # passage_guard: InjectionDetector (drops passages with hidden instructions).
        self.output_guard = output_guard
        self.passage_guard = passage_guard
        self.settings = settings or get_settings()
        self.prompt = prompt or load_prompt(self.settings.answer_prompt, self.settings.prompts_dir)
        for key in ("refusal", "not_found", "unavailable"):
            if not self.prompt.extras.get(key):
                raise ValueError(f"prompt '{self.prompt.name}' needs a `{key}` text")

    @property
    def refusal(self) -> str:
        return self.prompt.extras["refusal"]

    def messages(self, question: str, passages: list[Passage]) -> list[dict[str, str]]:
        return self.prompt.render(passages=format_passages(passages), question=question,
                                  count=str(len(passages)),
                                  not_found=self.prompt.extras["not_found"])  # fmt: skip

    async def stream(
        self, question: str, scope: AccessScope, history: list[dict[str, str]] | None = None
    ) -> AsyncIterator[dict]:
        started = time.perf_counter()
        r: RetrievalResult = await self.retriever.retrieve(question, scope, history)
        timings = {"retrieval": r.timings_ms.get("total", 0.0)}
        result = AnswerResult(question, r.standalone_question, "", refused=False,
                              passages_given=len(r.passages), prompt=self.prompt.tag,
                              cached_retrieval=r.cached, timings_ms=timings)  # fmt: skip
        yield {"type": "retrieval", "standalone_question": r.standalone_question,
               "rewritten": r.rewritten, "passages": len(r.passages)}  # fmt: skip

        if r.refused:
            result.refused, result.reason, result.answer = True, "no_passages", self.refusal
            for w in WORDS.findall(self.refusal):
                yield {"type": "token", "text": w}
            yield self._done(result, started, user=scope.username)
            return

        passages = await self._safe_passages(r.passages, scope.username, result)
        if not passages:
            result.refused, result.reason, result.answer = True, "unsafe_passages", self.refusal
            for w in WORDS.findall(self.refusal):
                yield {"type": "token", "text": w}
            yield self._done(result, started, user=scope.username)
            return
        post = self.output_guard.new() if self.output_guard is not None else None
        checker = CitationFilter(
            [passage_text(p) for p in passages],
            self.settings,
            question=f"{question} {r.standalone_question}",
            post=post,
        )
        splitter = SentenceSplitter()
        raw, shown_any = "", False
        t_llm = time.perf_counter()
        first_token_ms = None
        try:
            async for piece in self.llm.stream_chat(self.messages(r.standalone_question, passages)):
                if first_token_ms is None:
                    first_token_ms = round((time.perf_counter() - t_llm) * 1000, 1)
                raw += piece
                for seg in splitter.feed(piece):
                    for w in words_of(checker.accept(seg), shown_any):
                        shown_any = True
                        yield {"type": "token", "text": w}
            for seg in splitter.flush():
                for w in words_of(checker.accept(seg), shown_any):
                    shown_any = True
                    yield {"type": "token", "text": w}
            for w in words_of(checker.finish(), shown_any):
                shown_any = True
                yield {"type": "token", "text": w}
        except LLMError as exc:
            log.error("answer_llm_failed", user=scope.username, error=str(exc))
            note = self.prompt.extras["unavailable"]
            sep = "\n\n" if shown_any else ""
            for i, w in enumerate(WORDS.findall(note)):
                yield {"type": "token", "text": (sep if i == 0 else "") + w}
            result.refused, result.reason = True, "llm_unavailable"
            result.answer = (checker.text() + sep + note) if shown_any else note
            result.raw_answer = raw
            result.sources = self._sources(checker, passages)
            yield self._done(result, started, user=scope.username)
            return
        timings["llm_first_token"] = first_token_ms or 0.0
        timings["llm"] = round((time.perf_counter() - t_llm) * 1000, 1)

        result.raw_answer = raw
        result.removed = [{"text": c.text, "reason": c.reason} for c in checker.removed]
        if post is not None and post.redacted:
            result.guard["redacted"] = dict(post.redacted)
        if checker.refused:
            result.refused, result.reason, result.answer = True, "no_supported_sentences", ""
            result.answer = self.refusal
            for w in WORDS.findall(self.refusal):
                yield {"type": "token", "text": w}
        else:
            result.answer = join_checked(checker.shown)
            result.sources = self._sources(checker, passages)
        yield self._done(result, started, user=scope.username)

    async def _safe_passages(self, passages: list[Passage], user: str,
                             result: AnswerResult) -> list[Passage]:  # fmt: skip
        """Drop passages with instructions hidden in them (they never reach the model)."""
        if self.passage_guard is None or not self.settings.guard_passage_injection:
            return passages
        t = time.perf_counter()
        checks = await asyncio.to_thread(
            lambda: [self.passage_guard.check_passage(passage_text(p)) for p in passages]
        )
        safe = [p for p, c in zip(passages, checks, strict=True) if c.passed]
        result.timings_ms["passage_scan"] = round((time.perf_counter() - t) * 1000, 1)
        dropped = [(p, c) for p, c in zip(passages, checks, strict=True) if not c.passed]
        if dropped:
            result.guard["passages_dropped"] = len(dropped)
            details = [{"source": p.payload.get("source"), "id": p.id, "reason": c.reason,
                        "detail": c.detail} for p, c in dropped]  # fmt: skip
            log.warning("passage_injection_dropped", user=user, passages=details)
        return safe

    def _sources(self, checker: CitationFilter, passages: list[Passage]) -> list[Source]:
        return [make_source(n, passages[n - 1], self.settings) for n in sorted(checker.cited)]

    def _done(self, result: AnswerResult, started: float, user: str) -> dict:
        result.timings_ms["total"] = round((time.perf_counter() - started) * 1000, 1)
        log.info("answer_done", user=user, refused=result.refused, reason=result.reason,
                 passages=result.passages_given, cited=[s.id for s in result.sources],
                 removed=len(result.removed), prompt=result.prompt,
                 timings_ms=result.timings_ms)  # fmt: skip
        return {"type": "done", "answer": result.to_dict()}

    async def answer(self, question: str, scope: AccessScope,
                     history: list[dict[str, str]] | None = None) -> AnswerResult:  # fmt: skip
        """The whole answer at once (same checks as streaming)."""
        final: dict | None = None
        async for event in self.stream(question, scope, history):
            if event["type"] == "done":
                final = event["answer"]
        assert final is not None
        final["sources"] = [Source(**s) for s in final["sources"]]
        return AnswerResult(**final)


@lru_cache
def get_answerer() -> Answerer:
    """The real pipeline (loads bge-m3 and the re-ranker on first use)."""
    from app.generation.llm import get_llm
    from app.guardrails.classifier import get_injection_classifier, get_toxicity_classifier
    from app.guardrails.injection import InjectionDetector
    from app.guardrails.output_guard import OutputGuard
    from app.guardrails.toxicity import ToxicityDetector
    from app.retrieval.retriever import build_retriever

    s = get_settings()
    prompt = load_prompt(s.answer_prompt, s.prompts_dir)
    output_guard = OutputGuard(s, toxicity=ToxicityDetector(s, get_toxicity_classifier()),
                               system_prompt=prompt.system)  # fmt: skip
    return Answerer(
        build_retriever(),
        get_llm(),
        s,
        prompt,
        output_guard=output_guard,
        passage_guard=InjectionDetector(s, get_injection_classifier()),
    )
