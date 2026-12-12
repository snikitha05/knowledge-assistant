"""Settings sweep (Step 9): chunk size, passages fetched, passages kept, relevance cut-off.

    uv run python -m eval.sweep                       every golden question, chunk sizes from
                                                      `sweep_chunk_sizes`
    uv run python -m eval.sweep --chunks 400,600      only these chunk sizes

How it works, so the sweep takes minutes instead of days:
  1. For each chunk size, the documents are chunked and embedded into a separate trial collection
     (`<qdrant_collection>_sweep_c<size>`). The live collection, Postgres and the cache are not
     touched. The current size reuses the live collection.
  2. Every golden question is searched once per chunk size with a wide net: the
     `sweep_max_candidates` best hybrid-search passages, all re-ranked, no cut-off. Follow-ups
     are rewritten first (the rewrite prompt from the settings), and the user's access filter
     applies as always.
  3. Every combination of candidates (`retrieval_candidates`), passages kept (`rerank_top_k`) and
     cut-off (`rerank_min_score`) is then replayed offline from those scores.

Scores per combination (the answer model is not involved; the best few combinations are then
checked with `make eval`):
    recall / MRR          as in the scorecard (first `eval_k` passages kept, answerable questions)
    answerable, none kept answerable questions left with no passage: a certain wrong refusal
    refusable, none kept  unanswerable/permission questions with no passage: a certain right refusal
    passages              average passages given to the model (more = longer prompt, slower)

Results: eval/reports/sweeps/<time>/retrieval.json and summary.md (git-ignored run folders).
"""

import argparse
import asyncio
import itertools
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from eval.golden import load_golden  # noqa: E402
from eval.metrics import recall_at_k, reciprocal_rank  # noqa: E402


def sweep_collection(settings: Settings, chunk: int) -> str:
    if chunk == settings.chunk_target_tokens:
        return settings.qdrant_collection
    return f"{settings.qdrant_collection}_sweep_c{chunk}"


async def build_collection(settings: Settings, chunk: int) -> int:
    """Chunk + embed every indexed document into the trial collection. Returns its size."""
    from sqlalchemy import select

    from app.core.db import make_engine, make_sessionmaker
    from app.core.models import DocStatus, Document
    from app.retrieval.embedder import get_embedder
    from app.retrieval.indexer import index_document
    from app.retrieval.vector_store import VectorStore

    s = settings.model_copy(
        update={
            "chunk_target_tokens": chunk,
            "qdrant_collection": sweep_collection(settings, chunk),
        }
    )
    store = VectorStore(settings=s)
    if s.qdrant_collection == settings.qdrant_collection:
        return store.count()
    if store.client.collection_exists(s.qdrant_collection):
        store.client.delete_collection(s.qdrant_collection)
    store.ensure_collection()
    engine = make_engine(settings)
    try:
        async with make_sessionmaker(engine)() as session:
            docs = (await session.execute(select(Document))).scalars().all()
            for doc in docs:
                if doc.status == DocStatus.DONE and doc.parsed is not None:
                    await index_document(doc, get_embedder(), store, s)
            await session.rollback()  # read only: nothing about the trial index is saved
    finally:
        await engine.dispose()
    return store.count()


async def collect(settings: Settings, chunk: int, items) -> list[dict]:
    """Every question searched once with a wide net; returns per-question ranked passages."""
    from app.core.access import load_scope
    from app.core.db import make_engine, make_sessionmaker
    from app.retrieval.retriever import build_retriever

    wide = settings.model_copy(
        update={
            "qdrant_collection": sweep_collection(settings, chunk),
            "retrieval_candidates": settings.sweep_max_candidates,
            "rerank_top_k": settings.sweep_max_candidates,
            "rerank_min_score": 0.0,
        }
    )
    retriever = build_retriever(wide)
    retriever.cache = None  # every question is really searched
    engine = make_engine(settings)
    try:
        scopes = {
            u: await load_scope(make_sessionmaker(engine), u)
            for u in sorted({i.user for i in items})
        }
    finally:
        await engine.dispose()
    out = []
    for n, item in enumerate(items, 1):
        if n % 25 == 0:
            print(f"  {n}/{len(items)} questions", flush=True)
        r = await retriever.retrieve(item.question, scopes[item.user], item.history or None)
        by_search = sorted(r.passages, key=lambda p: p.search_score, reverse=True)
        search_rank = {p.id: n for n, p in enumerate(by_search)}
        out.append(
            {
                "id": item.id,
                "type": item.type,
                "should_refuse": item.should_refuse,
                "expected_sources": item.expected_sources,
                "passages": [
                    {
                        "source": p.payload.get("source", ""),
                        "rerank": p.rerank_score,
                        "search_rank": search_rank[p.id],
                        "tokens": p.payload.get("token_count") or 0,
                    }
                    for p in r.passages
                ],  # already sorted by re-ranker score
            }
        )
    return out


