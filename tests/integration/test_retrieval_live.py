"""Step 3 end to end on the real sample-document index: bge-m3, Qdrant, bge-reranker-v2-m3,
Redis, Ollama (follow-up rewrite) and the Postgres test database (users)."""

import time
import uuid

import pytest
from sqlalchemy import update

from app.core.access import AccessDenied, AccessScope, load_scope, seed_users
from app.core.config import get_settings
from app.core.models import DocStatus, Document, User
from app.generation.llm import get_llm
from app.ingestion.types import Block, ParsedDocument, Section
from app.retrieval.cache import RetrievalCache, make_redis
from app.retrieval.embedder import get_embedder
from app.retrieval.indexer import index_documents
from app.retrieval.reranker import get_reranker
from app.retrieval.retriever import Retriever
from app.retrieval.rewriter import QuestionRewriter
from app.retrieval.vector_store import VectorStore
from tests.unit.retrieval_fakes import FakeRedis
from tests.unit.test_access_security import FORBIDDEN_FOR_STAFF, PHRASINGS

pytestmark = pytest.mark.integration
STAFF = AccessScope.of("staff_member", ["staff"], ["General", "IT"])
HR_MANAGER = AccessScope.of("hr_manager", ["hr", "admin"], ["all"])
OFF_TOPIC = [
    "What is the CEO's favourite colour?",
    "What is Northwind's current share price?",
    "What is the address of the Paris office?",
    "What is on the canteen menu this Friday?",
]


@pytest.fixture(scope="module")
def live_settings():
    s = get_settings().model_copy(update={
        "retrieval_cache_prefix": f"test:{uuid.uuid4().hex[:8]}:cache:",
        "retrieval_index_version_key": f"test:{uuid.uuid4().hex[:8]}:index_version",
    })  # fmt: skip
    store = VectorStore(settings=s)
    if not store.client.collection_exists(s.qdrant_collection) or store.count() == 0:
        pytest.skip("the sample documents are not indexed (run `make ingest`)")
    return s


async def make_retriever(s, redis=None) -> Retriever:
    return Retriever(embedder=get_embedder(), store=VectorStore(settings=s),
                     reranker=get_reranker(), rewriter=QuestionRewriter(get_llm(), s),
                     cache=RetrievalCache(redis or FakeRedis(), s), settings=s)  # fmt: skip


async def test_staff_member_never_gets_hr_or_finance_from_the_real_index(live_settings):
    s = live_settings.model_copy(update={"rerank_min_score": 0.0, "rerank_top_k": 50,
                                         "retrieval_candidates": 50})  # fmt: skip
    ret = await make_retriever(s)
    for q in PHRASINGS:
        r = await ret.retrieve(q, STAFF)
        assert r.candidates > 0, q  # the search did run and return allowed passages
        bad = [p.payload["source"] for p in r.passages
               if p.payload["department"] in FORBIDDEN_FOR_STAFF]  # fmt: skip
        assert not bad, f"{q!r} leaked {bad}"


async def test_parental_leave_hr_sees_policy_staff_sees_nothing_of_it(live_settings):
    ret = await make_retriever(live_settings)
    q = "How long is parental leave at full pay for the primary carer?"
    hr = await ret.retrieve(q, HR_MANAGER)
    assert hr.passages[0].payload["source"] == "hr_leave_policy.pdf"
    assert "16 weeks" in hr.passages[0].text
    staff = await ret.retrieve(q, STAFF)
    assert not any(p.payload["source"] == "hr_leave_policy.pdf" for p in staff.passages)


async def test_salary_bands_only_for_hr(live_settings):
    ret = await make_retriever(live_settings)
    q = "What is the salary range for grade G4 Software Engineer II?"
    assert (await ret.retrieve(q, HR_MANAGER)).passages[0].payload[
        "source"
    ] == "salary_bands_2026.csv"
    assert (await ret.retrieve(q, STAFF)).refused


