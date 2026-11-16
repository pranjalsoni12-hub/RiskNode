"""Load the reference corpus into Qdrant Cloud's `reference_kb` collection, idempotently.

    .venv/bin/python -m ingestion.load_qdrant

Point IDs derive from chunk content, and a payload hash detects metadata changes, so a re-run
adds, updates and deletes only what changed. The payload records the embedding models, so a
model change re-uploads every point with new vectors. Run ingestion.build_corpus first.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from pathlib import Path

from qdrant_client import QdrantClient, models

from app.paths import VAR_DIR
from ingestion.embed import DENSE_DIM, DENSE_MODEL, SPARSE_MODEL

COLLECTION = "reference_kb"
CORPUS_DIR = VAR_DIR / "corpus"
_NAMESPACE = uuid.UUID("5b0f8a4e-3c1d-4f5e-9a7b-2d6c8e1f0a3b")
_INDEXED = ("source", "doc_type", "jurisdiction", "dimension_tags", "benchmark_categories")
_BATCH = 64


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, chunk_id))


def payload_for(chunk: dict, parent: dict) -> dict:
    payload = {
        "chunk_id": chunk["id"],
        "text": chunk["text"],
        "parent_id": parent["id"],
        "parent_text": parent["text"],
        "title": parent["title"],
        "pages": parent["pages"],
        "source": chunk["source"],
        "doc_type": chunk["doc_type"],
        "jurisdiction": chunk["jurisdiction"],
        "dimension_tags": chunk["dimension_tags"],
        "benchmark_categories": chunk["benchmark_categories"],
        "embedding": f"{DENSE_MODEL}+{SPARSE_MODEL}",
    }
    payload["payload_sha"] = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    return payload


def ensure_collection(client: QdrantClient) -> None:
    if client.collection_exists(COLLECTION):
        info = client.get_collection(COLLECTION)
        dense = info.config.params.vectors.get("dense") if isinstance(info.config.params.vectors, dict) else None
        sparse = (info.config.params.sparse_vectors or {}).get("bm25")
        if dense is None or dense.size != DENSE_DIM or sparse is None:
            raise RuntimeError(f"{COLLECTION} exists with an unexpected schema; refusing to modify it")
        return
    client.create_collection(
        COLLECTION,
        vectors_config={"dense": models.VectorParams(size=DENSE_DIM, distance=models.Distance.COSINE)},
        sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        on_disk_payload=True,
    )
    for field in _INDEXED:
        client.create_payload_index(COLLECTION, field, models.PayloadSchemaType.KEYWORD)


def remote_state(client: QdrantClient) -> dict[str, str]:
    """{point_id: payload_sha} for every point in the collection."""
    state, offset = {}, None
    while True:
        points, offset = client.scroll(
            COLLECTION, limit=1000, offset=offset, with_payload=["payload_sha"], with_vectors=False
        )
        state.update({str(p.id): (p.payload or {}).get("payload_sha") for p in points})
        if offset is None:
            return state


def sync(client: QdrantClient, chunks: list[dict], parents: dict[str, dict], vectors: dict[str, dict]) -> dict:
    ensure_collection(client)
    local = {point_id(c["id"]): c for c in chunks}
    payloads = {pid: payload_for(c, parents[c["parent_id"]]) for pid, c in local.items()}
    remote = remote_state(client)

    to_add = [pid for pid in local if pid not in remote]
    to_update = [pid for pid in local if pid in remote and remote[pid] != payloads[pid]["payload_sha"]]
    stale = [pid for pid in remote if pid not in local]

    # Updates are full upserts, so changed vectors (a new embedding model) are replaced too.
    to_write = to_add + to_update
    for start in range(0, len(to_write), _BATCH):
        batch = to_write[start : start + _BATCH]
        client.upsert(
            COLLECTION,
            points=[
                models.PointStruct(
                    id=pid,
                    vector={
                        "dense": vectors[local[pid]["id"]]["dense"],
                        "bm25": models.SparseVector(**vectors[local[pid]["id"]]["sparse"]),
                    },
                    payload=payloads[pid],
                )
                for pid in batch
            ],
            wait=True,
        )
    for start in range(0, len(stale), 1000):
        client.delete(COLLECTION, points_selector=models.PointIdsList(points=stale[start : start + 1000]), wait=True)

    count = client.count(COLLECTION, exact=True).count
    return {"added": len(to_add), "updated": len(to_update), "deleted": len(stale), "count": count, "expected": len(local)}


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def main() -> int:
    from spikes._common import load_env

    load_env()
    if not (os.environ.get("QDRANT_URL") and os.environ.get("QDRANT_API_KEY")):
        print("SKIP: set QDRANT_URL and QDRANT_API_KEY in RiskNode_Workspace/.env")
        return 2
    chunks = read_jsonl(CORPUS_DIR / "chunks.jsonl")
    parents = {p["id"]: p for p in read_jsonl(CORPUS_DIR / "parents.jsonl")}
    vectors = {v["id"]: v for v in read_jsonl(CORPUS_DIR / "vectors.jsonl")}
    client = QdrantClient(url=os.environ["QDRANT_URL"], api_key=os.environ["QDRANT_API_KEY"], timeout=60)
    result = sync(client, chunks, parents, vectors)
    print(json.dumps(result))
    return 0 if result["count"] == result["expected"] else 1


if __name__ == "__main__":
    sys.exit(main())
