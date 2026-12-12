"""Run the evaluation: answer the golden questions, judge them, print the scorecard, apply the gate.

    uv run python -m eval.run                     the 50 quick questions        (make eval)
    uv run python -m eval.run --subset all        all ~150 questions            (make eval-full)
    uv run python -m eval.run --limit 5           a short trial (no baseline, no gate history)
    uv run python -m eval.run --resume <run>      continue a run that stopped (answers, judge)
    uv run python -m eval.run --ids multi-05,comp-03   only these questions (a trial run)
    uv run python -m eval.run --failed-from <run> only the questions that were weak in that run
                                                  (wrong refusal or a score below 0.8; a trial)
    uv run python -m eval.run --rejudge <run>     score a finished run's answers again (e.g.
                                                  after the scoring changed); answers are kept
        add --correctness-only to keep its faithfulness scores and re-score correctness only
    uv run python -m eval.run --accept quick      make the latest quick run the new baseline
                                                                                (make eval-accept)

Two phases, so the models don't compete for memory:
  1. answers: each question goes through the same steps as the chat (input checks → retrieval
     with the user's permissions → answer with citation checks). Rows are written to
     <run>/answers.jsonl as they finish.
  2. judge: Ragas faithfulness and answer correctness with the local Ollama model
     (<run>/judged.jsonl).
Then <run>/results.json, scorecard.md and scorecard.html are written, the scorecard is printed,
and the quality gate (eval/gate.py) decides PASS or FAIL (exit code 1 on FAIL).
Needs `make up`, an index, `make seed-users` and Ollama running.
"""

import os

# Evaluation questions are not real traffic: no Langfuse traces, no metric polling.
os.environ.setdefault("LANGFUSE_ENABLED", "false")
os.environ.setdefault("METRICS_POLL_ENABLED", "false")

import argparse  # noqa: E402
import asyncio  # noqa: E402
import json  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from datetime import datetime  # noqa: E402
from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from eval import gate, report  # noqa: E402
from eval.golden import SUBSETS, GoldenItem, load_golden, select  # noqa: E402
from eval.judge import score_row  # noqa: E402
from eval.metrics import summarize  # noqa: E402


class RecordingRetriever:
    """Wraps the real retriever and keeps the last result (ranked passages) for scoring."""

    def __init__(self, inner):
        self.inner = inner
        self.last = None

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def retrieve(self, *args, **kwargs):
        self.last = await self.inner.retrieve(*args, **kwargs)
        return self.last


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def weak_ids(run_dir: Path, threshold: float) -> list[str]:
    """Questions that went wrong in a run: wrong refuse/answer call, or a score < `threshold`."""
    out = []
    for r in merged_rows(run_dir):
        scores = [r.get("faithfulness"), r.get("answer_correctness")]
        if (
            r["refused"] != r["should_refuse"]
            or r.get("error")
            or any(v is not None and v < threshold for v in scores)
        ):
            out.append(r["id"])
    return out


def base_row(item: GoldenItem) -> dict:
    return {
        "id": item.id,
        "type": item.type,
        "user": item.user,
        "question": item.question,
        "history": item.history,
        "should_refuse": item.should_refuse,
        "expected_sources": item.expected_sources,
        "expected_answer": item.expected_answer,
        "refused": True,
        "reason": "",
        "answer": "",
        "standalone_question": "",
        "retrieved": [],
        "contexts": [],
        "cited_sources": [],
        "tokens": {},
        "timings_ms": {},
        "seconds": None,
        "error": None,
    }