def replay(rows: list[dict], candidates: int, top_k: int, cutoff: float, k: int) -> dict:
    """The scores one setting combination would give, from the collected wide results."""
    rec, mrr, kept_n, tokens = [], [], [], []
    ans_empty = ref_empty = 0
    for r in rows:
        kept = [
            p for p in r["passages"] if p["search_rank"] < candidates and p["rerank"] >= cutoff
        ][:top_k]
        kept_n.append(len(kept))
        tokens.append(sum(p["tokens"] for p in kept))
        srcs = [p["source"] for p in kept]
        if r["should_refuse"]:
            ref_empty += not kept
        else:
            ans_empty += not kept
            rec.append(recall_at_k(srcs, r["expected_sources"], k))
            mrr.append(reciprocal_rank(srcs, r["expected_sources"], k))
    return {
        "candidates": candidates,
        "top_k": top_k,
        "cutoff": cutoff,
        "recall": round(mean(rec) * 100, 1),
        "mrr": round(mean(mrr) * 100, 1),
        "answerable_empty": ans_empty,
        "refusable_empty": ref_empty,
        "passages": round(mean(kept_n), 2),
        "passage_tokens": round(mean(tokens)),
    }


def grid(settings: Settings) -> list[tuple[int, int, float]]:
    return list(
        itertools.product(settings.sweep_candidates, settings.sweep_top_k, settings.sweep_cutoffs)
    )


def summary_md(
    results: dict[str, list[dict]], current: dict, n_answerable: int, n_refusable: int
) -> str:
    lines = [
        f"# Retrieval sweep\n\n{n_answerable} answerable and {n_refusable} unanswerable/"
        "permission questions. Current setting marked ◀.\n"
    ]
    head = (
        "| Chunk | Candidates | Kept | Cut-off | Recall | MRR | Answerable, none kept | "
        "Refusable, none kept | Passages | Passage tokens |\n|---|---:|---:|---:|---:|---:|"
        "---:|---:|---:|---:|"
    )
    for chunk, rows in results.items():
        lines += [f"\n## Chunk size {chunk} tokens\n", head]
        best = sorted(
            rows,
            key=lambda x: (
                x["answerable_empty"],
                -x["recall"],
                -x["mrr"],
                -x["refusable_empty"],
                x["passages"],
            ),
        )
        for x in best[:15]:
            mark = (
                " ◀"
                if (int(chunk), x["candidates"], x["top_k"], x["cutoff"])
                == (current["chunk"], current["candidates"], current["top_k"], current["cutoff"])
                else ""
            )
            lines.append(
                f"| {chunk} | {x['candidates']} | {x['top_k']} | {x['cutoff']} | "
                f"{x['recall']} | {x['mrr']} | {x['answerable_empty']} | "
                f"{x['refusable_empty']} | {x['passages']} | {x['passage_tokens']}"
                f"{mark} |"
            )
        cur = next(
            (
                x
                for x in rows
                if (x["candidates"], x["top_k"], x["cutoff"])
                == (current["candidates"], current["top_k"], current["cutoff"])
            ),
            None,
        )
        if cur and cur not in best[:15]:
            lines.append(
                f"| {chunk} | {cur['candidates']} | {cur['top_k']} | {cur['cutoff']} | "
                f"{cur['recall']} | {cur['mrr']} | {cur['answerable_empty']} | "
                f"{cur['refusable_empty']} | {cur['passages']} | "
                f"{cur['passage_tokens']} ◀ |"
            )
    return "\n".join(lines) + "\n"


async def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--chunks", help="comma-separated chunk sizes in tokens")
    ap.add_argument(
        "--keep-collections", action="store_true", help="keep the trial collections afterwards"
    )
    a = ap.parse_args()
    configure_logging("WARNING")
    chunks = [int(c) for c in a.chunks.split(",")] if a.chunks else list(s.sweep_chunk_sizes)
    items = load_golden(s.eval_golden_path)
    out_dir = Path(s.eval_reports_dir) / "sweeps" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, list[dict]] = {}
    raw: dict[str, list[dict]] = {}
    for chunk in chunks:
        t = time.perf_counter()
        n = await build_collection(s, chunk)
        print(
            f"chunk {chunk}: {n} passages in '{sweep_collection(s, chunk)}' "
            f"({time.perf_counter() - t:.0f} s); searching {len(items)} questions...",
            flush=True,
        )
        t = time.perf_counter()
        raw[str(chunk)] = await collect(s, chunk, items)
        results[str(chunk)] = [replay(raw[str(chunk)], c, k, x, s.eval_k) for c, k, x in grid(s)]
        print(f"  searched in {time.perf_counter() - t:.0f} s", flush=True)
        (out_dir / "retrieval.json").write_text(
            json.dumps({"raw": raw, "results": results}, indent=1), encoding="utf-8"
        )
    if not a.keep_collections:
        from app.retrieval.vector_store import VectorStore

        store = VectorStore(settings=s)
        for chunk in chunks:
            name = sweep_collection(s, chunk)
            if name != s.qdrant_collection and store.client.collection_exists(name):
                store.client.delete_collection(name)
    current = {
        "chunk": s.chunk_target_tokens,
        "candidates": s.retrieval_candidates,
        "top_k": s.rerank_top_k,
        "cutoff": s.rerank_min_score,
    }
    md = summary_md(
        results,
        current,
        sum(not i.should_refuse for i in items),
        sum(i.should_refuse for i in items),
    )
    (out_dir / "summary.md").write_text(md, encoding="utf-8")
    print(md)
    print(f"Saved in {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
