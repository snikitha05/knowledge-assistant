"""Step 2 end to end: real bge-m3, real Qdrant (a throw-away collection) and Postgres test DB."""

import math
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.models import DocStatus, Document
from app.ingestion.parsers.tabular import parse_csv
from app.ingestion.types import Block, ParsedDocument, Section
from app.retrieval.embedder import get_embedder
from app.retrieval.indexer import IndexStatus, index_documents
from app.retrieval.vector_store import VectorStore

pytestmark = pytest.mark.integration
SAMPLES = Path(__file__).parents[2] / "sample_docs"


@pytest.fixture(scope="module")
def embedder():
    return get_embedder()


@pytest.fixture
def store(test_db_settings):
    s = test_db_settings.model_copy(update={"qdrant_collection": f"test_{uuid.uuid4().hex[:8]}"})
    st = VectorStore(settings=s)
    yield st
    st.client.delete_collection(s.qdrant_collection)


def policy() -> ParsedDocument:
    return ParsedDocument(
        title="Travel Policy", file_type="docx", parser="test",
        sections=[Section(heading="Hotels", heading_path=["Hotels"], level=1, blocks=[
            Block(kind="text", text="The maximum hotel cost per night in London is £180."),
        ])],
    )  # fmt: skip


async def add_doc(sm, parsed: ParsedDocument, roles=("all",), department="Finance") -> Document:
    async with sm() as session:
        doc = Document(
            id=uuid.uuid4(), filename=f"idx_{uuid.uuid4().hex[:8]}.{parsed.file_type}",
            title=parsed.title, file_type=parsed.file_type, department=department,
            allowed_roles=list(roles), uploaded_by="tester", status=DocStatus.DONE, version=1,
            parsed=parsed.model_dump(mode="json"),
        )  # fmt: skip
        session.add(doc)
        await session.commit()
        return doc


def test_real_bge_m3_vectors(embedder):
    a, b, c = embedder.embed(
        ["How many days of annual leave?", "Annual leave is 25 days.", "Mileage is 45p a mile."]
    )
    assert len(a.dense) == 1024
    assert math.isclose(math.sqrt(sum(x * x for x in a.dense)), 1.0, rel_tol=1e-3)
    assert a.sparse and all(w > 0 for w in a.sparse.values())

    def cos(x, y):
        return sum(p * q for p, q in zip(x.dense, y.dense, strict=True))

    assert cos(a, b) > cos(a, c)


async def test_index_search_reindex_and_remove(sessionmaker, test_db_settings, store, embedder):
    s = store.settings
    travel = await add_doc(sessionmaker, policy())
    salary = await add_doc(sessionmaker, parse_csv(SAMPLES / "salary_bands_2026.csv"),
                           roles=("admin", "hr"), department="HR")  # fmt: skip
    mine = {travel.id, salary.id}

    results = await index_documents(sessionmaker, embedder, store, s, only=mine)
    by_file = {r.filename: r for r in results if r.filename in (travel.filename, salary.filename)}
    assert {r.status for r in by_file.values()} == {IndexStatus.INDEXED}
    first_ids = store.point_ids()
    assert len(first_ids) == store.count() >= 2

    # The salary CSV is one whole table chunk, readable only by HR and admin.
    pts, _ = store.client.scroll(s.qdrant_collection, limit=50, with_payload=True)
    salary_chunks = [p.payload for p in pts if p.payload["doc_id"] == str(salary.id)]
    assert len(salary_chunks) == 1
    assert salary_chunks[0]["kind"] == "table"
    assert (
        "| G4 | Engineering | Software Engineer II | 52000 | 60000 | 68000"
        in (salary_chunks[0]["text"])
    )
    assert salary_chunks[0]["allowed_roles"] == ["admin", "hr"]
    assert salary_chunks[0]["department"] == "HR"
    assert salary_chunks[0]["heading_path"]

    # Hybrid search finds the right passage; role filter hides the salary table.
    q = embedder.embed_query("What is the hotel limit per night in London?")
    assert store.hybrid_search(q, limit=1)[0].payload["doc_id"] == str(travel.id)
    q = embedder.embed_query("salary range for grade G4")
    assert store.hybrid_search(q, limit=1)[0].payload["doc_id"] == str(salary.id)
    assert all(h.payload["doc_id"] != str(salary.id)
               for h in store.hybrid_search(q, limit=5, roles=["sales"]))  # fmt: skip

    # Running again changes nothing; forcing re-index keeps the very same points.
    again = await index_documents(sessionmaker, embedder, store, s, only=mine)
    assert {r.status for r in again if r.filename == travel.filename} == {IndexStatus.UNCHANGED}
    await index_documents(sessionmaker, embedder, store, s, force=True, only=mine)
    assert store.point_ids() == first_ids

    # A new version replaces the old chunks; a document that becomes a duplicate disappears.
    async with sessionmaker() as session:
        doc = await session.get(Document, travel.id)
        doc.version = 2
        dup = await session.get(Document, salary.id)
        dup.status = DocStatus.DUPLICATE
        await session.commit()
    await index_documents(sessionmaker, embedder, store, s, only=mine)
    pts, _ = store.client.scroll(s.qdrant_collection, limit=50, with_payload=True)
    left = [p.payload for p in pts if p.payload["doc_id"] in {str(travel.id), str(salary.id)}]
    assert left and all(p["doc_id"] == str(travel.id) and p["doc_version"] == 2 for p in left)
    async with sessionmaker() as session:
        rows = (await session.execute(select(Document).where(Document.id.in_(mine)))).scalars()
        state = {d.id: (d.indexed_version, d.chunk_count) for d in rows}
    assert state[travel.id] == (2, 1)
    assert state[salary.id] == (None, None)


async def test_document_deleted_while_indexing_stays_deleted(sessionmaker, test_db_settings,
                                                             store, embedder):  # fmt: skip
    """An admin removes a file seconds after uploading it, while the API is still indexing it:
    the indexer must not leave the deleted document's passages searchable (this happened once,
    to a test upload, and the passages stayed in the real index until the next indexing run)."""
    import asyncio

    from app.api.removal import remove_document
    from app.core.db import make_engine, make_sessionmaker

    victim = await add_doc(sessionmaker, policy())
    other = await add_doc(sessionmaker, policy(), department="General")

    def remove_victim() -> None:
        async def run():  # the admin's delete, on its own connection (as in the API)
            engine = make_engine(test_db_settings)
            try:
                async with make_sessionmaker(engine)() as session:
                    doc = await session.get(Document, victim.id)
                    await remove_document(session, doc, test_db_settings, store=store,
                                          clear_cache=False)  # fmt: skip
            finally:
                await engine.dispose()

        asyncio.run(run())

    class DeleteDuringWrite:
        """The real store, but the victim is removed just before its passages are written."""

        def __getattr__(self, name):
            return getattr(store, name)

        def replace_document(self, doc_id, points):
            if doc_id == str(victim.id):
                remove_victim()
            return store.replace_document(doc_id, points)

    results = await index_documents(sessionmaker, embedder, DeleteDuringWrite(),
                                    store.settings, only={victim.id, other.id})  # fmt: skip
    by_file = {r.filename: r for r in results}
    assert by_file[victim.filename].status == IndexStatus.REMOVED
    assert by_file[victim.filename].note == "deleted while indexing"
    assert by_file[other.filename].status == IndexStatus.INDEXED  # the rest of the run went on
    assert store.count(str(victim.id)) == 0
    assert store.count(str(other.id)) >= 1
    async with sessionmaker() as session:
        assert await session.get(Document, victim.id) is None
        assert (await session.get(Document, other.id)).indexed_version == 1
