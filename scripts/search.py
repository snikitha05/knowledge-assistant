"""Type a question and see the passages a user would get (the full Step 3 retrieval).

Usage: uv run python scripts/search.py --user staff_member "How long is parental leave?"
       uv run python scripts/search.py --user hr_manager            (type questions; Enter quits)
       uv run python scripts/search.py --role sales "…"   (raw hybrid search preview, one role)
       uv run python scripts/search.py "…"                (raw hybrid search over everything)
With --user: follow-up rewrite (questions typed in one session are a conversation), hybrid
search filtered by the user's access groups, re-ranking, relevance cut-off and the cache.
"""

import argparse
import asyncio
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.access import AccessDenied, AccessScope, load_scope  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.retrieval.embedder import get_embedder  # noqa: E402
from app.retrieval.retriever import RetrievalResult, Retriever, build_retriever  # noqa: E402
from app.retrieval.vector_store import SearchHit, VectorStore  # noqa: E402


def _snippet(text: str, chars: int) -> str:
    if len(text) > chars:
        text = text[:chars].rsplit(" ", 1)[0] + " …"
    return textwrap.indent(text, "    | ")


def _where(p: dict) -> str:
    page = f", page {p['page']}" if p.get("page") else ""
    rows = f", rows {p['table_rows']}" if p.get("table_rows") else ""
    return f"{p.get('source')}{page}{rows} | {p.get('kind')}"


def format_hit(rank: int, hit: SearchHit, snippet_chars: int) -> str:
    p = hit.payload
    head = (
        f"[{rank}] score {hit.score:.3f} | {_where(p)}\n"
        f"    Section: {p.get('heading_text')}\n"
        f"    Department: {p.get('department')} | "
        f"Who may read: {', '.join(p.get('allowed_roles', []))}"
    )
    return f"{head}\n{_snippet(p.get('text', ''), snippet_chars)}"


def format_result(r: RetrievalResult, scope: AccessScope, snippet_chars: int) -> str:
    lines = [f'Question: "{r.question}"  (user: {scope.username})']
    if r.rewritten:
        lines.append(f'Searched as: "{r.standalone_question}"')
    how = "from cache" if r.cached else f"{r.candidates} candidates re-ranked"
    lines.append(f"Time: {r.timings_ms.get('total', 0):.0f} ms ({how})")
    lines.append("")
    if r.refused:
        lines.append("Nothing relevant that this user may read: the assistant will say it "
                     "couldn't find this in the documents.")  # fmt: skip
    for i, p in enumerate(r.passages, 1):
        pl = p.payload
        lines += [
            f"[{i}] relevance {p.rerank_score:.2f} | {_where(pl)}",
            f"    Section: {pl.get('heading_text')}",
            f"    Department: {pl.get('department')} | "
            f"Who may read: {', '.join(pl.get('allowed_roles', []))}",
            _snippet(p.text, snippet_chars),
            "",
        ]
    return "\n".join(lines)


def raw_search(question: str, store: VectorStore, roles: list[str] | None, top_k: int) -> str:
    s = store.settings
    hits = store.hybrid_search(get_embedder().embed_query(question), limit=top_k, roles=roles)
    who = f"role: {', '.join(roles)}" if roles else "all documents (admin view)"
    lines = [f'Question: "{question}"  ({who}, raw hybrid search, no re-ranking)', ""]
    if not hits:
        lines.append("No passages found.")
    for i, hit in enumerate(hits, 1):
        lines += [format_hit(i, hit, s.search_snippet_chars), ""]
    return "\n".join(lines)


async def user_search(username: str, question: str) -> int:
    s = get_settings()
    engine = make_engine(s)
    try:
        scope = await load_scope(make_sessionmaker(engine), username)
    except AccessDenied as exc:
        print(f"{exc}. Run `make seed-users` to create the demo users.")
        return 1
    finally:
        await engine.dispose()
    retriever: Retriever = build_retriever(s)
    history: list[dict[str, str]] = []
    try:
        while True:
            q = question
            if not q:
                try:
                    q = input(f"\nQuestion as {username} (Enter to quit): ").strip()
                except EOFError:
                    return 0
                if not q:
                    return 0
            r = await retriever.retrieve(q, scope, history)
            print(format_result(r, scope, s.search_snippet_chars))
            if question:
                return 0
            # Only the questions go into the history here; answers come in Step 4.
            history.append({"role": "user", "content": q})
    finally:
        await retriever.cache.redis.aclose()


def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("question", nargs="*")
    ap.add_argument("--user", help="search as this user (full retrieval)")
    ap.add_argument("--role", action="append", help="raw preview as this role (repeatable)")
    ap.add_argument("-k", type=int, default=s.search_top_k, help="passages (raw preview)")
    args = ap.parse_args()
    configure_logging("WARNING")
    store = VectorStore(settings=s)
    if not store.client.collection_exists(s.qdrant_collection):
        print("The search index is empty. Run `make index` first.")
        return 1
    question = " ".join(args.question).strip()
    if args.user:
        return asyncio.run(user_search(args.user, question))
    if question:
        print(raw_search(question, store, args.role, args.k))
        return 0
    while True:
        try:
            question = input("\nType a question (Enter to quit): ").strip()
        except EOFError:
            return 0
        if not question:
            return 0
        print(raw_search(question, store, args.role, args.k))


if __name__ == "__main__":
    sys.exit(main())
