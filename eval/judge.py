"""Ragas scores with the local Ollama model as the judge.

Ragas 0.4 talks to models through an OpenAI-style client; Ollama offers one at `/v1`. qwen3's
thinking is switched off (`think: false`), and the context is widened (`eval_judge_num_ctx`)
so five passages plus Ragas' own instructions fit without being cut.

    faithfulness        claims in the answer that the given passages support (0-1)
    answer_correctness  factual overlap between the answer and the expected answer (0-1)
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

    async def faithfulness(self, question: str, answer: str, contexts: list[str]) -> float:
        r = await self.faithfulness_metric.ascore(user_input=question, response=plain(answer),
                                                  retrieved_contexts=contexts)  # fmt: skip
        return float(r.value)

    async def correctness(self, question: str, answer: str, reference: str) -> float:
        r = await self.correctness_metric.ascore(user_input=question, response=plain(answer),
                                                 reference=reference)  # fmt: skip
        return float(r.value)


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


async def score_row(judge, row: dict, settings: Settings) -> dict:
    """Scores for one answer row: faithfulness for every given answer (that had passages),
    correctness for answers to answerable questions. Refusals are not judged."""
    errors: list[str] = []
    out: dict = {"faithfulness": None, "answer_correctness": None, "judge_errors": errors}
    if row["refused"] or row.get("error"):
        return out
    question = row.get("standalone_question") or row["question"]
    if row.get("contexts"):
        out["faithfulness"] = await _try(
            "faithfulness", lambda: judge.faithfulness(question, row["answer"], row["contexts"]),
            settings.eval_judge_retries, errors,
        )  # fmt: skip
    if not row["should_refuse"]:
        out["answer_correctness"] = await _try(
            "answer_correctness",
            lambda: judge.correctness(question, row["answer"], row["expected_answer"]),
            settings.eval_judge_retries, errors,
        )  # fmt: skip
    return out
