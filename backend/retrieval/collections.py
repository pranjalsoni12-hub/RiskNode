"""The multitenant `matter_chunks` collection: vectors and opaque IDs only, never text.

Chunk text stays in SQLite (system.md rule on contract wording in Qdrant Cloud). Every write
goes through `check_payload`, and `audit_no_text` scans the live collection for the exit check.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence

from qdrant_client import QdrantClient, models

from ingestion.embed import DENSE_DIM
from retrieval.encoder import Vectors

MATTER_COLLECTION = "matter_chunks"
PAYLOAD_KEYS = frozenset({"matter_id", "document_id", "chunk_id"})
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_NAMESPACE = uuid.UUID("9d3c6f2a-1b4e-4c8d-8f7a-6e5d4c3b2a19")
_BATCH = 64
_FACET_LIMIT = 100_000


class PayloadError(ValueError):
    pass


def point_id(matter_id: str, chunk_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"{matter_id}/{chunk_id}"))


def check_payload(payload: dict) -> dict:
    """Reject anything but the three opaque IDs, so no text can reach Qdrant Cloud."""
    extra = set(payload) - PAYLOAD_KEYS
    missing = PAYLOAD_KEYS - set(payload)
    if extra or missing:
        raise PayloadError(f"matter_chunks payload must be exactly {sorted(PAYLOAD_KEYS)}; extra={sorted(extra)} missing={sorted(missing)}")
    for key, value in payload.items():
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise PayloadError(f"matter_chunks payload {key!r} must be an opaque ID (1-64 of [A-Za-z0-9_.:-])")
    return payload


def tenant_filter(matter_id: str, document_id: str | None = None,
                  document_ids: Sequence[str] | None = None) -> models.Filter:
    must = [models.FieldCondition(key="matter_id", match=models.MatchValue(value=matter_id))]
    if document_id is not None:
        must.append(models.FieldCondition(key="document_id", match=models.MatchValue(value=document_id)))
    if document_ids is not None:
        must.append(models.FieldCondition(key="document_id", match=models.MatchAny(any=list(document_ids))))
    return models.Filter(must=must)


def ensure_matter_collection(client: QdrantClient) -> None:
    if client.collection_exists(MATTER_COLLECTION):
        info = client.get_collection(MATTER_COLLECTION)
        vectors = info.config.params.vectors
        dense = vectors.get("dense") if isinstance(vectors, dict) else None
        sparse = (info.config.params.sparse_vectors or {}).get("bm25")
        if dense is None or dense.size != DENSE_DIM or sparse is None:
            raise RuntimeError(f"{MATTER_COLLECTION} exists with an unexpected schema; refusing to modify it")
        return
    client.create_collection(
        MATTER_COLLECTION,
        vectors_config={"dense": models.VectorParams(size=DENSE_DIM, distance=models.Distance.COSINE)},
        sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        # Every query is filtered to one matter: build per-tenant HNSW graphs, no global graph.
        hnsw_config=models.HnswConfigDiff(m=0, payload_m=16),
    )
    client.create_payload_index(
        MATTER_COLLECTION, "matter_id", models.KeywordIndexParams(type=models.KeywordIndexType.KEYWORD, is_tenant=True)
    )
    client.create_payload_index(MATTER_COLLECTION, "document_id", models.PayloadSchemaType.KEYWORD)


def upsert_chunks(
    client: QdrantClient, matter_id: str, document_id: str, chunk_ids: Sequence[str], vectors: Sequence[Vectors]
) -> int:
    if len(chunk_ids) != len(vectors):
        raise ValueError("chunk_ids and vectors differ in length")
    points = [
        models.PointStruct(
            id=point_id(matter_id, cid),
            vector={"dense": v.dense, "bm25": v.sparse},
            payload=check_payload({"matter_id": matter_id, "document_id": document_id, "chunk_id": cid}),
        )
        for cid, v in zip(chunk_ids, vectors)
    ]
    for start in range(0, len(points), _BATCH):
        client.upsert(MATTER_COLLECTION, points=points[start : start + _BATCH], wait=True)
    return len(points)


def delete_points(client: QdrantClient, matter_id: str, document_id: str | None = None) -> None:
    client.delete(
        MATTER_COLLECTION, points_selector=models.FilterSelector(filter=tenant_filter(matter_id, document_id)), wait=True
    )


def count_points(client: QdrantClient, matter_id: str | None = None) -> int:
    count_filter = tenant_filter(matter_id) if matter_id is not None else None
    return client.count(MATTER_COLLECTION, count_filter=count_filter, exact=True).count


def indexed_matters(client: QdrantClient) -> set[str]:
    hits = client.facet(MATTER_COLLECTION, "matter_id", limit=_FACET_LIMIT, exact=True).hits
    if len(hits) >= _FACET_LIMIT:
        raise RuntimeError("too many matters for one facet call; page the orphan sweep")
    # The server can list a value with count 0 for a while after its points are deleted.
    return {str(h.value) for h in hits if h.count > 0}


def audit_no_text(client: QdrantClient) -> list[str]:
    """Scan every point; return one problem per offending point (empty means clean)."""
    problems, offset = [], None
    while True:
        points, offset = client.scroll(MATTER_COLLECTION, limit=1000, offset=offset, with_payload=True, with_vectors=False)
        for p in points:
            try:
                check_payload(dict(p.payload or {}))
            except PayloadError as exc:
                problems.append(f"{p.id}: {exc}")
        if offset is None:
            return problems
