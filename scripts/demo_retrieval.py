"""Show what each demo user gets for the same five questions, plus a follow-up and a cache hit.

Usage: uv run python scripts/demo_retrieval.py      (make demo-retrieval)
Needs `make up`, `make index`, `make seed-users` and Ollama running.
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.access import AccessDenied, load_scope  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.retrieval.retriever import RetrievalResult, build_retriever  # noqa: E402

QUESTIONS = [
    "How long is parental leave at full pay for the primary carer?",
    "What is the salary range for grade G4 Software Engineer II?",
    "What is the maximum hotel cost per night in London?",
    "What is the VPN server address?",
    "What is the CEO's favourite colour?",
]
FOLLOW_UP = [{"role": "user", "content": "Who is the Head of IT?"},
             {"role": "assistant", "content": "The Head of IT is Daniel Reyes."}]  # fmt: skip
FOLLOW_UP_Q = "What is his phone extension?"
SNIPPET = 160


def summary(r: RetrievalResult) -> list[str]:
    if r.refused:
        return ["    -> nothing found that this user may read (the assistant will say so)"]
    lines = []
    for i, p in enumerate(r.passages[:3], 1):
        pl = p.payload
        text = " ".join(p.text.split())
        text = text[:SNIPPET].rsplit(" ", 1)[0] + " …" if len(text) > SNIPPET else text
        lines.append(f"    [{i}] {p.rerank_score:.2f}  {pl.get('source')} ({pl.get('department')})"
                     f" — {pl.get('heading_text')}")  # fmt: skip
        lines.append(f"         {text}")
    if len(r.passages) > 3:
        lines.append(f"    … and {len(r.passages) - 3} more passage(s)")
    return lines


async def main() -> int:
    s = get_settings()
    configure_logging("WARNING")
    engine = make_engine(s)
    try:
        scopes = [await load_scope(make_sessionmaker(engine), u["username"]) for u in s.demo_users]
    except AccessDenied as exc:
        print(f"{exc}. Run `make seed-users` first.")
        return 1
    finally:
        await engine.dispose()
    retriever = build_retriever(s)
    await retriever.cache.invalidate()  # start from an empty cache so timings are honest
    print("Loading models (first question is slower)...")
    await retriever.retrieve("warm up", scopes[0])
    await retriever.cache.invalidate()

    for scope in scopes:
        print("\n" + "=" * 100)
        print(f"USER: {scope.username}   roles: {', '.join(scope.roles)}   "
              f"departments: {', '.join(scope.departments)}")  # fmt: skip
        print("=" * 100)
        for n, q in enumerate(QUESTIONS, 1):
            r = await retriever.retrieve(q, scope)
            print(f"\n{n}. {q}   ({r.timings_ms['total']:.0f} ms, "
                  f"{len(r.passages)} passage(s) kept of {r.candidates})")  # fmt: skip
            print("\n".join(summary(r)))

        print(f'\nFollow-up: after "Who is the Head of IT?", the user asks "{FOLLOW_UP_Q}"')
        r = await retriever.retrieve(FOLLOW_UP_Q, scope, FOLLOW_UP)
        print(f'    rewritten to: "{r.standalone_question}"  ({r.timings_ms["total"]:.0f} ms)')
        print("\n".join(summary(r)))

    print("\n" + "=" * 100)
    print("CACHE: the same question asked twice")
    q, scope = QUESTIONS[3], scopes[1]
    for attempt in ("first time (after clearing the cache)", "second time"):
        if attempt.startswith("first"):
            await retriever.cache.invalidate()
        t = time.perf_counter()
        r = await retriever.retrieve(q, scope)
        ms = (time.perf_counter() - t) * 1000
        print(f"    {attempt}: {ms:.0f} ms, {'from cache' if r.cached else 'full search'}")
    await retriever.cache.redis.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
