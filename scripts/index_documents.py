"""Index every parsed document into Qdrant (chunks + bge-m3 dense/sparse vectors); print a table.

Usage: uv run python scripts/index_documents.py          (only new or changed documents)
       uv run python scripts/index_documents.py --all    (re-index everything)
Safe to run again: unchanged documents are skipped, and re-indexing replaces chunks in place.
Runs on the Mac (Apple GPU). Needs `make up` (Postgres + Qdrant).
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.retrieval.cache import RetrievalCache, make_redis  # noqa: E402
from app.retrieval.embedder import get_embedder  # noqa: E402
from app.retrieval.indexer import IndexStatus, index_documents  # noqa: E402
from app.retrieval.vector_store import VectorStore  # noqa: E402
from scripts.ingest_folder import print_table  # noqa: E402

LABELS = {
    IndexStatus.INDEXED: "indexed",
    IndexStatus.UNCHANGED: "unchanged, skipped",
    IndexStatus.REMOVED: "removed from search",
    IndexStatus.FAILED: "FAILED",
}


async def main(force: bool) -> int:
    s = get_settings()
    configure_logging("WARNING")
    engine = make_engine(s)
    store = VectorStore(settings=s)
    started = time.monotonic()
    print("Indexing documents into Qdrant (the embedding model loads on first use)...")
    redis = make_redis(s)
    results = await index_documents(make_sessionmaker(engine), get_embedder(), store, s, force,
                                    cache=RetrievalCache(redis, s))  # fmt: skip
    await redis.aclose()
    await engine.dispose()
    rows = [
        [r.filename, r.department, ", ".join(r.allowed_roles), LABELS[r.status], r.chunks, r.note]
        for r in results
    ]
    print_table(rows, ["File", "Department", "Who may read", "Search index", "Chunks", "Note"])
    print(
        f"Collection '{s.qdrant_collection}' now holds {store.count()} chunks "
        f"({time.monotonic() - started:.1f} s)."
    )
    return 1 if any(r.status == IndexStatus.FAILED for r in results) else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--all", action="store_true", help="re-index every document")
    sys.exit(asyncio.run(main(ap.parse_args().all)))
