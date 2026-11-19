"""End-to-end extraction F1 against MAUD deal-point answers (architecture.md section 9).

    caffeinate -i .venv/bin/python -m evals.extraction_f1 --split val [--contracts 5]

Span recall is capped by how many clauses a contract has; this measures what matters instead.
Each contract is indexed as its own matter (in-memory Qdrant, cached vectors), then the real
pipeline (retrieval -> provider-aware packing -> StrictExtract(ExtractFacts)) runs per
(contract, dimension) on the certified model, pinned with no fallback. AssessRisk is skipped:
it doesn't change the answers.

Gold: single-choice questions give {answer}; multi-label questions give the options with label 1.
Only questions with MAUD gold for the contract are scored, so false positives on absent clauses
are not counted here (the clause-absent probe set covers those). Results are cached per
(contract, dimension), so a quota stop or a sleeping machine resumes without repeating calls.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import dspy
from qdrant_client import QdrantClient, models

from app.llm import build_pinned_lm
from app.paths import VAR_DIR
from datasets.build_maud import maud_dir
from datasets.build_question_catalog import gold_answers, load_catalog
from db import connect
from evals.retrieval_recall import load_rows
from ingestion.chunk import content_id
from ingestion.embed import embed_chunks, token_counter
from rag.pipeline import MatterContext, RiskPipeline
from retrieval import collections as mc
from retrieval.chunk_document import chunk_document
from retrieval.encoder import Encoder, Vectors
from retrieval.matter_index import search_matter

OUT_DIR = VAR_DIR / "extraction_eval"


def score(gold: dict, predicted: dict, dim_of: dict) -> dict:
    """gold/predicted: {(contract, qid): set(options)}. Micro P/R/F1 per dimension, macro F1."""
    counts = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0, "questions": 0, "exact": 0})
    for key, opts in gold.items():
        c = counts[dim_of[key[1]]]
        pred = predicted.get(key, set())
        c["tp"] += len(pred & opts)
        c["fp"] += len(pred - opts)
        c["fn"] += len(opts - pred)
        c["questions"] += 1
        c["exact"] += pred == opts
    table = {}
    for dim, c in sorted(counts.items()):
        p = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else 0.0
        r = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else 0.0
        f1 = 2 * p * r / (p + r) if p + r else 0.0
        table[dim] = {**c, "precision": round(p, 4), "recall": round(r, 4), "f1": round(f1, 4),
                      "exact_match": round(c["exact"] / c["questions"], 4)}
    macro = round(sum(t["f1"] for t in table.values()) / len(table), 4) if table else 0.0
    return {"per_dimension": table, "macro_f1": macro}


def index_contract(conn, client, name: str, text: str, chunks, vectors) -> str:
    matter_id = f"f1-{name.replace('_', '-')}"
    with conn:
        conn.execute("INSERT OR IGNORE INTO matters (id, name, created_at) VALUES (?, ?, ?)", (matter_id, name, time.time()))
        conn.execute(
            "INSERT OR IGNORE INTO documents (id, matter_id, filename, data_class, sha256, text, created_at)"
            " VALUES (?, ?, ?, 'public', '', ?, ?)", (name, matter_id, f"{name}.txt", text, time.time()))
        conn.executemany(
            "INSERT OR IGNORE INTO chunks (id, matter_id, document_id, position, start, end, parent_start, parent_end)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(c.id, matter_id, name, c.position, c.start, c.end, c.parent_start, c.parent_end) for c in chunks])
    mc.upsert_chunks(client, matter_id, name, [c.id for c in chunks], vectors)
    return matter_id


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", default="val", choices=("val", "gate"))
    parser.add_argument("--contracts", type=int, default=None, help="first N contracts only")
    args = parser.parse_args()

    from spikes._common import load_env

    load_env()
    rows = load_rows(args.split)
    catalog = load_catalog()
    dim_of = {q["id"]: q["dimension"] for q in catalog}
    gold_all = gold_answers(rows)
    contracts = sorted({c for c, _ in gold_all})[: args.contracts]
    gold = {k: v for k, v in gold_all.items() if k[0] in contracts}
    wanted = {(c, dim_of[q]) for c, q in gold}

    count_tokens = token_counter()
    texts = {n: (maud_dir() / "contracts" / f"{n}.txt").read_text(encoding="utf-8") for n in contracts}
    chunks = {n: chunk_document(n, texts[n], count_tokens) for n in contracts}
    by_hash = {content_id(texts[n][c.start : c.end]): texts[n][c.start : c.end] for n in contracts for c in chunks[n]}
    cache = embed_chunks([{"id": h, "text": t} for h, t in by_hash.items()],
                         VAR_DIR / "retrieval_eval" / f"vectors_{args.split}.jsonl")

    client = QdrantClient(":memory:")
    mc.ensure_matter_collection(client)
    conn = connect(Path(tempfile.mkdtemp()) / "f1.db")
    encoder = Encoder()
    program = RiskPipeline(catalog)
    certified = os.environ.get("CERTIFIED_MODEL", "").strip() or "deploy"
    lm = build_pinned_lm(certified, "public", max_tokens=16000, patience_s=900)
    out_dir = OUT_DIR / args.split
    out_dir.mkdir(parents=True, exist_ok=True)

    predicted, stopped, calls = {}, None, 0
    for name in contracts:
        vectors = [Vectors(cache[content_id(texts[name][c.start : c.end])]["dense"],
                           models.SparseVector(**cache[content_id(texts[name][c.start : c.end])]["sparse"])) for c in chunks[name]]
        matter_id = index_contract(conn, client, name, texts[name], chunks[name], vectors)
        ctx = MatterContext(retrieve=lambda q, k, m=matter_id: search_matter(conn, client, m, q, limit=k),
                            encode=encoder.query, jurisdiction="US")
        for dimension in sorted({d for c, d in wanted if c == name}):
            path = out_dir / f"{name}__{dimension}.json"
            if path.exists():
                saved = json.loads(path.read_text())
            elif stopped is None:
                try:
                    from app.llm import track_served_by

                    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()), track_served_by() as served:
                        result = program.extract_dimension(ctx, dimension)
                except Exception as exc:  # quota or outage: keep what we have, resume next run
                    stopped = f"{name}/{dimension}: {type(exc).__name__}: {str(exc)[:200]}"
                    print(f"stopping: {stopped}", flush=True)
                    continue
                saved = {"answers": result.answers, "facts": len(result.facts), "dropped_facts": result.dropped_facts,
                         "dropped_answers": result.dropped_answers, "calls": result.calls,
                         "input_budget": result.input_budget, "passages": result.passages, "served_by": list(served)}
                path.write_text(json.dumps(saved))
                calls += len(served)
                print(f"{name} {dimension}: {len(result.answers)} answers, {len(result.facts)} facts, "
                      f"{result.dropped_facts} dropped, {len(served)} calls", flush=True)
            else:
                continue
            for a in saved["answers"]:
                predicted[(name, a["question_id"])] = set(a["options"])

    done = {(c, d) for c, d in wanted if (out_dir / f"{c}__{d}.json").exists()}
    scored_gold = {k: v for k, v in gold.items() if (k[0], dim_of[k[1]]) in done}
    report = {"split": args.split, "contracts": len(contracts), "units_done": len(done), "units_total": len(wanted),
              "llm_calls_this_run": calls, "stopped": stopped, "model": certified, **score(scored_gold, predicted, dim_of)}
    saved_all = [json.loads((out_dir / f"{c}__{d}.json").read_text()) for c, d in sorted(done)]
    report["dropped_facts"] = sum(s["dropped_facts"] for s in saved_all)
    report["dropped_answers"] = sum(s["dropped_answers"] for s in saved_all)
    (OUT_DIR / f"report_{args.split}.json").write_text(json.dumps(report, indent=2))

    print(f"\n{args.split}: {len(done)}/{len(wanted)} (contract, dimension) units on {certified}")
    print(f"{'dimension':32} {'questions':>9} {'P':>6} {'R':>6} {'F1':>6} {'exact':>6}")
    for dim, t in report["per_dimension"].items():
        print(f"{dim:32} {t['questions']:>9} {t['precision']:>6.3f} {t['recall']:>6.3f} {t['f1']:>6.3f} {t['exact_match']:>6.3f}")
    print(f"macro F1 {report['macro_f1']:.4f}; dropped facts {report['dropped_facts']}, dropped answers {report['dropped_answers']}")
    return 0 if stopped is None else 3


if __name__ == "__main__":
    sys.exit(main())
