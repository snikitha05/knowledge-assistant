"""Small, fast stand-ins for the retrieval pipeline's heavy parts (no models, no services).

- FakeEmbedder: bag-of-words hashed into a small dense vector + a sparse vector of word ids.
- FakeReranker: the share of question words found in the passage.
- FakeLLM: returns a fixed reply (or raises), recording the messages it was sent.
- FakeRedis: the handful of async Redis calls the cache uses, in memory.
- A tiny corpus with HR, Finance, General and IT passages, indexed into an in-memory Qdrant.
"""

import fnmatch
import hashlib
import math
import re

from qdrant_client import QdrantClient

from app.core.config import Settings
from app.retrieval.cache import RetrievalCache
from app.retrieval.embedder import Embedding
from app.retrieval.retriever import Retriever
from app.retrieval.rewriter import QuestionRewriter
from app.retrieval.vector_store import ChunkPoint, VectorStore, point_id

DIM = 64
WORD = re.compile(r"[a-z0-9£]+")


def words(text: str) -> list[str]:
    return WORD.findall(text.lower())


def _h(word: str) -> int:
    return int(hashlib.md5(word.encode()).hexdigest()[:8], 16)


class FakeEmbedder:
    def __init__(self):
        self.calls = 0

    def embed_query(self, text: str) -> Embedding:
        self.calls += 1
        return self.embed([text])[0]

    def embed(self, texts: list[str], max_length=None) -> list[Embedding]:
        out = []
        for text in texts:
            vec = [0.0] * DIM
            sparse: dict[int, float] = {}
            for w in words(text):
                vec[_h(w) % DIM] += 1.0
                sparse[_h(w) % 100_000] = 1.0
            if not any(vec):
                vec[0] = 1.0
            n = math.sqrt(sum(x * x for x in vec))
            out.append(Embedding(dense=[x / n for x in vec], sparse=sparse))
        return out


class FakeReranker:
    def __init__(self):
        self.calls = 0

    def score(self, question: str, passages: list[str]) -> list[float]:
        self.calls += 1
        q = set(words(question)) - {"the", "a", "is", "what", "how", "of", "for", "my", "i", "do"}
        if not q:
            return [0.0] * len(passages)
        return [len(q & set(words(p))) / len(q) for p in passages]


class FakeLLM:
    def __init__(self, reply: str = "", error: Exception | None = None):
        self.reply, self.error, self.messages = reply, error, []

    async def chat(self, messages, **kw) -> str:
        self.messages.append(messages)
        if self.error:
            raise self.error
        return self.reply


class FakeRedis:
    def __init__(self, broken: bool = False):
        self.data: dict[str, object] = {}
        self.ttl: dict[str, int] = {}
        self.broken = broken

    def _check(self):
        if self.broken:
            raise ConnectionError("redis is down")

    async def get(self, key):
        self._check()
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self._check()
        self.data[key] = value
        if ex:
            self.ttl[key] = ex

    async def incr(self, key):
        self._check()
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    async def scan_iter(self, match="*"):
        self._check()
        for key in list(self.data):
            if fnmatch.fnmatch(key, match):
                yield key

    async def delete(self, *keys):
        self._check()
        for k in keys:
            self.data.pop(k, None)
            self.ttl.pop(k, None)

    async def aclose(self):
        pass


# (source, department, allowed_roles, heading, text)
CORPUS = [
    ("hr_leave_policy.pdf", "HR", ["all"], "Parental leave",
     "Primary carers receive 16 weeks parental leave at full pay. Maternity, paternity and "
     "adoption leave. Annual leave is 25 days."),
    ("hr_leave_policy.pdf", "HR", ["all"], "Sick leave",
     "Sick leave and sickness absence: 10 days full pay. Bereavement leave 5 days."),
    ("salary_bands_2026.csv", "HR", ["hr", "admin"], "Salary bands",
     "Salary range grade G4 Software Engineer II £52,000 to £68,000 pay band bonus target. "
     "Salaries wages compensation remuneration for every grade."),
    ("benefits_overview_2026.pdf", "HR", ["all"], "Pension",
     "The company matches pension contribution up to 5% of salary. Health insurance benefits."),
    ("travel_expenses_policy.docx", "Finance", ["all"], "Hotels",
     "Maximum hotel cost per night in London is £180. Expenses claims and mileage 45p."),
    ("q3_2026_budget_summary.pdf", "Finance", ["finance", "admin"], "Budget",
     "Q3 budget versus actual spend by department. IT overspent. Salary costs and payroll."),
    ("employee_handbook.html", "General", ["all"], "Working hours",
     "Office anchor days are Tuesday and Thursday. Notice period after probation is 3 months. "
     "Ask HR about leave and pay."),
    ("office_locations_contacts.xlsx", "General", ["all"], "Key contacts",
     "Head of IT Daniel Reyes extension 4300. Head of HR contact. Dublin office address."),
    ("remote_access_vpn_guide.docx", "IT", ["all"], "VPN",
     "The VPN server address is vpn.northwind-demo.example. Install NorthConnect."),
    ("it_security_training.pptx", "IT", ["all"], "Passwords",
     "Passwords must be at least 14 characters. Report a stolen laptop within 1 hour."),
]  # fmt: skip
FORBIDDEN_FOR_STAFF = {"HR", "Finance"}


def settings(**kw) -> Settings:
    base = dict(_env_file=None, embedding_dense_dim=DIM, qdrant_collection="test_retrieval",
                rerank_min_score=0.3, retrieval_candidates=20, rerank_top_k=5)  # fmt: skip
    return Settings(**{**base, **kw})


def build_store(s: Settings) -> VectorStore:
    store = VectorStore(QdrantClient(":memory:"), s)
    store.ensure_collection()
    emb = FakeEmbedder()
    for i, (source, dept, roles, heading, text) in enumerate(CORPUS):
        doc_id = f"doc-{i}"
        payload = {"doc_id": doc_id, "source": source, "title": source, "department": dept,
                   "allowed_roles": roles, "heading_text": heading, "text": text,
                   "kind": "text", "doc_version": 1}  # fmt: skip
        point = ChunkPoint(point_id(doc_id, 1, 0), emb.embed([f"{heading} {text}"])[0], payload)
        store.replace_document(doc_id, [point])
    return store


def build_retriever(s: Settings, store: VectorStore, llm: FakeLLM | None = None,
                    redis: FakeRedis | None = None, cache: bool = True) -> Retriever:  # fmt: skip
    return Retriever(
        embedder=FakeEmbedder(),
        store=store,
        reranker=FakeReranker(),
        rewriter=QuestionRewriter(llm or FakeLLM(), s),
        cache=RetrievalCache(redis or FakeRedis(), s) if cache else None,
        settings=s,
    )
