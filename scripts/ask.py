"""Ask one question and watch the answer stream in, then see the sources it cites.

Usage: uv run python scripts/ask.py --user hr_manager "How many days of annual leave do I get?"
       (make ask Q="..." USER=staff_member)   --debug also shows the model's raw reply and
       any sentences the citation check removed.
Needs `make up`, an index (`make index`), `make seed-users` and Ollama running.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.access import AccessDenied, load_scope  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.generation.answer import Answerer, get_answerer  # noqa: E402


def print_sources(answer: dict) -> None:
    if answer["refused"]:
        print(f"   (no sources: {answer['reason'].replace('_', ' ')})")
        return
    for s in answer["sources"]:
        where = " › ".join(s["heading_path"][1:]) or s["title"]
        page = f", page {s['page']}" if s.get("page") else ""
        print(f"   [{s['id']}] {s['source']} — {where}{page}   (score {s['score']:.2f})")


async def ask(answerer: Answerer, scope, question: str, debug: bool = False) -> dict:
    answer = {}
    async for event in answerer.stream(question, scope):
        if event["type"] == "token":
            print(event["text"], end="", flush=True)
        elif event["type"] == "done":
            answer = event["answer"]
    print("\n\n   Sources:")
    print_sources(answer)
    if debug:
        print(f"\n   raw model reply: {answer['raw_answer']!r}")
        for r in answer["removed"]:
            print(f"   removed: {r['text']!r} ({r['reason']})")
    return answer


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--user", default="hr_manager")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    configure_logging("WARNING")
    engine = make_engine(get_settings())
    try:
        scope = await load_scope(make_sessionmaker(engine), a.user)
    except AccessDenied as exc:
        print(f"{exc}. Run `make seed-users` first.")
        return 1
    finally:
        await engine.dispose()
    print(f"[{a.user}] {a.question}\n")
    await ask(get_answerer(), scope, a.question, a.debug)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
