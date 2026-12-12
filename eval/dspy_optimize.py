"""DSPy prompt optimisation (Step 9): few-shot examples chosen on a training split, checked on the
held-out quick set.

    uv run python -m eval.dspy_optimize

Split: training = golden questions NOT marked `quick` (100); held out = the 50 `quick` questions
that `make eval` scores. Nothing from the held-out set is seen while optimising.

  1. Passages for every question are found once with the live retrieval settings (the user's
     access filter included) and cached in <out>/contexts.json.
  2. A DSPy program answers from those passages with the active answer prompt's rules as its
     instructions. BootstrapFewShot runs it on the training questions and keeps the answers that
     pass the metric as worked examples (`dspy_max_demos`).
  3. The plain program and the optimised one are scored on the held-out set with the same metric.

Metric (fast, no judge model): the reply goes through the app's citation checker. A question that
should be refused passes when the checked answer is the refusal. An answerable one scores the
share of numbers and capitalised names from its key points (eval/answer_points.json) that appear
in the checked answer (0 if refused).

Results: eval/reports/dspy/<time>/results.json and demos.yaml (examples to copy into a new prompt
version if the optimised program wins; see docs/experiments.md).
"""

import asyncio
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from eval.golden import GoldenItem, load_golden  # noqa: E402
from eval.points import load_points, points_for  # noqa: E402

KEY_TOKEN = re.compile(r"[£€$]?\d[\d,.]*%?|\b[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)*")


def split(items: list[GoldenItem]) -> tuple[list[GoldenItem], list[GoldenItem]]:
    """(training, held out): held out = the quick set scored by `make eval`."""
    return [i for i in items if not i.quick], [i for i in items if i.quick]


def key_tokens(points: list[str]) -> list[str]:
    """Numbers, amounts and capitalised names in the key points: what an answer must contain."""
    out: list[str] = []
    for p in points:
        for t in KEY_TOKEN.findall(p):
            t = t.rstrip(".,").replace(",", "")
            if t and t.lower() not in {"the", "a", "an", "yes", "no"} and t not in out:
                out.append(t)
    return out


def score_answer(
    reply: str,
    passages: list[str],
    question: str,
    should_refuse: bool,
    points: list[str] | None,
    settings: Settings,
) -> float:
    from app.generation.citations import filter_answer

    f = filter_answer(reply, passages, settings, question)
    if should_refuse:
        return 1.0 if f.refused else 0.0
    if f.refused:
        return 0.0
    tokens = key_tokens(points or [])
    if not tokens:
        return 1.0
    text = f.text().replace(",", "").lower()
    return sum(t.lower() in text for t in tokens) / len(tokens)


async def contexts(items: list[GoldenItem], settings: Settings) -> dict[str, dict]:
    """Passages (as the model and the checker see them) for every question, found once."""
    from app.core.access import load_scope
    from app.core.db import make_engine, make_sessionmaker
    from app.generation.answer import format_passages, passage_label, passage_text
    from app.retrieval.retriever import build_retriever

    retriever = build_retriever(settings)
    retriever.cache = None
    engine = make_engine(settings)
    try:
        scopes = {
            u: await load_scope(make_sessionmaker(engine), u)
            for u in sorted({i.user for i in items})
        }
    finally:
        await engine.dispose()
    out = {}
    for item in items:
        r = await retriever.retrieve(item.question, scopes[item.user], item.history or None)
        out[item.id] = {
            "question": r.standalone_question,
            "formatted": format_passages(r.passages),
            "checked": [f"{passage_label(p)}\n{passage_text(p)}" for p in r.passages],
        }
    return out


def build_program(settings: Settings):
    import dspy

    from app.generation.prompts import load_prompt

    prompt = load_prompt(settings.answer_prompt)
    not_found = prompt.extras["not_found"]
    # The prompt's rules become the instructions; {count} is filled per question by the module.
    rules = prompt.system.split("Examples (")[0].replace("{not_found}", not_found)

    class Answer(dspy.Signature):
        __doc__ = rules.replace("{count}", "n")
        passages: str = dspy.InputField(desc="numbered source passages [S1]..[Sn]")
        question: str = dspy.InputField()
        answer: str = dspy.OutputField(desc="every sentence ends with its [S#] marker")

    return dspy.Predict(Answer)