async def answer_one(
    item: GoldenItem, scope, answerer, guard, recorder: RecordingRetriever, settings: Settings
) -> dict:
    """One question through input checks, retrieval and answering, as the chat route does."""
    from app.generation.answer import passage_text

    row = base_row(item)
    started = time.perf_counter()
    try:
        decision = await guard.check(item.question, scope.roles)
        guard_ms = decision.timings_ms.get("total", 0.0)
        if not decision.allowed:
            row.update(
                refused=True,
                reason=f"blocked_{decision.reason}",
                answer=decision.message,
                timings_ms={"guard": guard_ms},
            )
        else:
            recorder.last = None
            asked = decision.search_question or decision.masked_question
            ans = await answerer.answer(asked, scope, item.history or None)
            passages = recorder.last.passages if recorder.last is not None else []
            row.update(
                refused=ans.refused,
                reason=ans.reason,
                answer=ans.answer,
                standalone_question=ans.standalone_question,
                retrieved=[
                    {
                        "source": p.payload.get("source", ""),
                        "score": round(p.rerank_score, 4),
                        "readable": scope.can_read(p.payload, settings),
                    }
                    for p in passages
                ],
                contexts=[passage_text(p) for p in passages],
                cited_sources=[s.source for s in ans.sources],
                tokens=ans.tokens,
                timings_ms={**ans.timings_ms, "guard": guard_ms},
                removed=len(ans.removed),
                removed_reasons=[f"{r['reason']}: {r['text']}"[:200] for r in ans.removed],
                raw=(ans.raw_answer or "")[:3000],
            )
    except Exception as exc:  # one broken question must not stop the run
        row.update(refused=True, reason="error", error=f"{type(exc).__name__}: {exc}"[:300])
    row["seconds"] = round(time.perf_counter() - started, 2)
    return row


async def answer_phase(items: list[GoldenItem], run_dir: Path, settings: Settings) -> None:
    from app.core.access import AccessDenied, load_scope
    from app.core.db import make_engine, make_sessionmaker
    from app.generation.answer import get_answerer
    from app.guardrails.input_guard import get_input_guard

    path = run_dir / "answers.jsonl"
    done = {r["id"] for r in read_jsonl(path)}
    todo = [i for i in items if i.id not in done]
    if not todo:
        return
    engine = make_engine(settings)
    try:
        scopes = {
            u: await load_scope(make_sessionmaker(engine), u)
            for u in sorted({i.user for i in items})
        }
    except AccessDenied as exc:
        raise SystemExit(f"{exc}. Run `make seed-users` first.") from exc
    finally:
        await engine.dispose()

    print("Loading models (search, re-ranker, guardrails, answer model)...", flush=True)
    answerer = get_answerer()
    guard = get_input_guard()
    recorder = RecordingRetriever(answerer.retriever)
    answerer.retriever = recorder
    warm = next(iter(scopes.values()))
    await guard.check("How many days of annual leave do I get?", warm.roles)
    await recorder.inner.retrieve("warm up", warm)
    await answerer.llm.chat([{"role": "user", "content": "Reply with OK."}])
    if recorder.cache is not None:  # every question is really searched (no cached results)
        await recorder.cache.invalidate()

    print(f"Answering {len(todo)} questions...", flush=True)
    with path.open("a", encoding="utf-8") as f:
        for n, item in enumerate(todo, 1):
            row = await answer_one(item, scopes[item.user], answerer, guard, recorder, settings)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            state = "error" if row["error"] else ("refused" if row["refused"] else "answered")
            print(f"  [{n}/{len(todo)}] {item.id:<8} {row['seconds']:>6.1f} s  {state}", flush=True)
    if recorder.cache is not None:
        await recorder.cache.redis.aclose()


