"""Eight questions answered with citations (six the documents answer, two they don't).

Usage: uv run python scripts/demo_answers.py [--debug]     (make demo-answers)
Needs `make up`, an index, `make seed-users` and Ollama running.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.access import AccessDenied, load_scope  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.generation.answer import get_answerer  # noqa: E402
from scripts.ask import ask  # noqa: E402

QUESTIONS = [
    "How long is parental leave at full pay for the primary carer?",
    "What is the maximum hotel cost per night in London?",
    "What is the mileage rate for using my own car?",
    "What should I do if my laptop is stolen?",
    "When is the Manchester office closed, and why?",
    "Who must approve a £25,000 purchase, and how many quotes are needed?",
    # The documents cannot answer these two:
    "What is the CEO's favourite colour?",
    "How much bonus was paid to the sales team in 2025?",
]
USER = "hr_manager"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    configure_logging("WARNING")
    engine = make_engine(get_settings())
    try:
        scope = await load_scope(make_sessionmaker(engine), USER)
    except AccessDenied as exc:
        print(f"{exc}. Run `make seed-users` first.")
        return 1
    finally:
        await engine.dispose()
    answerer = get_answerer()
    await answerer.retriever.cache.invalidate()
    print("Loading models...")
    await answerer.retriever.retrieve("warm up", scope)
    for n, q in enumerate(QUESTIONS, 1):
        print("\n" + "=" * 100)
        print(f"{n}. [{USER}] {q}\n")
        t = time.perf_counter()
        ans = await ask(answerer, scope, q, a.debug)
        print(f"   ({time.perf_counter() - t:.1f} s{', refused' if ans['refused'] else ''})")
    await answerer.retriever.cache.redis.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
