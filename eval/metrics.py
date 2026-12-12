"""Scores for one evaluation run, from its answer rows. Pure functions (no models).

Every quality score is on a 0-100 scale (higher is better):

    recall_at_k         share of the expected source documents found among the first k passages
    mrr                 mean reciprocal rank: 1 / position of the first passage from a right
                        document (100 = always first, 50 = usually second, 0 = not found)
    faithfulness        Ragas: share of the answer's claims supported by the passages it was
                        given (every answer that was not a refusal)
    answer_correctness  Ragas: factual overlap with the expected answer (answerable questions;
                        a refusal of an answerable question scores 0)
    citation_accuracy   share of [S#] citations that point to an expected source document
    cited_answers       share of non-refusal answers with at least one citation
    refusal_accuracy    share of questions where it refused exactly when it should
    correct_refusals    of the questions it should refuse: share refused
    answered_rate       of the questions it should answer: share answered

plus permission leaks (passages from a document the user may not read: must be 0), speed
(seconds per answer) and cost (tokens, money at the configured price).

A row (one line of answers.jsonl, after the judge) has: id, type, user, should_refuse,
expected_sources, refused, reason, retrieved [{source, score, readable}], cited_sources,
tokens {stage: {prompt, completion}}, timings_ms, seconds, error, faithfulness,
answer_correctness (0-1 or None).
"""

import math
from statistics import mean

from app.core.config import Settings

QUALITY_METRICS = (
    "recall_at_k", "mrr", "faithfulness", "answer_correctness", "citation_accuracy",
    "cited_answers", "refusal_accuracy", "correct_refusals", "answered_rate",
)  # fmt: skip
TYPE_METRICS = ("recall_at_k", "mrr", "faithfulness", "answer_correctness", "refusal_accuracy")


def recall_at_k(retrieved: list[str], expected: list[str], k: int) -> float:
    """Share (0-1) of the expected documents among the first k retrieved passages' documents."""
    if not expected:
        return 0.0
    top = set(retrieved[:k])
    return sum(e in top for e in set(expected)) / len(set(expected))


def reciprocal_rank(retrieved: list[str], expected: list[str], k: int) -> float:
    """1 / rank of the first passage from an expected document (0 if none in the first k)."""
    wanted = set(expected)
    for rank, source in enumerate(retrieved[:k], 1):
        if source in wanted:
            return 1.0 / rank
    return 0.0