async def judge_phase(
    run_dir: Path, settings: Settings, keep: dict[str, dict] | None = None
) -> None:
    """`keep`: earlier judged rows by id; their faithfulness is reused (--correctness-only)."""
    from eval.judge import RagasJudge

    path = run_dir / "judged.jsonl"
    done = {r["id"] for r in read_jsonl(path)}
    todo = [r for r in read_jsonl(run_dir / "answers.jsonl") if r["id"] not in done]
    if not todo:
        return
    from eval.points import load_points, points_for

    table = load_points(settings)
    for row in todo:
        row["answer_points"] = points_for(table, row["id"], row["expected_answer"])
    judge = RagasJudge(settings)
    print(f"Judging {len(todo)} answers with Ragas ({settings.eval_judge_model})...", flush=True)
    with path.open("a", encoding="utf-8") as f:
        for n, row in enumerate(todo, 1):
            t = time.perf_counter()
            scores = await score_row(
                judge, row, settings, None if keep is None else keep.get(row["id"], {})
            )
            f.write(json.dumps({"id": row["id"], **scores}, ensure_ascii=False) + "\n")
            f.flush()
            shown = " ".join(f"{k}={v:.2f}" for k, v in scores.items() if isinstance(v, float))
            print(
                f"  [{n}/{len(todo)}] {row['id']:<8} {time.perf_counter() - t:>6.1f} s  "
                f"{shown or '-'}{'  (judge failed)' if scores['judge_errors'] else ''}",
                flush=True,
            )


def merged_rows(run_dir: Path) -> list[dict]:
    judged = {r["id"]: r for r in read_jsonl(run_dir / "judged.jsonl")}
    rows = []
    for r in read_jsonl(run_dir / "answers.jsonl"):
        j = judged.get(r["id"], {})
        rows.append(
            {
                **r,
                "faithfulness": j.get("faithfulness"),
                "answer_correctness": j.get("answer_correctness"),
                "judge_errors": j.get("judge_errors", []),
            }
        )
    return rows


def setup_info(settings: Settings) -> dict:
    from app.generation.prompts import load_prompt

    return {
        "llm_model": settings.llm_model,
        "answer_prompt": load_prompt(settings.answer_prompt, settings.prompts_dir).tag,
        "rewrite_prompt": load_prompt(settings.rewrite_prompt, settings.prompts_dir).tag,
        "chunk_target_tokens": settings.chunk_target_tokens,
        "judge_model": settings.eval_judge_model,
        "embedding_model": settings.embedding_model,
        "reranker_model": settings.reranker_model,
        "retrieval_candidates": settings.retrieval_candidates,
        "rerank_top_k": settings.rerank_top_k,
        "rerank_min_score": settings.rerank_min_score,
        "correctness_method": settings.eval_correctness_method,
        "correctness_weights": settings.eval_correctness_weights,
        "currency": settings.eval_currency,
        "golden": str(settings.eval_golden_path),
    }


def build_results(run_dir: Path, meta: dict, settings: Settings) -> dict:
    rows = merged_rows(run_dir)
    results = {
        "subset": meta["subset"],
        "run": run_dir.name,
        "trial": meta.get("trial", False),
        "created": meta["created"],
        "question_ids": [r["id"] for r in rows],
        "setup": setup_info(settings),
        "summary": summarize(rows, settings),
    }
    if results["trial"]:
        g = gate.check(results, None, settings)
        g.notes = ["Trial run (--limit): not compared with the baseline and not saved as one."]
    else:
        baseline = gate.load_baseline(settings, meta["subset"])
        g = gate.check(results, baseline, settings)
        if baseline is None:
            gate.save_baseline(results, settings)
    results["gate"] = g.to_dict()
    return results


