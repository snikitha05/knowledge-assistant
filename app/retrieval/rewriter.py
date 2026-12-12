"""Turn a follow-up ("and how many days is it?") plus chat history into a standalone question.

Skipped when there is no history. If the LLM fails or returns something unusable, the original
question is used. The rewrite only changes the search text: it never changes who may read what.
"""

from dataclasses import dataclass, field

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.generation.prompts import Prompt, load_prompt

log = get_logger(__name__)
ROLE_LABELS = {"user": "User", "assistant": "Assistant"}


@dataclass
class Rewrite:
    question: str  # the standalone question used for search
    rewritten: bool
    note: str = ""
    usage: dict = field(default_factory=dict)  # tokens when the model was asked (Step 7)


def format_history(history: list[dict[str, str]], turns: int) -> str:
    lines = []
    for msg in history[-turns:] if turns > 0 else []:
        label = ROLE_LABELS.get(msg.get("role", ""))
        content = " ".join(str(msg.get("content", "")).split())
        if label and content:
            lines.append(f"{label}: {content}")
    return "\n".join(lines)


def clean_rewrite(text: str) -> str:
    text = " ".join(text.split())
    for prefix in ("standalone question:", "question:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :].strip()
    return text.strip().strip('"').strip("'").strip("“”").strip()


class QuestionRewriter:
    def __init__(self, llm, settings: Settings | None = None, prompt: Prompt | None = None):
        self.llm = llm
        self.settings = settings or get_settings()
        self.prompt = prompt or load_prompt(self.settings.rewrite_prompt)

    async def rewrite(self, question: str, history: list[dict[str, str]] | None) -> Rewrite:
        question = " ".join(question.split())
        s = self.settings
        context = format_history(history or [], s.rewrite_history_turns)
        if not context:
            return Rewrite(question, rewritten=False, note="no history")
        usage: dict = {}
        try:
            out = await self.llm.chat(
                self.prompt.render(history=context, question=question), usage=usage
            )
        except Exception as exc:
            log.warning("rewrite_failed", error=f"{type(exc).__name__}: {exc}")
            return Rewrite(question, rewritten=False, note="rewrite failed")
        out = clean_rewrite(out)
        if not out or len(out) > s.rewrite_max_chars:
            log.warning("rewrite_unusable", length=len(out))
            return Rewrite(question, rewritten=False, note="rewrite unusable", usage=usage)
        return Rewrite(out, rewritten=out != question, usage=usage)