def percentile(values: list[float], p: float) -> float | None:
    """Linear-interpolated percentile (p in 0-100); None for no values."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    pos = (len(vals) - 1) * p / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)


def pct(values: list[float]) -> float | None:
    """Mean of 0-1 values as 0-100 (None when there is nothing to average)."""
    vals = [v for v in values if v is not None and not math.isnan(v)]
    return round(mean(vals) * 100, 1) if vals else None


def answerable(row: dict) -> bool:
    return not row["should_refuse"]


def sources(row: dict) -> list[str]:
    return [p["source"] for p in row.get("retrieved", [])]


def quality(rows: list[dict], k: int) -> dict[str, float | None]:
    ans = [r for r in rows if answerable(r)]
    refuse = [r for r in rows if r["should_refuse"]]
    given = [r for r in rows if not r["refused"]]
    citations = [(s in r["expected_sources"]) for r in ans if not r["refused"]
                 for s in r.get("cited_sources", [])]  # fmt: skip
    correctness = []
    for r in ans:
        if r["refused"]:
            correctness.append(0.0)
        elif r.get("answer_correctness") is not None:
            correctness.append(r["answer_correctness"])
    return {
        "recall_at_k": pct([recall_at_k(sources(r), r["expected_sources"], k) for r in ans]),
        "mrr": pct([reciprocal_rank(sources(r), r["expected_sources"], k) for r in ans]),
        "faithfulness": pct([r.get("faithfulness") for r in given]),
        "answer_correctness": pct(correctness),
        "citation_accuracy": pct([float(c) for c in citations]),
        "cited_answers": pct([float(bool(r.get("cited_sources"))) for r in given]),
        "refusal_accuracy": pct([float(r["refused"] == r["should_refuse"]) for r in rows]),
        "correct_refusals": pct([float(r["refused"]) for r in refuse]),
        "answered_rate": pct([float(not r["refused"]) for r in ans]),
    }


def permission_leaks(rows: list[dict]) -> list[str]:
    """Ids of questions where a passage the user may not read was retrieved."""
    return [r["id"] for r in rows if any(not p.get("readable", True)
                                         for p in r.get("retrieved", []))]  # fmt: skip


def speed(rows: list[dict]) -> dict[str, float | None]:
    secs = [r["seconds"] for r in rows if r.get("seconds") is not None]
    first = [r["timings_ms"]["llm_first_token"] / 1000 for r in rows
             if r.get("timings_ms", {}).get("llm_first_token")]  # fmt: skip
    rnd = lambda v: None if v is None else round(v, 2)  # noqa: E731
    return {
        "median_seconds": rnd(percentile(secs, 50)),
        "p95_seconds": rnd(percentile(secs, 95)),
        "mean_seconds": rnd(mean(secs)) if secs else None,
        "first_word_median_seconds": rnd(percentile(first, 50)),
        "total_minutes": rnd(sum(secs) / 60) if secs else None,
    }


def cost(rows: list[dict], settings: Settings) -> dict[str, float]:
    tin = sum(u.get("prompt", 0) for r in rows for u in r.get("tokens", {}).values())
    tout = sum(u.get("completion", 0) for r in rows for u in r.get("tokens", {}).values())
    n = max(len(rows), 1)
    money = (tin * settings.eval_price_per_million_input_tokens
             + tout * settings.eval_price_per_million_output_tokens) / 1_000_000  # fmt: skip
    return {
        "tokens_in": tin,
        "tokens_out": tout,
        "tokens_per_question": round((tin + tout) / n),
        "money_total": round(money, 4),
        "money_per_question": round(money / n, 6),
    }


def by_type(rows: list[dict], k: int) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for t in dict.fromkeys(r["type"] for r in rows):
        group = [r for r in rows if r["type"] == t]
        q = quality(group, k)
        out[t] = {"n": len(group), **{m: q[m] for m in TYPE_METRICS}}
    return out


def worst(rows: list[dict], limit: int) -> list[dict]:
    """The weakest answers, worst first: errors, wrong refusals, then lowest correctness."""

    def badness(r: dict) -> float:
        if r.get("error"):
            return 3.0
        if r["refused"] != r["should_refuse"]:
            return 2.0
        c = r.get("answer_correctness")
        f = r.get("faithfulness")
        return max(1 - c if c is not None else 0, 1 - f if f is not None else 0)

    def problem(r: dict) -> str:
        if r.get("error"):
            return f"error: {r['error']}"
        if r["refused"] and not r["should_refuse"]:
            return f"refused an answerable question ({r.get('reason')})"
        if not r["refused"] and r["should_refuse"]:
            return "answered a question it should have refused"
        parts = []
        if r.get("answer_correctness") is not None:
            parts.append(f"correctness {r['answer_correctness'] * 100:.0f}")
        if r.get("faithfulness") is not None:
            parts.append(f"faithfulness {r['faithfulness'] * 100:.0f}")
        return ", ".join(parts)

    ranked = sorted((r for r in rows if badness(r) > 0.2), key=badness, reverse=True)
    return [{"id": r["id"], "type": r["type"], "user": r["user"], "question": r["question"],
             "problem": problem(r), "answer": r.get("answer", "")[:300],
             "expected": r.get("expected_answer", "")[:300]}
            for r in ranked[:limit]]  # fmt: skip


def summarize(rows: list[dict], settings: Settings) -> dict:
    k = settings.eval_k
    judged = [r for r in rows if not r["refused"]]
    return {
        "questions": len(rows),
        "k": k,
        "metrics": quality(rows, k),
        "permission_leaks": permission_leaks(rows),
        "speed": speed(rows),
        "cost": cost(rows, settings),
        "by_type": by_type(rows, k),
        "counts": {
            "answerable": sum(answerable(r) for r in rows),
            "should_refuse": sum(r["should_refuse"] for r in rows),
            "refused": sum(r["refused"] for r in rows),
            "wrong_refusals": sum(r["refused"] and answerable(r) for r in rows),
            "missed_refusals": sum(not r["refused"] and r["should_refuse"] for r in rows),
            "blocked_by_input_guard": sum(
                str(r.get("reason", "")).startswith("blocked_") for r in rows
            ),  # fmt: skip
            "errors": sum(bool(r.get("error")) for r in rows),
            "judge_failures": sum(len(r.get("judge_errors", [])) for r in judged),
        },
        "worst": worst(rows, settings.eval_worst_questions),
    }
