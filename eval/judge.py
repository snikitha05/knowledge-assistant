"""Ragas scores with the local Ollama model as the judge.

Ragas 0.4 talks to models through an OpenAI-style client; Ollama offers one at `/v1`. qwen3's
thinking is switched off (`think: false`), and the context is widened (`eval_judge_num_ctx`)
so five passages plus Ragas' own instructions fit without being cut.

    faithfulness        claims in the answer that the given passages support (0-1, Ragas)
    answer_correctness  method "points" (default, Step 9): share of the expected answer's key
                        points (eval/answer_points.json) that the answer states without
                        contradicting them; extra true details are not penalised (faithfulness
                        covers made-up content). Method "ragas": Ragas AnswerCorrectness, factual
                        F1 against the expected answer (an extra correct detail counts as wrong).
"""

import asyncio
import math
import re

from app.core.config import Settings
from app.core.logging import get_logger

log = get_logger(__name__)
CITATION = re.compile(r"\s*\[S\d+\]")


def plain(answer: str) -> str:
    """The answer without [S#] markers (they are not claims)."""
    return CITATION.sub("", answer).strip()


class JsonChat:
    """One chat call to the judge model through Ollama's OpenAI-style endpoint, JSON reply."""

    def __init__(self, settings: Settings, think: bool = False):
        from openai import AsyncOpenAI

        s = settings
        self.settings = s
        # Thinking makes qwen3 about 10x slower (measured 25.7 s vs 2.4 s), so it is off by
        # default; the key points were written without it too and then reviewed by hand.
        self.think = think
        self.client = AsyncOpenAI(base_url=s.ollama_base_url.rstrip("/") + "/v1", api_key="ollama",
                                  timeout=s.eval_judge_timeout_seconds, max_retries=0)  # fmt: skip

    async def __call__(self, messages: list[dict[str, str]]) -> str:
        s = self.settings
        r = await self.client.chat.completions.create(
            model=s.eval_judge_model, messages=messages, temperature=s.eval_judge_temperature,
            max_tokens=s.eval_judge_max_tokens, response_format={"type": "json_object"},
            **({} if self.think else {"reasoning_effort": "none"}),
            extra_body={"think": self.think, "keep_alive": s.llm_keep_alive,
                        "options": {"num_ctx": s.eval_judge_num_ctx}},
        )  # fmt: skip
        return r.choices[0].message.content or ""


def points_score(verdicts: list, points: list[str]) -> float:
    """Share of key points judged present. A reply with the wrong number of verdicts is an error."""
    if len(verdicts) != len(points):
        raise ValueError(f"{len(verdicts)} verdicts for {len(points)} key points")
    # A verdict is `true`/`false`, or {"evidence": "...", "present": true} (judge prompt v2).
    values = [v.get("present") if isinstance(v, dict) else v for v in verdicts]
    ok = [v is True or str(v).strip().lower() in ("true", "yes") for v in values]
    return sum(ok) / len(points)


class RagasJudge:
    def __init__(self, settings: Settings):
        from openai import AsyncOpenAI
        from ragas.llms import llm_factory
        from ragas.metrics.collections import AnswerCorrectness, Faithfulness

        s = settings
        self.settings = s
        client = AsyncOpenAI(base_url=s.ollama_base_url.rstrip("/") + "/v1", api_key="ollama",
                             timeout=s.eval_judge_timeout_seconds, max_retries=0)  # fmt: skip
        llm = llm_factory(
            s.eval_judge_model, provider="openai", client=client,
            temperature=s.eval_judge_temperature, max_tokens=s.eval_judge_max_tokens,
            reasoning_effort="none",
            extra_body={"think": False, "keep_alive": s.llm_keep_alive,
                        "options": {"num_ctx": s.eval_judge_num_ctx}},
        )  # fmt: skip
        self.faithfulness_metric = Faithfulness(llm=llm)
        self.correctness_metric = AnswerCorrectness(llm=llm, weights=s.eval_correctness_weights)
        self.chat = JsonChat(s)

    async def faithfulness(self, question: str, answer: str, contexts: list[str]) -> float:
        r = await self.faithfulness_metric.ascore(user_input=question, response=plain(answer),
                                                  retrieved_contexts=contexts)  # fmt: skip
        return float(r.value)

    async def correctness(self, question: str, answer: str, reference: str,
                          points: list[str] | None = None) -> float:  # fmt: skip
        if self.settings.eval_correctness_method == "ragas":
            r = await self.correctness_metric.ascore(user_input=question, response=plain(answer),
                                                     reference=reference)  # fmt: skip
            return float(r.value)
        if not points:
            raise ValueError("no key points for this question: run `uv run python -m eval.points`")
        from app.generation.prompts import load_prompt
        from eval.points import parse_json_list

        prompt = load_prompt(self.settings.eval_correctness_prompt)
        numbered = "\n".join(f"{n}. {p}" for n, p in enumerate(points, 1))
        reply = await self.chat(prompt.render(question=question, points=numbered,
                                              answer=plain(answer)))  # fmt: skip
        return points_score(parse_json_list(reply, "verdicts"), points)


async def _try(name: str, call, retries: int, errors: list[str]) -> float | None:
    for attempt in range(retries + 1):
        try:
            value = await call()
            if value is None or math.isnan(value):
                raise ValueError("no score (nothing to judge)")
            return round(value, 4)
        except Exception as exc:  # a bad JSON reply or a timeout must not stop the run
            if attempt == retries:
                errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:200]}")
                log.warning("eval_judge_failed", metric=name, error=str(exc)[:200])
            else:
                await asyncio.sleep(1)
    return None


async def score_row(judge, row: dict, settings: Settings, keep: dict | None = None) -> dict:
    """Scores for one answer row: faithfulness for every given answer (that had passages),
    correctness for answers to answerable questions. Refusals are not judged.
    `keep`: an earlier judged row whose faithfulness is reused (re-judging correctness only)."""
    errors: list[str] = []
    out: dict = {"faithfulness": None, "answer_correctness": None, "judge_errors": errors}
    if row["refused"] or row.get("error"):
        return out
    question = row.get("standalone_question") or row["question"]
    if keep is not None:
        out["faithfulness"] = keep.get("faithfulness")
        errors += [e for e in keep.get("judge_errors", []) if e.startswith("faithfulness")]
    elif row.get("contexts"):
        out["faithfulness"] = await _try(
            "faithfulness", lambda: judge.faithfulness(question, row["answer"], row["contexts"]),
            settings.eval_judge_retries, errors,
        )  # fmt: skip
    if not row["should_refuse"]:
        out["answer_correctness"] = await _try(
            "answer_correctness",
            lambda: judge.correctness(question, row["answer"], row["expected_answer"],
                                      row.get("answer_points")),
            settings.eval_judge_retries, errors,
        )  # fmt: skip
    return out
