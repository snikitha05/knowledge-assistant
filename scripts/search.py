"""Type a question and see the best-matching passages (hybrid dense + sparse search).

Usage: uv run python scripts/search.py "How many days of annual leave do I get?"
       uv run python scripts/search.py                  (asks for questions until you press Enter)
       uv run python scripts/search.py --role sales "…" (only what that role may read)
This is a preview of Step 2's index. Re-ranking and relevance cut-off come in Step 3.
"""

import argparse
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.retrieval.embedder import get_embedder  # noqa: E402
from app.retrieval.vector_store import SearchHit, VectorStore  # noqa: E402


def format_hit(rank: int, hit: SearchHit, snippet_chars: int) -> str:
    p = hit.payload
    page = f", page {p['page']}" if p.get("page") else ""
    rows = f", rows {p['table_rows']}" if p.get("table_rows") else ""
    head = (
        f"[{rank}] score {hit.score:.3f} | {p.get('source')}{page}{rows} | {p.get('kind')}\n"
        f"    Section: {p.get('heading_text')}\n"
        f"    Department: {p.get('department')} | "
        f"Who may read: {', '.join(p.get('allowed_roles', []))}"
    )
    text = p.get("text", "")
    if len(text) > snippet_chars:
        text = text[:snippet_chars].rsplit(" ", 1)[0] + " …"
    body = textwrap.indent(text, "    | ")
    return f"{head}\n{body}"


def search(question: str, store: VectorStore, roles: list[str] | None, top_k: int) -> str:
    s = store.settings
    hits = store.hybrid_search(get_embedder().embed_query(question), limit=top_k, roles=roles)
    who = f"role: {', '.join(roles)}" if roles else "all documents (admin view)"
    lines = [f'Question: "{question}"  ({who})', ""]
    if not hits:
        lines.append("No passages found.")
    for i, hit in enumerate(hits, 1):
        lines += [format_hit(i, hit, s.search_snippet_chars), ""]
    return "\n".join(lines)


def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("question", nargs="*")
    ap.add_argument("--role", action="append", help="search as this role (repeatable)")
    ap.add_argument("-k", type=int, default=s.search_top_k, help="number of passages")
    args = ap.parse_args()
    configure_logging("WARNING")
    store = VectorStore(settings=s)
    if not store.client.collection_exists(s.qdrant_collection):
        print("The search index is empty. Run `make index` first.")
        return 1
    question = " ".join(args.question).strip()
    if question:
        print(search(question, store, args.role, args.k))
        return 0
    while True:
        try:
            question = input("\nType a question (Enter to quit): ").strip()
        except EOFError:
            return 0
        if not question:
            return 0
        print(search(question, store, args.role, args.k))


if __name__ == "__main__":
    sys.exit(main())
