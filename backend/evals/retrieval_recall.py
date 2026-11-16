"""Retrieval Recall@K against MAUD clause spans: BM25 vs dense vs RRF (Phase 2 exit check).

    .venv/bin/python -m evals.retrieval_recall --split val            # in-memory Qdrant
    .venv/bin/python -m evals.retrieval_recall --split gate --cloud   # Qdrant Cloud, matter_chunks

Each MAUD contract in the split is indexed as its own matter through the production path
(chunk_document, the payload guard, the tenant filter). Gold units are the unique aligned spans
per (contract, dimension). A unit is recalled at K when the top-K child chunks cover at least
min(50% of the span, 250 characters) of it. No LLM calls.

On --cloud the eval matters are written to matter_chunks, the collection is audited for text,
and the eval points are deleted by tenant filter afterwards.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.paths import VAR_DIR
from datasets.build_maud import maud_dir
from datasets.lock import FROZEN_DIR
from ingestion.chunk import content_id
from ingestion.embed import embed_chunks, token_counter
from retrieval import collections as mc
from retrieval.chunk_document import DocChunk, chunk_document
from retrieval.encoder import Encoder, Vectors
from retrieval.hybrid import MODES, search
from retrieval.queries import DIMENSION_QUERIES

KS = (5, 10, 20)
EXIT_K = 10
MIN_COVER_FRACTION = 0.5
MIN_COVER_CHARS = 250
OUT_DIR = VAR_DIR / "retrieval_eval"


def covered_chars(span: Sequence[int], ranges: Sequence[tuple[int, int]]) -> int:
    start, end = span
    pieces = sorted((max(a, start), min(b, end)) for a, b in ranges if a < end and b > start)
    total, reach = 0, start
    for a, b in pieces:
        a = max(a, reach)
        if b > a:
            total += b - a
            reach = b
    return total


def is_recalled(span: Sequence[int], ranges: Sequence[tuple[int, int]]) -> bool:
    need = min(MIN_COVER_FRACTION * (span[1] - span[0]), MIN_COVER_CHARS)
    return covered_chars(span, ranges) >= need


def gold_units(rows: Sequence[dict]) -> dict[tuple[str, str], set[tuple[int, int]]]:
    gold: dict[tuple[str, str], set[tuple[int, int]]] = defaultdict(set)
    for r in rows:
        if r["alignment"] == "none" or not r["dimension"]:
            continue
        for start, end in r["spans"]:
            gold[(r["contract"], r["dimension"])].add((start, end))
    return gold


def recall_table(hits: dict[tuple[str, str, str], list[tuple[int, int]]], gold) -> dict:
    """hits[(contract, dimension, mode)] = ranked child ranges. Returns micro recall per dimension and macro."""
    found: dict = defaultdict(lambda: defaultdict(int))
    totals: dict = defaultdict(int)
    for (contract, dimension), spans in gold.items():
        totals[dimension] += len(spans)
        for mode in MODES:
            ranked = hits[(contract, dimension, mode)]
            for k in KS:
                found[(dimension, mode)][k] += sum(is_recalled(s, ranked[:k]) for s in spans)
    table = {"per_dimension": {}, "macro": {}, "gold_units": dict(totals)}
    for dimension in sorted(totals):
        table["per_dimension"][dimension] = {
            mode: {f"R@{k}": round(found[(dimension, mode)][k] / totals[dimension], 4) for k in KS} for mode in MODES
        }
    for mode in MODES:
        table["macro"][mode] = {
            f"R@{k}": round(sum(table["per_dimension"][d][mode][f"R@{k}"] for d in totals) / len(totals), 4) for k in KS
        }
    return table


def exit_check(table: dict) -> dict:
    key = f"R@{EXIT_K}"
    rrf = table["macro"]["rrf"][key]
    best_single = max(table["macro"]["dense"][key], table["macro"]["bm25"][key])
    return {"metric": f"macro {key}", "rrf": rrf, "best_single": best_single, "passed": rrf >= best_single}


def load_rows(split: str) -> list[dict]:
    path = FROZEN_DIR / f"{split}.jsonl" if split in ("gate", "sealed") else VAR_DIR / "datasets" / f"{split}.jsonl"
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def write_report(report: dict, *, cloud: bool) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"report_{report['split']}{'_cloud' if cloud else ''}.json"
    out.write_text(json.dumps(report, indent=2))
    return out


def _delete_with_retry(client: QdrantClient, matter_ids: set[str], attempts: int = 6) -> None:
    """Delete eval matters, retrying transient network failures (backoff 2, 4, ... 32 s)."""
    for matter_id in sorted(matter_ids):
        for attempt in range(attempts):
            try:
                mc.delete_points(client, matter_id)
                break
            except (ResponseHandlingException, UnexpectedResponse):
                if attempt == attempts - 1:
                    raise
                time.sleep(2 ** (attempt + 1))


def run(split: str, client: QdrantClient, *, cloud: bool) -> dict:
    rows = load_rows(split)
    gold = gold_units(rows)
    contracts = sorted({c for c, _ in gold})
    count_tokens = token_counter()

    texts: dict[str, str] = {}
    chunks: dict[str, list[DocChunk]] = {}
    for name in contracts:
        texts[name] = (maud_dir() / "contracts" / f"{name}.txt").read_text(encoding="utf-8")
        chunks[name] = chunk_document(name, texts[name], count_tokens)

    # Embed by content hash, cached across runs (identical boilerplate embeds once).
    by_hash = {}
    for name in contracts:
        for c in chunks[name]:
            text = texts[name][c.start : c.end]
            by_hash.setdefault(content_id(text), text)
    cache = embed_chunks([{"id": h, "text": t} for h, t in by_hash.items()], OUT_DIR / f"vectors_{split}.jsonl")

    def vectors_for(name: str) -> list[Vectors]:
        from qdrant_client import models

        out = []
        for c in chunks[name]:
            v = cache[content_id(texts[name][c.start : c.end])]
            out.append(Vectors(v["dense"], models.SparseVector(**v["sparse"])))
        return out

    matters = {name: f"eval-{split}-{name.replace('_', '-')}" for name in contracts}
    mc.ensure_matter_collection(client)
    _delete_with_retry(client, {m for m in mc.indexed_matters(client) if m.startswith(f"eval-{split}-")})
    try:
        for name in contracts:
            mc.upsert_chunks(client, matters[name], name, [c.id for c in chunks[name]], vectors_for(name))

        encoder = Encoder()
        queries = {d: [encoder.query(q) for q in qs] for d, qs in DIMENSION_QUERIES.items()}
        ranges = {name: {c.id: (c.start, c.end) for c in chunks[name]} for name in contracts}
        hits: dict = {}
        depth = max(KS)
        for (name, dimension) in gold:
            for mode in MODES:
                points = search(
                    client, mc.MATTER_COLLECTION, queries[dimension], limit=depth, mode=mode,
                    query_filter=mc.tenant_filter(matters[name]), with_payload=["matter_id", "chunk_id"],
                )
                if any(p.payload["matter_id"] != matters[name] for p in points):
                    raise AssertionError("tenant filter leaked another matter's chunks")
                hits[(name, dimension, mode)] = [ranges[name][p.payload["chunk_id"]] for p in points]

        report = {
            "split": split,
            "backend": "qdrant-cloud" if cloud else "qdrant-local",
            "contracts": len(contracts),
            "chunks": sum(len(v) for v in chunks.values()),
            "max_chunk_tokens": max(count_tokens(texts[n][c.start : c.end]) for n in contracts for c in chunks[n]),
            "recall": recall_table(hits, gold),
        }
        report["exit_check"] = exit_check(report["recall"])
        if cloud:
            report["text_audit_problems"] = mc.audit_no_text(client)
        write_report(report, cloud=cloud)  # before cleanup, so a failed delete can't lose results
    finally:
        _delete_with_retry(client, set(matters.values()))
    if cloud:
        report["eval_points_left"] = sum(mc.count_points(client, m) for m in matters.values())
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", default="val", choices=("val", "gate", "sealed", "train"))
    parser.add_argument("--cloud", action="store_true", help="use Qdrant Cloud matter_chunks instead of in-memory Qdrant")
    args = parser.parse_args()

    if args.cloud:
        from spikes._common import load_env, require

        load_env()
        require("QDRANT_URL", "QDRANT_API_KEY")
        client = QdrantClient(url=os.environ["QDRANT_URL"], api_key=os.environ["QDRANT_API_KEY"], timeout=120)
    else:
        client = QdrantClient(":memory:")

    report = run(args.split, client, cloud=args.cloud)
    out = write_report(report, cloud=args.cloud)

    print(f"{report['split']} split, {report['backend']}: {report['contracts']} contracts, {report['chunks']} chunks")
    print(f"{'dimension':34} {'gold':>5}  " + "  ".join(f"{m:>18}" for m in MODES))
    recall = report["recall"]
    for dimension, row in recall["per_dimension"].items():
        cells = "  ".join(f"{row[m]['R@5']:.2f}/{row[m]['R@10']:.2f}/{row[m]['R@20']:.2f}".rjust(18) for m in MODES)
        print(f"{dimension:34} {recall['gold_units'][dimension]:>5}  {cells}")
    cells = "  ".join(f"{recall['macro'][m]['R@5']:.2f}/{recall['macro'][m]['R@10']:.2f}/{recall['macro'][m]['R@20']:.2f}".rjust(18) for m in MODES)
    print(f"{'macro (R@5/R@10/R@20)':34} {'':>5}  {cells}")
    check = report["exit_check"]
    print(f"exit check {check['metric']}: rrf {check['rrf']:.4f} vs best single {check['best_single']:.4f} -> {'PASS' if check['passed'] else 'FAIL'}")
    ok = check["passed"]
    if args.cloud:
        print(f"text audit: {len(report['text_audit_problems'])} problem(s); eval points left after cleanup: {report['eval_points_left']}")
        ok = ok and not report["text_audit_problems"] and report["eval_points_left"] == 0
    print(f"report: {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