async def main() -> int:
    import dspy

    s = get_settings()
    configure_logging("WARNING")
    out_dir = Path(s.eval_reports_dir) / "dspy" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    items = load_golden(s.eval_golden_path)
    train_items, held_items = split(items)
    points = load_points(s)

    t = time.perf_counter()
    ctx = await contexts(items, s)
    (out_dir / "contexts.json").write_text(json.dumps(ctx, indent=1), encoding="utf-8")
    print(f"Passages found for {len(ctx)} questions ({time.perf_counter() - t:.0f} s)", flush=True)

    def example(i: GoldenItem):
        c = ctx[i.id]
        return dspy.Example(
            passages=c["formatted"], question=c["question"], qid=i.id, answer=i.expected_answer
        ).with_inputs("passages", "question")

    by_id = {i.id: i for i in items}

    def metric(ex, pred, trace=None) -> float | bool:
        item = by_id[ex.qid]
        value = score_answer(
            pred.answer or "",
            ctx[ex.qid]["checked"],
            ex.question,
            item.should_refuse,
            points_for(points, item.id, item.expected_answer),
            s,
        )
        return value >= 1.0 if trace is not None else value  # bootstrapping keeps perfect ones

    # DSPy's built-in OpenAI-style engine ("lm15") against Ollama's /v1 endpoint, thinking off:
    # no LiteLLM needed (its install would downgrade the openai package Ragas uses).
    lm = dspy.LM(
        f"ollama/{s.llm_model}",  # the "ollama" profile sends max_tokens (the "openai" one
        # sends max_completion_tokens, which Ollama ignores: one reply ran past 1,500 tokens)
        api_base=s.ollama_base_url.rstrip("/") + "/v1",
        api_key="ollama",
        engine="lm15",
        model_type="chat",
        temperature=s.llm_temperature,
        max_tokens=s.llm_max_tokens,
        reasoning_effort="none",
        cache=False,
    )
    dspy.configure(lm=lm)
    train = [example(i) for i in train_items][: s.dspy_train_size]
    held = [example(i) for i in held_items]

    evaluate = dspy.Evaluate(devset=held, metric=metric, num_threads=1, display_progress=True)
    plain = build_program(s)
    t = time.perf_counter()
    plain_score = float(evaluate(plain).score)
    plain_secs = time.perf_counter() - t
    print(f"Plain program on the held-out set: {plain_score:.1f}", flush=True)

    optimizer = dspy.BootstrapFewShot(
        metric=metric, max_bootstrapped_demos=s.dspy_max_demos, max_labeled_demos=0, max_rounds=1
    )
    t = time.perf_counter()
    compiled = optimizer.compile(build_program(s), trainset=train)
    compile_secs = time.perf_counter() - t
    t = time.perf_counter()
    compiled_score = float(evaluate(compiled).score)
    compiled_secs = time.perf_counter() - t
    print(f"Optimised program on the held-out set: {compiled_score:.1f}", flush=True)

    demos = [{"question": d.question, "answer": d.answer} for d in compiled.demos]
    results = {
        "answer_prompt": s.answer_prompt,
        "train_questions": len(train),
        "held_out_questions": len(held),
        "max_demos": s.dspy_max_demos,
        "plain_score": round(plain_score, 1),
        "optimised_score": round(compiled_score, 1),
        "plain_seconds": round(plain_secs),
        "optimised_seconds": round(compiled_secs),
        "compile_seconds": round(compile_secs),
        "demos": demos,
    }
    (out_dir / "results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    import yaml

    (out_dir / "demos.yaml").write_text(
        yaml.safe_dump(demos, allow_unicode=True, width=100), encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in results.items() if k != "demos"}, indent=2))
    print(f"Saved in {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
