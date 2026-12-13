"""Qdrant storage for chunks: named `dense` + `sparse` vectors and a metadata payload.

Re-indexing is safe to repeat: point ids are derived from (document, version, chunk number),
so indexing the same version again overwrites the same points, and any of the document's
points that are not part of the new set (older versions, or chunks that no longer exist)
are deleted afterwards. The new chunks are written before the old ones are removed, so the
document never disappears from search in between.
"""

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdrant_client import QdrantClient, models

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.retrieval.embedder import Embedding

if TYPE_CHECKING:
    from app.core.access import AccessScope

log = get_logger(__name__)
_POINT_NAMESPACE = uuid.UUID("5b0f6a52-9d7e-4c1e-8f4b-2f1d6c0a9e11")
KEYWORD_INDEXES = ("doc_id", "department", "allowed_roles", "kind", "owner_id")
INTEGER_INDEXES = ("doc_version",)
EVERYONE_ROLE = "all"


def point_id(doc_id: str, doc_version: int, chunk_index: int) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"{doc_id}:{doc_version}:{chunk_index}"))


@dataclass
class ChunkPoint:
    id: str
    embedding: Embedding
    payload: dict


@dataclass
class SearchHit:
    id: str
    score: float
    payload: dict


def make_client(settings: Settings | None = None) -> QdrantClient:
    s = settings or get_settings()
    return QdrantClient(url=s.qdrant_url, timeout=s.qdrant_timeout_seconds)


class VectorStore:
    def __init__(self, client: QdrantClient | None = None, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.client = client or make_client(self.settings)
        self.collection = self.settings.qdrant_collection
        self.dense = self.settings.qdrant_dense_vector
        self.sparse = self.settings.qdrant_sparse_vector

    # ---------- collection ----------

    def ensure_collection(self) -> bool:
        """Create the collection and payload indexes if missing. Returns True if created."""
        s = self.settings
        if self.client.collection_exists(self.collection):
            info = self.client.get_collection(self.collection)
            vectors = info.config.params.vectors
            size = vectors[self.dense].size if isinstance(vectors, dict) else None
            if size != s.embedding_dense_dim:
                raise RuntimeError(
                    f"Qdrant collection '{self.collection}' has dense size {size}, expected "
                    f"{s.embedding_dense_dim}. Delete it and re-index."
                )
            self._add_missing_indexes(set((info.payload_schema or {}).keys()))
            return False
        self.client.create_collection(
            self.collection,
            vectors_config={
                self.dense: models.VectorParams(
                    size=s.embedding_dense_dim, distance=models.Distance.COSINE
                )
            },
            sparse_vectors_config={self.sparse: models.SparseVectorParams()},
        )
        self._add_missing_indexes(set())
        log.info("qdrant_collection_created", collection=self.collection)
        return True

    def _add_missing_indexes(self, existing: set[str]) -> None:
        """Payload indexes; ones added in later steps (e.g. owner_id) are created on old
        collections too."""
        wanted = [(n, models.PayloadSchemaType.KEYWORD) for n in KEYWORD_INDEXES]
        wanted += [(n, models.PayloadSchemaType.INTEGER) for n in INTEGER_INDEXES]
        for name, kind in wanted:
            if name not in existing:
                self.client.create_payload_index(self.collection, name, kind)
                if existing:
                    log.info("qdrant_payload_index_added", field=name)

    # ---------- writing ----------

    def _point(self, p: ChunkPoint) -> models.PointStruct:
        sparse = p.embedding.sparse
        indices = sorted(sparse)
        return models.PointStruct(
            id=p.id,
            vector={
                self.dense: p.embedding.dense,
                self.sparse: models.SparseVector(
                    indices=indices, values=[sparse[i] for i in indices]
                ),
            },
            payload=p.payload,
        )

    def _doc_filter(self, doc_id: str) -> models.Filter:
        return models.Filter(
            must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))]
        )

    def point_ids(self, doc_id: str | None = None) -> set[str]:
        ids: set[str] = set()
        offset = None
        while True:
            points, offset = self.client.scroll(
                self.collection,
                scroll_filter=self._doc_filter(doc_id) if doc_id else None,
                limit=256,
                offset=offset,
                with_payload=False,
                with_vectors=False,
            )
            ids.update(str(p.id) for p in points)
            if offset is None:
                return ids

    def replace_document(self, doc_id: str, points: list[ChunkPoint]) -> int:
        """Write the document's chunks, then delete any of its other points. Returns # deleted."""
        batch = max(1, self.settings.qdrant_upsert_batch)
        for start in range(0, len(points), batch):
            self.client.upsert(
                self.collection,
                points=[self._point(p) for p in points[start : start + batch]],
                wait=True,
            )
        stale = self.point_ids(doc_id) - {p.id for p in points}
        if stale:
            self.client.delete(
                self.collection,
                points_selector=models.PointIdsList(points=list(stale)),
                wait=True,
            )
        return len(stale)

    def delete_document(self, doc_id: str) -> None:
        self.client.delete(
            self.collection,
            points_selector=models.FilterSelector(filter=self._doc_filter(doc_id)),
            wait=True,
        )

    def doc_ids(self) -> set[str]:
        """Every doc_id that has points in the collection."""
        found: set[str] = set()
        offset = None
        while True:
            points, offset = self.client.scroll(
                self.collection, limit=256, offset=offset, with_payload=["doc_id"],
                with_vectors=False,
            )  # fmt: skip
            found.update(str(p.payload["doc_id"]) for p in points if p.payload)
            if offset is None:
                return found

    def delete_except(self, keep: set[str]) -> list[str]:
        """Remove the points of every document not in `keep`. Returns the removed doc ids."""
        removed = sorted(self.doc_ids() - keep)
        for doc_id in removed:
            self.delete_document(doc_id)
        return removed

    def count(self, doc_id: str | None = None) -> int:
        return self.client.count(
            self.collection,
            count_filter=self._doc_filter(doc_id) if doc_id else None,
            exact=True,
        ).count

    # ---------- searching ----------

    def hybrid_search(
        self,
        query: Embedding,
        limit: int | None = None,
        roles: list[str] | None = None,
        scope: "AccessScope | None" = None,
    ) -> list[SearchHit]:
        """Dense + sparse search fused with Reciprocal Rank Fusion.

        `scope` (a user's access groups) is the normal way to search: the filter goes inside
        both the dense and the sparse search. `roles` is a role-only preview for `make search
        ROLE=…`. With neither, everything is searched (admin preview only).
        """
        s = self.settings
        limit = limit or s.search_top_k
        flt = None
        if scope is not None:
            flt = scope.qdrant_filter(s)
        elif roles is not None:
            allowed = sorted({*(r.lower() for r in roles), EVERYONE_ROLE})
            role_match = models.FieldCondition(
                key="allowed_roles", match=models.MatchAny(any=allowed)
            )
            flt = models.Filter(must=[role_match])
        indices = sorted(query.sparse)
        prefetch_limit = max(s.search_prefetch_limit, limit)
        result = self.client.query_points(
            self.collection,
            prefetch=[
                models.Prefetch(
                    query=query.dense, using=self.dense, limit=prefetch_limit, filter=flt
                ),
                models.Prefetch(
                    query=models.SparseVector(
                        indices=indices, values=[query.sparse[i] for i in indices]
                    ),
                    using=self.sparse,
                    limit=prefetch_limit,
                    filter=flt,
                ),
            ],  # fmt: skip
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=limit,
            with_payload=True,
        )
        return [
            SearchHit(id=str(p.id), score=p.score, payload=p.payload or {}) for p in result.points
        ]
