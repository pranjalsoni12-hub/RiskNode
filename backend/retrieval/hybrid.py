"""Hybrid search: dense and BM25 prefetches fused server-side with Reciprocal Rank Fusion.

A dimension is retrieved with several focused sub-queries. `mode` selects which retrievers
take part, so the single-retriever baselines use exactly the same queries and fusion:

* "rrf":   a dense and a BM25 prefetch per sub-query, all fused with weighted RRF (k = 60)
* "dense": the dense prefetches only (fused with RRF when there is more than one sub-query)
* "bm25":  the BM25 prefetches only (likewise)
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from qdrant_client import QdrantClient, models

from retrieval.encoder import Vectors

RRF_K = 60
PREFETCH_LIMIT = 50
# Weight of each dense prefetch relative to BM25 in weighted RRF. Chosen on the MAUD val split
# (macro R@10: 0.623 at 1.0, 0.640 at 0.5, 0.662 at 0.25; BM25 alone 0.622), never on gate.
DENSE_WEIGHT = 0.25
Mode = Literal["rrf", "dense", "bm25"]
MODES: tuple[Mode, ...] = ("rrf", "dense", "bm25")


def search(
    client: QdrantClient,
    collection: str,
    queries: Sequence[Vectors],
    *,
    limit: int,
    mode: Mode = "rrf",
    query_filter: models.Filter | None = None,
    prefetch_limit: int = PREFETCH_LIMIT,
    dense_weight: float = DENSE_WEIGHT,
    with_payload: bool | Sequence[str] = True,
) -> list[models.ScoredPoint]:
    if not queries:
        raise ValueError("search needs at least one query")
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    legs = []
    for q in queries:
        if mode in ("rrf", "dense"):
            legs.append(("dense", q.dense))
        if mode in ("rrf", "bm25"):
            legs.append(("bm25", q.sparse))

    if len(legs) == 1:
        using, vector = legs[0]
        response = client.query_points(
            collection, query=vector, using=using, query_filter=query_filter, limit=limit, with_payload=with_payload
        )
        return response.points

    depth = max(prefetch_limit, limit)
    prefetch = [models.Prefetch(query=vector, using=using, filter=query_filter, limit=depth) for using, vector in legs]
    response = client.query_points(
        collection,
        prefetch=prefetch,
        query=models.RrfQuery(rrf=models.Rrf(k=RRF_K, weights=[dense_weight if using == "dense" else 1.0 for using, _ in legs])),
        query_filter=query_filter,
        limit=limit,
        with_payload=with_payload,
    )
    return response.points
