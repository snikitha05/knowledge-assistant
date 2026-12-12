"""promptfoo provider: one answer from the local model, made exactly as the app makes it.

The promptfoo "prompt" is the name of a prompt file (`answer_v1`, `answer_v2`, `rewrite_v2`…).
Answer prompts get the test's `passages` (numbered [S1]..[Sn] with the app's own formatting) and
`question`; rewrite prompts get `history` and `question`. The model is called through the app's
Ollama client (same model, temperature, thinking off). The raw reply is returned, so the
assertions in asserts.py see what the citation checker would see.
"""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def passages_from(vars_: dict):
    from app.retrieval.retriever import Passage

    return [
        Passage(
            id=str(n),
            rerank_score=1.0,
            search_score=1.0,
            payload={
                "source": p.get("source", "test.pdf"),
                "heading_text": p.get("heading", ""),
                "text": p["text"],
            },
        )
        for n, p in enumerate(vars_.get("passages") or [], 1)
    ]


def messages_for(prompt_name: str, vars_: dict) -> list[dict[str, str]]:
    from app.core.config import get_settings
    from app.generation.answer import format_passages
    from app.generation.prompts import load_prompt
    from app.retrieval.rewriter import format_history

    s = get_settings()
    prompt = load_prompt(prompt_name.strip(), ROOT / s.prompts_dir)
    if prompt.name == "rewrite":
        return prompt.render(
            history=format_history(vars_.get("history") or [], s.rewrite_history_turns),
            question=vars_["question"],
        )
    passages = passages_from(vars_)
    return prompt.render(
        passages=format_passages(passages),
        question=vars_["question"],
        count=str(len(passages)),
        not_found=prompt.extras["not_found"],
    )


async def _answer(prompt_name: str, vars_: dict) -> dict:
    from app.generation.llm import OllamaClient

    usage: dict = {}
    llm = OllamaClient()
    text = await llm.chat(messages_for(prompt_name, vars_), usage=usage)
    return {
        "output": text,
        "tokenUsage": {
            "prompt": usage.get("prompt", 0),
            "completion": usage.get("completion", 0),
            "total": usage.get("prompt", 0) + usage.get("completion", 0),
        },
    }


def call_api(prompt: str, options: dict, context: dict) -> dict:
    try:
        return asyncio.run(_answer(prompt, context.get("vars", {})))
    except Exception as exc:  # promptfoo shows the error on the test row
        return {"error": f"{type(exc).__name__}: {exc}"}
