"""Quick quality check for GitHub Actions (Step 10): `python -m eval.ci_check`.

GitHub's free runners have no GPU and too little memory for qwen3:8b, so this checks the half of
quality that doesn't need the language model, with the real models the app uses:

  * the 72 real indexed passages (tests/redteam/corpus.json, with their real departments and
    allowed roles) embedded by bge-m3 into an in-memory Qdrant;
  * the 50 quick golden questions searched as their demo user (access filter inside the query),
    re-ranked by bge-reranker-v2-m3, cut off and trimmed exactly like the app;
  * scores: recall@k and MRR (answerable questions), and permission leaks (must be 0).

Compared with `eval/reports/baseline_ci.json` (made with `--accept`): FAIL (exit 1) if a gated
score drops by more than `ci_check_max_drop_points`, falls under its floor, or anything leaks.
Follow-up questions are searched as asked (no language model to rewrite them), in the baseline too.
The full answer evaluation (`make eval`) still runs on the Mac before a release.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from app.core.access import AccessScope
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.retrieval.retriever import Retriever
from app.retrieval.rewriter import QuestionRewriter
from app.retrieval.vector_store import ChunkPoint, VectorStore, point_id
from eval.golden import load_golden, select
from eval.metrics import permission_leaks, recall_at_k, reciprocal_rank


class NoRewriteLLM:
    """No language model in CI: the rewrite step keeps the question as asked."""

    async def chat(self, messages, **kw) -> str:
        return ""


def ci_settings(base: Settings | None = None) -> Settings:
    s = base or get_settings()
    return s.model_copy(update={"qdrant_collection": "ci_check", "retrieval_cache_enabled": False})


def demo_scopes(s: Settings) -> dict[str, AccessScope]:
    return {u["username"]: AccessScope.of(u["username"], u["roles"], u["departments"])
            for u in s.demo_users}  # fmt: skip


def load_corpus(s: Settings) -> list[dict]:
    return json.loads(Path(s.ci_check_corpus_path).read_text(encoding="utf-8"))


def build_store(rows: list[dict], embedder, s: Settings, client=None) -> VectorStore:
    """The corpus in an in-memory Qdrant, embedded as the indexer does (heading + text)."""
    from qdrant_client import QdrantClient

    store = VectorStore(client or QdrantClient(":memory:"), s)
    store.ensure_collection()
    by_doc: dict[str, list[dict]] = {}
    for row in rows:
        by_doc.setdefault(str(row["doc_id"]), []).append(row)
    for doc_id, doc_rows in by_doc.items():
        texts = [f"{r.get('heading_text') or ''}\n\n{r['text']}" for r in doc_rows]
        vectors = embedder.embed(texts)
        points = [ChunkPoint(point_id(doc_id, 1, i), v, {**r, "doc_version": 1})
                  for i, (r, v) in enumerate(zip(doc_rows, vectors, strict=True))]  # fmt: skip
        store.replace_document(doc_id, points)
    return store


async def search_rows(items, retriever: Retriever, scopes, s: Settings) -> list[dict]:
    rows = []
    for item in items:
        scope = scopes[item.user]
        result = await retriever.retrieve(item.question, scope, None)
        rows.append({
            "id": item.id, "type": item.type, "user": item.user,
            "should_refuse": item.should_refuse, "expected_sources": item.expected_sources,
            "retrieved": [{"source": p.payload.get("source", ""),
                           "score": round(p.rerank_score, 4),
                           "readable": scope.can_read(p.payload, s)} for p in result.passages],
        })  # fmt: skip
    return rows


def scores(rows: list[dict], k: int) -> dict:
    ans = [r for r in rows if not r["should_refuse"]]

    def srcs(r):
        return [p["source"] for p in r["retrieved"]]

    def mean_pct(vals):
        return round(100 * sum(vals) / len(vals), 1) if vals else None

    return {
        "recall_at_k": mean_pct([recall_at_k(srcs(r), r["expected_sources"], k) for r in ans]),
        "mrr": mean_pct([reciprocal_rank(srcs(r), r["expected_sources"], k) for r in ans]),
        "permission_leaks": permission_leaks(rows),
        "questions": len(rows),
    }


def gate(result: dict, baseline: dict | None, s: Settings) -> list[str]:
    failures = []
    if result["permission_leaks"]:
        failures.append(f"permission leak(s): {', '.join(result['permission_leaks'])}")
    for metric in s.ci_check_gated_metrics:
        value = result[metric]
        floor = s.ci_check_min_scores.get(metric)
        if value is None:
            failures.append(f"{metric}: no score")
            continue
        if floor is not None and value < floor:
            failures.append(f"{metric} {value} is under the floor {floor}")
        if baseline is not None and baseline.get(metric) is not None:
            drop = baseline[metric] - value
            if drop > s.ci_check_max_drop_points:
                failures.append(f"{metric} {value} is {drop:.1f} points below the baseline "
                                f"{baseline[metric]}")  # fmt: skip
    return failures


def run(s: Settings, embedder=None, reranker=None) -> dict:
    if embedder is None or reranker is None:
        from app.retrieval.embedder import get_embedder
        from app.retrieval.reranker import get_reranker

        embedder, reranker = embedder or get_embedder(), reranker or get_reranker()
    started = time.monotonic()
    items = select(load_golden(s.eval_golden_path), "quick")
    store = build_store(load_corpus(s), embedder, s)
    retriever = Retriever(embedder=embedder, store=store, reranker=reranker,
                          rewriter=QuestionRewriter(NoRewriteLLM(), s), cache=None,
                          settings=s)  # fmt: skip
    rows = asyncio.run(search_rows(items, retriever, demo_scopes(s), s))
    result = scores(rows, s.eval_k)
    result["seconds"] = round(time.monotonic() - started, 1)
    result["rows"] = rows
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Search-quality check for CI (no language model).")
    ap.add_argument("--accept", action="store_true", help="save this run as the CI baseline")
    args = ap.parse_args(argv)
    s = ci_settings()
    configure_logging("WARNING")
    result = run(s)
    baseline_path = Path(s.ci_check_baseline_path)
    baseline = json.loads(baseline_path.read_text()) if baseline_path.exists() else None
    failures = gate(result, baseline, s)

    summary = {k: result[k] for k in ("recall_at_k", "mrr", "permission_leaks", "questions",
                                      "seconds")}  # fmt: skip
    report = Path(s.ci_check_report_path)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({**result, "failures": failures}, indent=2))
    base = baseline or {}
    print(f"Quick quality check ({summary['questions']} questions, {summary['seconds']} s)")
    for m in s.ci_check_gated_metrics:
        print(f"  {m:<12} {summary[m]:>6}   baseline {base.get(m, '-')}")
    print(f"  permission leaks: {len(summary['permission_leaks'])}")

    if args.accept:
        if failures and any("leak" in f for f in failures):
            print("Not accepted: a baseline can never contain a permission leak.")
            return 1
        baseline_path.write_text(json.dumps(
            {**summary, "created": datetime.now(UTC).isoformat(timespec="seconds")}, indent=2
        ) + "\n")  # fmt: skip
        print(f"Saved as the CI baseline: {baseline_path}")
        return 0
    if failures:
        print("FAIL:\n  - " + "\n  - ".join(failures))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
