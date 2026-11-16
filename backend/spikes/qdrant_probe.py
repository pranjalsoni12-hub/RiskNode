"""Spike: Qdrant Cloud hybrid search (dense + BM25 sparse with IDF) fused server-side with RRF.

    pip install fastembed      # optional: real MiniLM + BM25 vectors instead of toy ones
    python3 -m spikes.qdrant_probe

Creates a throwaway collection, checks matter_id tenancy filtering, FusionQuery(RRF), the
RrfQuery(k=60) form (needs Qdrant >= 1.17), delete-by-filter, then drops the collection.
"""

import hashlib
import importlib.util
import os
import uuid

from qdrant_client import QdrantClient, models

from spikes._common import load_env, require

DOCS = [
    ("m1", "Company Material Adverse Effect excludes changes in general economic conditions."),
    ("m1", "Seller shall indemnify Buyer for Losses exceeding the Basket of $500,000."),
    ("m1", "Until Closing, the Company shall conduct its business in the ordinary course."),
    ("m2", "Material Adverse Effect carve-outs include pandemics and changes in law."),
]
QUERY = "material adverse effect carve-outs"


def toy_vectors(texts):
    """Deterministic stand-ins so the query plumbing can be tested without fastembed."""
    dense, sparse = [], []
    for text in texts:
        digest = hashlib.sha256(text.encode()).digest()
        dense.append([b / 255 for b in digest[:8]])
        counts = {}
        for word in text.lower().split():
            index = int(hashlib.md5(word.encode()).hexdigest()[:6], 16)
            counts[index] = counts.get(index, 0) + 1.0
        sparse.append(models.SparseVector(indices=list(counts), values=list(counts.values())))
    return dense, sparse, 8


def real_vectors(texts):
    from fastembed import SparseTextEmbedding, TextEmbedding

    dense_model = TextEmbedding("sentence-transformers/all-MiniLM-L6-v2")
    sparse_model = SparseTextEmbedding("Qdrant/bm25")
    dense = [list(map(float, v)) for v in dense_model.embed(texts)]
    sparse = [models.SparseVector(indices=s.indices.tolist(), values=s.values.tolist()) for s in sparse_model.embed(texts)]
    return dense, sparse, len(dense[0])


def main() -> None:
    load_env()
    require("QDRANT_URL", "QDRANT_API_KEY")
    use_real = importlib.util.find_spec("fastembed") is not None
    print(f"vectors: {'fastembed MiniLM + Qdrant/bm25' if use_real else 'toy (pip install fastembed for real ones)'}")

    texts = [text for _, text in DOCS] + [QUERY]
    dense, sparse, size = (real_vectors if use_real else toy_vectors)(texts)
    query_dense, query_sparse = dense.pop(), sparse.pop()

    client = QdrantClient(url=os.environ["QDRANT_URL"], api_key=os.environ["QDRANT_API_KEY"], timeout=30)
    name = f"risknode_spike_{uuid.uuid4().hex[:8]}"
    client.create_collection(
        name,
        vectors_config={"dense": models.VectorParams(size=size, distance=models.Distance.COSINE)},
        sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
    )
    try:
        client.create_payload_index(name, "matter_id", models.PayloadSchemaType.KEYWORD)
        client.upsert(
            name,
            points=[
                models.PointStruct(id=i, vector={"dense": d, "bm25": s}, payload={"matter_id": matter, "chunk_id": f"c{i}"})
                for i, ((matter, _), d, s) in enumerate(zip(DOCS, dense, sparse))
            ],
            wait=True,
        )
        tenant = models.Filter(must=[models.FieldCondition(key="matter_id", match=models.MatchValue(value="m1"))])
        prefetch = [
            models.Prefetch(query=query_dense, using="dense", filter=tenant, limit=10),
            models.Prefetch(query=query_sparse, using="bm25", filter=tenant, limit=10),
        ]

        fused = client.query_points(name, prefetch=prefetch, query=models.FusionQuery(fusion=models.Fusion.RRF), limit=3)
        print("FusionQuery(RRF):", [(p.payload["chunk_id"], round(p.score, 4)) for p in fused.points])
        assert all(p.payload["matter_id"] == "m1" for p in fused.points), "tenant filter leaked another matter"

        try:
            tuned = client.query_points(name, prefetch=prefetch, query=models.RrfQuery(rrf=models.Rrf(k=60)), limit=3)
            print("RrfQuery(k=60):  ", [(p.payload["chunk_id"], round(p.score, 4)) for p in tuned.points])
        except Exception as exc:
            print(f"RrfQuery(k=60) unsupported on this server (use FusionQuery defaults): {exc}")

        client.delete(name, points_selector=models.FilterSelector(filter=tenant), wait=True)
        remaining = client.count(name, exact=True).count
        print(f"delete-by-filter left {remaining} point(s) (expected 1, from matter m2)")
    finally:
        client.delete_collection(name)
        print(f"dropped {name}")


if __name__ == "__main__":
    main()