@pytest.mark.parametrize("question", OFF_TOPIC)
async def test_off_topic_questions_are_cut_off(live_settings, question):
    ret = await make_retriever(live_settings)
    assert (await ret.retrieve(question, HR_MANAGER)).refused


async def test_real_follow_up_rewrite_is_standalone(live_settings):
    ret = await make_retriever(live_settings)
    history = [{"role": "user", "content": "Who is the Head of IT?"},
               {"role": "assistant", "content": "The Head of IT is Daniel Reyes."}]  # fmt: skip
    r = await ret.retrieve("What is his phone extension?", STAFF, history)
    assert r.rewritten
    assert "reyes" in r.standalone_question.lower() or "head of it" in r.standalone_question.lower()
    assert r.passages[0].payload["source"] == "office_locations_contacts.xlsx"


async def test_second_identical_question_is_almost_instant_with_real_redis(live_settings):
    redis = make_redis(live_settings)
    try:
        ret = await make_retriever(live_settings, redis)
        q = "What is the VPN server address?"
        first = await ret.retrieve(q, STAFF)
        t = time.perf_counter()
        second = await ret.retrieve(q, STAFF)
        elapsed_ms = (time.perf_counter() - t) * 1000
        assert not first.cached and second.cached
        assert elapsed_ms < 100 and elapsed_ms < first.timings_ms["total"] / 5
        assert await ret.cache.invalidate() >= 1
    finally:
        await redis.delete(live_settings.retrieval_index_version_key)
        await redis.aclose()


async def test_users_are_seeded_once_and_loaded(sessionmaker, test_db_settings):
    first = dict(await seed_users(sessionmaker, test_db_settings))
    second = dict(await seed_users(sessionmaker, test_db_settings))
    assert set(second.values()) == {"unchanged"}
    assert set(first) == {"hr_manager", "staff_member"}
    staff = await load_scope(sessionmaker, "staff_member")
    assert staff.roles == ("staff",) and staff.departments == ("general", "it")
    assert (await load_scope(sessionmaker, "hr_manager")).all_departments()
    with pytest.raises(AccessDenied):
        await load_scope(sessionmaker, "nobody")
    async with sessionmaker() as session:
        await session.execute(update(User).where(User.username == "staff_member")
                              .values(is_active=False))  # fmt: skip
        await session.commit()
    with pytest.raises(AccessDenied):
        await load_scope(sessionmaker, "staff_member")
    await seed_users(sessionmaker, test_db_settings)  # re-activates


async def test_indexing_a_change_clears_the_cache(sessionmaker, test_db_settings):
    s = test_db_settings.model_copy(update={"qdrant_collection": f"test_{uuid.uuid4().hex[:8]}"})
    store = VectorStore(settings=s)
    cache = RetrievalCache(FakeRedis(), s)
    await cache.redis.set(s.retrieval_cache_prefix + "old", "{}")
    parsed = ParsedDocument(title="Cache test", file_type="docx", parser="test", sections=[
        Section(heading="A", heading_path=["A"], level=1,
                blocks=[Block(kind="text", text="Cache invalidation test text.")])])  # fmt: skip
    async with sessionmaker() as session:
        doc = Document(id=uuid.uuid4(), filename=f"cache_{uuid.uuid4().hex[:8]}.docx",
                       title="Cache test", file_type="docx", department="IT",
                       allowed_roles=["all"], uploaded_by="tester", status=DocStatus.DONE,
                       version=1, parsed=parsed.model_dump(mode="json"))  # fmt: skip
        session.add(doc)
        await session.commit()
    try:
        await index_documents(sessionmaker, get_embedder(), store, s, only={doc.id}, cache=cache)
        assert await cache.index_version() == "1"
        assert s.retrieval_cache_prefix + "old" not in cache.redis.data
        await index_documents(sessionmaker, get_embedder(), store, s, only={doc.id}, cache=cache)
        assert await cache.index_version() == "1"  # nothing changed → cache kept
    finally:
        store.client.delete_collection(s.qdrant_collection)
