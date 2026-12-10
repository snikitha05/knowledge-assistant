"""Qdrant store on an in-memory Qdrant: collection setup, safe re-indexing, deletes, search."""

import math
import uuid

import pytest
from qdrant_client import QdrantClient

from app.core.config import Settings
from app.core.models import Document
from app.ingestion.chunker import Chunk
from app.retrieval.embedder import Embedding
from app.retrieval.indexer import build_points, chunk_payload
from app.retrieval.vector_store import VectorStore, point_id

DIM = 4


@pytest.fixture
def store() -> VectorStore:
    s = Settings(_env_file=None, embedding_dense_dim=DIM, qdrant_collection="test_knowledge",
                 qdrant_upsert_batch=2)  # fmt: skip
    st = VectorStore(QdrantClient(":memory:"), s)
    assert st.ensure_collection() is True
    assert st.ensure_collection() is False  # second call: already there
    return st


def unit(*xs: float) -> list[float]:
    n = math.sqrt(sum(x * x for x in xs))
    return [x / n for x in xs]


def document(version=1, roles=("all",), department="HR") -> Document:
    return Document(id=uuid.uuid4(), filename="leave.pdf", title="Leave Policy", file_type="pdf",
                    department=department, allowed_roles=list(roles), version=version)  # fmt: skip


def chunks(n: int) -> list[Chunk]:
    return [
        Chunk(chunk_index=i, kind="table" if i == 0 else "text", text=f"text {i}",
              embed_text=f"Leave Policy > Leave\n\ntext {i}",
              heading_path=["Leave Policy", "Leave"],
              section="Leave", page=i + 1, pages=[i + 1], token_count=2)
        for i in range(n)
    ]  # fmt: skip


def embeddings(n: int, offset: int = 0) -> list[Embedding]:
    return [Embedding(dense=unit(1, i + 1 + offset, 0, 1), sparse={100 + i: 0.5}) for i in range(n)]


def index(store: VectorStore, doc: Document, n: int) -> int:
    return store.replace_document(str(doc.id), build_points(doc, chunks(n), embeddings(n)))


def test_wrong_dense_size_is_reported(store):
    other = Settings(_env_file=None, embedding_dense_dim=8, qdrant_collection="test_knowledge")
    with pytest.raises(RuntimeError, match="dense size"):
        VectorStore(store.client, other).ensure_collection()


def test_payload_has_all_metadata(store):
    doc = document(roles=("hr", "admin"))
    index(store, doc, 2)
    points, _ = store.client.scroll(store.collection, limit=10, with_payload=True)
    p = next(pt.payload for pt in points if pt.payload["chunk_index"] == 1)
    assert p["doc_id"] == str(doc.id)
    assert p["source"] == "leave.pdf"
    assert p["department"] == "HR"
    assert p["allowed_roles"] == ["admin", "hr"]
    assert p["heading_path"] == ["Leave Policy", "Leave"]
    assert p["heading_text"] == "Leave Policy > Leave"
    assert p["section"] == "Leave"
    assert p["page"] == 2
    assert p["doc_version"] == 1
    assert p["text"] == "text 1"
    assert p["chunk_id"] == point_id(str(doc.id), 1, 1)


def test_reindexing_the_same_version_is_idempotent(store):
    doc = document()
    assert index(store, doc, 3) == 0
    first = store.point_ids(str(doc.id))
    assert index(store, doc, 3) == 0
    assert store.point_ids(str(doc.id)) == first
    assert store.count() == 3


def test_a_new_version_replaces_old_chunks(store):
    doc = document()
    index(store, doc, 3)
    doc.version = 2
    assert index(store, doc, 2) == 3  # the 3 old points are deleted
    assert store.count(str(doc.id)) == 2
    points, _ = store.client.scroll(store.collection, limit=10, with_payload=True)
    assert {p.payload["doc_version"] for p in points} == {2}


def test_fewer_chunks_in_the_same_version_leaves_no_leftovers(store):
    doc = document()
    index(store, doc, 4)
    assert index(store, doc, 2) == 2
    assert store.count(str(doc.id)) == 2


def test_delete_round_trip_only_touches_that_document(store):
    a, b = document(), document()
    index(store, a, 2)
    index(store, b, 3)
    store.delete_document(str(a.id))
    assert store.count(str(a.id)) == 0
    assert store.count(str(b.id)) == 3
    assert store.delete_except({str(b.id)}) == []
    assert store.delete_except(set()) == [str(b.id)]
    assert store.count() == 0


def test_hybrid_search_finds_the_closest_chunk_and_filters_by_role(store):
    public, secret = document(), document(roles=("hr", "admin"))
    index(store, public, 3)
    store.replace_document(
        str(secret.id),
        build_points(secret, chunks(1), [Embedding(dense=unit(0, 0, 1, 0), sparse={999: 1.0})]),
    )
    query = Embedding(dense=unit(0, 0, 1, 0), sparse={999: 1.0})
    hits = store.hybrid_search(query, limit=2)
    assert hits[0].payload["doc_id"] == str(secret.id)
    as_sales = store.hybrid_search(query, limit=5, roles=["sales"])
    assert as_sales and all(h.payload["allowed_roles"] == ["all"] for h in as_sales)
    as_hr = store.hybrid_search(query, limit=1, roles=["HR"])
    assert as_hr[0].payload["doc_id"] == str(secret.id)


def test_chunk_payload_matches_chunk(store):
    doc = document()
    c = chunks(1)[0]
    p = chunk_payload(doc, c)
    assert (p["kind"], p["pages"], p["title"]) == ("table", [1], "Leave Policy")
