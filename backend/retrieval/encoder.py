"""Dense (bge-small-en-v1.5) and sparse (BM25) encoders shared by indexing and querying."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

from qdrant_client import models

from ingestion.embed import DENSE_MODEL, SPARSE_MODEL


@dataclass(frozen=True)
class Vectors:
    dense: list[float]
    sparse: models.SparseVector


class Encoder:
    """Loads fastembed models on first use. BM25 queries use query_embed (no length normalization)."""

    @cached_property
    def _dense(self):
        from fastembed import TextEmbedding

        return TextEmbedding(DENSE_MODEL)

    @cached_property
    def _sparse(self):
        from fastembed import SparseTextEmbedding

        return SparseTextEmbedding(SPARSE_MODEL)

    def documents(self, texts: Sequence[str]) -> list[Vectors]:
        dense = self._dense.embed(list(texts), batch_size=64)
        sparse = self._sparse.embed(list(texts), batch_size=64)
        return [Vectors([float(x) for x in d], _sparse(s)) for d, s in zip(dense, sparse)]

    def query(self, text: str) -> Vectors:
        [dense] = list(self._dense.query_embed(text))
        [sparse] = list(self._sparse.query_embed(text))
        return Vectors([float(x) for x in dense], _sparse(sparse))


def _sparse(embedding) -> models.SparseVector:
    return models.SparseVector(indices=embedding.indices.tolist(), values=[float(v) for v in embedding.values])
