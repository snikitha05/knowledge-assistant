"""Key points of each expected answer, for the "points" answer-correctness judge.

    uv run python -m eval.points            add points for golden rows that have none (or whose
                                            expected answer changed); existing ones are kept

The points are written once by the local model (`prompts/judge_points.yaml`), saved in
`eval/answer_points.json` (committed, reviewed by hand) and then reused by every run, so all runs
are scored against exactly the same points. A unit test checks the file covers every answerable
golden question and matches its current expected answer.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings, get_settings  # noqa: E402
from eval.golden import load_golden  # noqa: E402


def load_points(settings: Settings) -> dict[str, dict]:
    """{question id: {"expected": expected answer, "points": [key point, ...]}}"""
    path = Path(settings.eval_points_path)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def points_for(table: dict[str, dict], qid: str, expected: str) -> list[str] | None:
    """The saved points of a question, or None if missing or made for another expected answer."""
    entry = table.get(qid)
    if not entry or entry.get("expected") != expected:
        return None
    return list(entry.get("points") or []) or None


def save_points(table: dict[str, dict], settings: Settings) -> None:
    Path(settings.eval_points_path).write_text(
        json.dumps(table, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def parse_json_list(text: str, key: str) -> list:
    """The list under `key` in a JSON reply (tolerates text around the JSON object)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"no JSON object in the reply: {text[:200]!r}")
    value = json.loads(text[start : end + 1]).get(key)
    if not isinstance(value, list):
        raise ValueError(f"the reply has no '{key}' list: {text[:200]!r}")
    return value


async def make_points(question: str, expected: str, chat) -> list[str]:
    from app.generation.prompts import load_prompt

    s = get_settings()
    prompt = load_prompt(s.eval_points_prompt)
    reply = await chat(prompt.render(question=question, expected=expected))
    points = [str(p).strip() for p in parse_json_list(reply, "points") if str(p).strip()]
    if not points:
        raise ValueError("no points")
    return points[:4]


async def main() -> int:
    from eval.judge import JsonChat

    s = get_settings()
    table = load_points(s)
    chat = JsonChat(s)
    todo = [
        i
        for i in load_golden(s.eval_golden_path)
        if not i.should_refuse and points_for(table, i.id, i.expected_answer) is None
    ]
    todo.sort(key=lambda i: not i.quick)  # the quick set (scored by `make eval`) first
    print(f"Writing key points for {len(todo)} questions...")
    for n, item in enumerate(todo, 1):
        pts = await make_points(item.question, item.expected_answer, chat)
        table[item.id] = {"expected": item.expected_answer, "points": pts}
        save_points(table, s)
        print(f"  [{n}/{len(todo)}] {item.id}: {pts}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
