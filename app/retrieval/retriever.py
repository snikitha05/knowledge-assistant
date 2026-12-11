"""Find the best passages a user is allowed to read.

    question (+ history) → rewrite follow-up → cache? → embed → hybrid search filtered by the
    user's access groups (inside Qdrant) → re-rank → drop passages below the cut-off → top k

If no passage survives the cut-off, the result is `refused`: the answer step (Step 4) must say
it couldn't find this in the documents.
"""

import asyncio
import time
from dataclasses import asdict, dataclass, field

from app.core.access import AccessDenied, AccessScope
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.observability.tracing import QuestionTrace, usage_details
from app.retrieval.cache import RetrievalCache
from app.retrieval.rewriter import QuestionRewriter
from app.retrieval.vector_store import VectorStore

log = get_logger(__name__)


@dataclass
class Passage:
    id: str
    rerank_score: float
    search_score: float
    payload: dict

    @property
    def text(self) -> str:
        return self.payload.get("text", "")


@dataclass
class RetrievalResult:
    question: str  # as the user asked it
    standalone_question: str  # what was searched (after the follow-up rewrite)
    rewritten: bool
    passages: list[Passage] = field(default_factory=list)
    candidates: int = 0  # passages found by hybrid search before the cut-off
    cached: bool = False
    timings_ms: dict[str, float] = field(default_factory=dict)
    rewrite_usage: dict = field(default_factory=dict)  # tokens of the follow-up rewrite (Step 7)

    @property
    def refused(self) -> bool:
        return not self.passages


def rerank_text(payload: dict) -> str:
    heading = payload.get("heading_text") or payload.get("title") or ""
    text = payload.get("text", "")
    return f"{heading}\n{text}" if heading and not text.startswith(heading) else text


class Retriever:
    def __init__(
        self,
        *,
        embedder,
        store: VectorStore,
        reranker,
        rewriter: QuestionRewriter,
        cache: RetrievalCache | None = None,
        settings: Settings | None = None,
    ):
        self.embedder = embedder
        self.store = store
        self.reranker = reranker
        self.rewriter = rewriter
        self.cache = cache
        self.settings = settings or get_settings()

    async def retrieve(
        self, question: str, scope: AccessScope, history: list[dict[str, str]] | None = None,
        trace=None,
    ) -> RetrievalResult:  # fmt: skip
        """`trace`: an optional QuestionTrace (Step 7); each stage becomes a timed span."""
        if not isinstance(scope, AccessScope):
            raise AccessDenied("a user's access scope is required to search")
        s = self.settings
        timings: dict[str, float] = {}
        started = time.perf_counter()

        def lap(name: str, since: float) -> float:
            now = time.perf_counter()
            timings[name] = round((now - since) * 1000, 1)
            return now

        trace = trace or QuestionTrace()
        t = started
        with trace.stage("rewrite", as_type="generation" if history else "span",
                         input={"question": question, "history_messages": len(history or [])},
                         model=s.llm_model if history else None) as st:  # fmt: skip
            rw = await self.rewriter.rewrite(question, history)
            st.update(output=rw.question, usage_details=usage_details(rw.usage),
                      metadata={"rewritten": rw.rewritten, "note": rw.note,
                                "prompt_version": self.rewriter.prompt.tag})  # fmt: skip
        t = lap("rewrite", t)
        query = rw.question

        key = None
        if self.cache is not None:
            with trace.stage("cache", input=query) as st:
                version = await self.cache.index_version()
                key = self.cache.key(query, scope, self.rewriter.prompt.tag, version)
                hit = await self.cache.get(key)
                st.update(output={"hit": hit is not None, "index_version": version})
            t = lap("cache", t)
            if hit is not None:
                passages = [Passage(**p) for p in hit["passages"]]
                timings["total"] = round((time.perf_counter() - started) * 1000, 1)
                log.info("retrieval_cache_hit", user=scope.username, passages=len(passages))
                return RetrievalResult(question, query, rw.rewritten, passages,
                                       hit.get("candidates", 0), cached=True,
                                       timings_ms=timings, rewrite_usage=rw.usage)  # fmt: skip

        with trace.stage("embed", as_type="embedding", input=query,
                         model=s.embedding_model):  # fmt: skip
            emb = await asyncio.to_thread(self.embedder.embed_query, query)
        t = lap("embed", t)
        with trace.stage("search", as_type="retriever", input=query,
                         metadata={"limit": s.retrieval_candidates, "roles": scope.roles,
                                   "departments": scope.departments}) as st:  # fmt: skip
            hits = await asyncio.to_thread(
                self.store.hybrid_search, emb, s.retrieval_candidates, None, scope
            )
            st.update(output=[{"id": str(h.id), "source": h.payload.get("source"),
                               "score": round(float(h.score), 4)} for h in hits])  # fmt: skip
        t = lap("search", t)
        with trace.stage("rerank", input={"query": query, "candidates": len(hits)}) as st:
            scores = await asyncio.to_thread(
                self.reranker.score, query, [rerank_text(h.payload) for h in hits]
            )
            st.update(output=sorted(
                ({"source": h.payload.get("source"), "score": round(float(sc), 4)}
                 for h, sc in zip(hits, scores, strict=True)),
                key=lambda x: -x["score"])[: s.rerank_top_k * 2],
                metadata={"model": s.reranker_model, "min_score": s.rerank_min_score,
                          "top_k": s.rerank_top_k})  # fmt: skip
        t = lap("rerank", t)

        ranked = sorted(
            (Passage(h.id, float(sc), float(h.score), h.payload)
             for h, sc in zip(hits, scores, strict=True)),
            key=lambda p: p.rerank_score, reverse=True,
        )  # fmt: skip
        kept = [p for p in ranked if p.rerank_score >= s.rerank_min_score][: s.rerank_top_k]

        # Defence in depth: the filter is inside the search, but never return a passage the
        # user may not read even if the index were somehow mis-tagged.
        safe = [p for p in kept if scope.can_read(p.payload, s)]
        if len(safe) != len(kept):
            log.error("access_filter_mismatch", user=scope.username, dropped=len(kept) - len(safe))

        result = RetrievalResult(question, query, rw.rewritten, safe, len(hits), timings_ms=timings,
                                 rewrite_usage=rw.usage)  # fmt: skip
        if self.cache is not None and key is not None:
            await self.cache.set(key, {"passages": [asdict(p) for p in safe],
                                       "candidates": len(hits)})  # fmt: skip
        timings["total"] = round((time.perf_counter() - started) * 1000, 1)
        log.info("retrieval_done", user=scope.username, candidates=len(hits), kept=len(safe),
                 rewritten=rw.rewritten, timings_ms=timings)  # fmt: skip
        return result


def build_retriever(settings: Settings | None = None, redis=None) -> Retriever:
    """The real pipeline: bge-m3, Qdrant, bge-reranker-v2-m3, Ollama rewrite, Redis cache."""
    from app.generation.llm import get_llm
    from app.retrieval.cache import make_redis
    from app.retrieval.embedder import get_embedder
    from app.retrieval.reranker import get_reranker

    s = settings or get_settings()
    return Retriever(
        embedder=get_embedder(),
        store=VectorStore(settings=s),
        reranker=get_reranker(),
        rewriter=QuestionRewriter(get_llm(), s),
        cache=RetrievalCache(redis or make_redis(s), s),
        settings=s,
    )