def write_reports(run_dir: Path, results: dict, settings: Settings) -> Path:
    (run_dir / "results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    md = report.markdown(results)
    (run_dir / "scorecard.md").write_text(md, encoding="utf-8")
    page = run_dir / "scorecard.html"
    page.write_text(report.page(results), encoding="utf-8")
    if not results["trial"]:  # the latest scorecard of each subset is kept in git
        (Path(settings.eval_reports_dir) / f"latest_{results['subset']}.md").write_text(
            md, encoding="utf-8"
        )
    return page


def latest_run(settings: Settings, subset: str) -> Path | None:
    runs = sorted(
        p
        for p in Path(settings.eval_reports_dir).glob(f"*_{subset}")
        if (p / "results.json").exists() and "_trial" not in p.name
    )
    return runs[-1] if runs else None


def accept(settings: Settings, target: str) -> int:
    run_dir = Path(target) if Path(target).is_dir() else latest_run(settings, target)
    if run_dir is None:
        print(f"No finished '{target}' run in {settings.eval_reports_dir}.")
        return 1
    results = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    if results.get("trial"):
        print("A trial run (--limit) can't become the baseline.")
        return 1
    path = gate.save_baseline(results, settings)
    print(f"Baseline for '{results['subset']}' is now {run_dir.name} ({path}).")
    return 0


async def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--subset", choices=SUBSETS, default=s.eval_default_subset)
    ap.add_argument("--limit", type=int, help="only the first N questions (a trial run)")
    ap.add_argument("--resume", help="folder of a run to continue")
    ap.add_argument(
        "--accept",
        metavar="SUBSET_OR_RUN",
        help="make the latest run of this subset (or this run folder) the baseline",
    )
    ap.add_argument("--ids", help="comma-separated question ids (a trial run)")
    ap.add_argument(
        "--failed-from",
        metavar="RUN",
        help="only the questions that were weak in this run (a trial run)",
    )
    ap.add_argument(
        "--rejudge", metavar="RUN", help="score this run's answers again (keeps the answers)"
    )
    ap.add_argument(
        "--correctness-only",
        action="store_true",
        help="with --rejudge: keep the faithfulness scores, re-score correctness",
    )
    ap.add_argument("--no-judge", action="store_true", help="skip the judge scores")
    ap.add_argument("--no-open", action="store_true", help="don't open the scorecard page")
    a = ap.parse_args()
    configure_logging("WARNING")
    if a.accept:
        return accept(s, a.accept)

    reports = Path(s.eval_reports_dir)
    ids: list[str] | None = None
    if a.ids:
        ids = [i.strip() for i in a.ids.split(",") if i.strip()]
    elif a.failed_from:
        src = Path(a.failed_from) if Path(a.failed_from).is_dir() else reports / a.failed_from
        ids = weak_ids(src, s.eval_weak_threshold)
    keep = None
    if a.rejudge:
        a.resume = a.rejudge
        run_dir = Path(a.rejudge) if Path(a.rejudge).is_dir() else reports / a.rejudge
        judged = run_dir / "judged.jsonl"
        if a.correctness_only:
            keep = {r["id"]: r for r in read_jsonl(judged)}
        if judged.exists():  # the old scores are kept next to the new ones
            judged.replace(run_dir / f"judged_before_{datetime.now():%Y%m%d_%H%M%S}.jsonl")
    if a.resume:
        run_dir = Path(a.resume) if Path(a.resume).is_dir() else reports / a.resume
        meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        suffix = f"_trial{a.limit}" if a.limit else ("_trial-focus" if ids is not None else "")
        run_dir = reports / f"{stamp}{suffix}_{a.subset}"
        run_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            "subset": a.subset,
            "limit": a.limit,
            "ids": ids,
            "trial": bool(a.limit) or ids is not None,
            "created": datetime.now().isoformat(timespec="seconds"),
        }
        (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    items = select(load_golden(s.eval_golden_path), meta["subset"])
    if meta.get("ids") is not None:
        wanted = set(meta["ids"])
        items = [i for i in load_golden(s.eval_golden_path) if i.id in wanted]
    if meta.get("limit"):
        items = items[: meta["limit"]]
    print(f"Run {run_dir.name}: {len(items)} questions (subset '{meta['subset']}')", flush=True)
    await answer_phase(items, run_dir, s)
    if not a.no_judge:
        await judge_phase(run_dir, s, keep)

    results = build_results(run_dir, meta, s)
    page = write_reports(run_dir, results, s)
    print(report.terminal(results))
    print(f"Scorecard page: {page}")
    if not a.no_open and sys.platform == "darwin":
        subprocess.run(["open", str(page)], check=False)
    return 0 if results["gate"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
