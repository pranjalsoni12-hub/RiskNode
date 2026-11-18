"""Dense (bge-small-en-v1.5) and sparse (BM25) vectors for reference chunks, cached by chunk ID.

bge-small replaced all-MiniLM-L6-v2 in Phase 2: on the MAUD val split, weighted RRF with
bge-small reached macro Recall@10 0.662 against 0.627 with MiniLM and 0.622 for BM25 alone.
Both use the same uncased BERT vocabulary, so chunk token counts are unchanged.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path

DENSE_MODEL = "BAAI/bge-small-en-v1.5"
SPARSE_MODEL = "Qdrant/bm25"
DENSE_DIM = 384


def link_baked_models() -> None:
    """Mirror the image's read-only models (FASTEMBED_MODELS) into FASTEMBED_CACHE_PATH as symlinks.

    On Cloud Run only /tmp is writable, so the cache lives there; directories are real (fastembed
    and the Hub may write beside the models) and files point back at the baked copy, so nothing is
    copied into /tmp, which Cloud Run counts as memory. A no-op unless both variables are set.
    """
    baked, cache = os.environ.get("FASTEMBED_MODELS"), os.environ.get("FASTEMBED_CACHE_PATH")
    if not baked or not cache:
        return
    baked_root, cache_root = Path(baked), Path(cache)
    for src in sorted(baked_root.rglob("*")):
        dst = cache_root / src.relative_to(baked_root)
        if src.is_dir() and not src.is_symlink():
            dst.mkdir(parents=True, exist_ok=True)
        elif not dst.is_symlink() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src)


def token_counter() -> Callable[[str], int]:
    """Count dense-model tokens (with [CLS]/[SEP], no truncation or padding)."""
    from fastembed import TextEmbedding

    tokenizer = TextEmbedding(DENSE_MODEL).model.tokenizer
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return lambda text: len(tokenizer.encode(text).ids)


def embed_chunks(chunks: Sequence[dict], cache_path: Path) -> dict[str, dict]:
    """Return {chunk_id: {"dense": [...], "sparse": {"indices", "values"}}}, embedding only new chunks."""
    meta = {"dense_model": DENSE_MODEL, "sparse_model": SPARSE_MODEL}
    cache: dict[str, dict] = {}
    meta_path = cache_path.with_suffix(".meta.json")
    if cache_path.exists() and meta_path.exists() and json.loads(meta_path.read_text()) == meta:
        with cache_path.open(encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                cache[row["id"]] = {"dense": row["dense"], "sparse": row["sparse"]}

    missing = [c for c in chunks if c["id"] not in cache]
    if missing:
        from fastembed import SparseTextEmbedding, TextEmbedding

        texts = [c["text"] for c in missing]
        dense = TextEmbedding(DENSE_MODEL).embed(texts, batch_size=64)
        sparse = SparseTextEmbedding(SPARSE_MODEL).embed(texts, batch_size=64)
        for chunk, d, s in zip(missing, dense, sparse):
            cache[chunk["id"]] = {
                "dense": [round(float(x), 6) for x in d],
                "sparse": {"indices": s.indices.tolist(), "values": [round(float(v), 6) for v in s.values]},
            }

    wanted = {c["id"] for c in chunks}
    cache = {k: v for k, v in cache.items() if k in wanted}
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with cache_path.open("w", encoding="utf-8") as f:
        for chunk_id in sorted(cache):
            f.write(json.dumps({"id": chunk_id, **cache[chunk_id]}) + "\n")
    meta_path.write_text(json.dumps(meta))
    return cache
