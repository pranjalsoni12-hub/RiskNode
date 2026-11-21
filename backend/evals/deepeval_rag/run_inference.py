"""Run the golden cases through the real RiskNode pipeline and record what it retrieved and concluded.

    caffeinate -i .venv-eval/bin/python -m evals.deepeval_rag.run_inference --version v1 --scope all --top-k 8
    caffeinate -i .venv-eval/bin/python -m evals.deepeval_rag.run_inference --version v2 --scope agreement --top-k 8
    caffeinate -i .venv-eval/bin/python -m evals.deepeval_rag.run_inference --version v3 --scope agreement --top-k 4

Each distinct document set is indexed once as its own matter (temporary SQLite, in-memory Qdrant),
exactly as an upload would be. Per (document set, dimension) the pipeline's own extract_dimension
runs once; assess_dimension, with the side guards, then runs per client side. The pipeline is
dimension-driven (fixed retrieval queries and deal-point questions), so cases that share a document
set, dimension and side share one output; each case's question is the point that output must answer.

retrieval_context is the passages the extraction prompt actually received, verbatim and in prompt
order: nothing is summarised or synthesised. Units are cached under var/deepeval_rag/<version>/, so
a quota stop or a sleeping machine resumes without repeating calls.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import dspy

import evals.deepeval_rag  # noqa: F401  (telemetry and dotenv switches)
from app.llm import track_served_by
from app.paths import VAR_DIR, WORKSPACE_DIR
from evals.deepeval_rag import ARTIFACTS_DIR, DATASET_PATH
from evals.deepeval_rag.dataset import Dataset, check_room, load_cases, write_jsonl
from rag.pipeline import DimensionResult, MatterContext, RiskPipeline
from rag.signatures import DIMENSION_NAMES, SIDES

DEFAULT_ROOM = WORKSPACE_DIR / "sample_dataroom"
CACHE_DIR = VAR_DIR / "deepeval_rag"
SCOPES = ("all", "agreement")


class RecordingExtract:
    """Wraps the pipeline's StrictExtract: records the passages of every successful call and
    delegates everything else, so prompt_overhead(self.extract.extract, ...) keeps working."""

    def __init__(self, inner):
        self.inner = inner
        self.passages: list = []

    def __call__(self, **kwargs):
        out = self.inner(**kwargs)
        self.passages.extend(kwargs["passages"])
        return out

    def __getattr__(self, name):
        return getattr(self.inner, name)


@dataclass
class Room:
    conn: object
    qdrant: object
    matter_id: str
    names: dict[str, str]                 # document id -> filename
    agreement_ids: list[str] | None       # agreement_document_ids(): None means no transaction agreement
    documents: list[dict]                 # filename, sha256, doc_type, analysed


def room_key(files: Sequence[str]) -> str:
    return hashlib.sha1("\n".join(sorted(files)).encode()).hexdigest()[:8]


def index_room(room_dir: Path, files: Sequence[str], *, encoder, count_tokens, data_class: str, jurisdiction: str,
               workdir: Path, read_text: Callable[[str, bytes], str] | None = None) -> Room:
    from qdrant_client import QdrantClient

    from db import connect
    from ingestion.classify import analysed, classify
    from reports.assemble import agreement_document_ids
    from retrieval.matter_index import index_document

    if read_text is None:
        from app.main import extract_text as read_text

    key = room_key(files)
    conn = connect(workdir / f"room-{key}.db")
    qdrant = QdrantClient(":memory:")
    matter_id = f"eval-{key}"
    with conn:
        conn.execute("INSERT INTO matters (id, name, jurisdiction, status, created_at, profile_json) VALUES"
                     " (?, ?, ?, 'open', ?, '{}')", (matter_id, f"DeepEval room {key}", jurisdiction, time.time()))
    names, documents = {}, []
    for i, filename in enumerate(files):
        data = (room_dir / filename).read_bytes()
        text = read_text(filename, data)
        doc_type, scope, reason = classify(filename, text)
        doc_id = f"{key}-d{i}"
        names[doc_id] = filename
        with conn:
            conn.execute("INSERT INTO documents (id, matter_id, filename, data_class, doc_type, scope, scope_reason,"
                         " sha256, text, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (doc_id, matter_id, filename, data_class, doc_type, scope, reason,
                          hashlib.sha256(data).hexdigest(), text, float(i)))
        indexed = analysed(doc_type, scope)
        if indexed:
            index_document(conn, qdrant, encoder, doc_id, count_tokens)
        documents.append({"filename": filename, "sha256": hashlib.sha256(data).hexdigest(), "doc_type": doc_type,
                          "analysed": indexed})
    return Room(conn, qdrant, matter_id, names, agreement_document_ids(conn, matter_id), documents)


def retriever(room: Room, scope: str, top_k: int):
    from retrieval.matter_index import search_matter

    document_ids = room.agreement_ids if scope == "agreement" else None
    # The pipeline asks for RETRIEVE_K; the experiment's top_k replaces it.
    return lambda queries, _k: search_matter(room.conn, room.qdrant, room.matter_id, queries, limit=top_k,
                                             document_ids=document_ids)


def dedupe(passages) -> list:
    seen, out = set(), []
    for p in passages:
        if (p.document_id, p.start, p.end) not in seen:
            seen.add((p.document_id, p.start, p.end))
            out.append(p)
    return out


def extract_unit(program: RiskPipeline, room: Room, dimension: str, *, scope: str, top_k: int, encode,
                 jurisdiction: str) -> dict:
    recorder = RecordingExtract(program.extract)
    program.extract = recorder
    try:
        matter = MatterContext(retrieve=retriever(room, scope, top_k), encode=encode, jurisdiction=jurisdiction)
        with track_served_by() as served:
            result = program.extract_dimension(matter, dimension)
    finally:
        program.extract = recorder.inner
    return {
        "facts": result.facts, "answers": result.answers, "dropped_facts": result.dropped_facts,
        "dropped_answers": result.dropped_answers, "calls": result.calls, "input_budget": result.input_budget,
        "evidence": result.evidence, "guards": result.guards, "served_by": list(served),
        "context": [{"document": room.names.get(p.document_id, p.document_id), "start": p.start, "end": p.end,
                     "text": p.text} for p in dedupe(recorder.passages)],
    }


def assess_unit(program: RiskPipeline, extracted: dict, dimension: str, *, side: str, jurisdiction: str) -> dict:
    result = DimensionResult(dimension, facts=copy.deepcopy(extracted["facts"]),
                             answers=copy.deepcopy(extracted["answers"]), evidence=list(extracted["evidence"]),
                             guards=list(extracted["guards"]))
    matter = MatterContext(retrieve=lambda q, k: [], encode=lambda t: None, jurisdiction=jurisdiction, side=side)
    with track_served_by() as served:
        finding = program.assess_dimension(matter, result)
    return {"finding": finding, "guards": result.guards, "served_by": list(served)}


def format_output(finding: dict) -> str:
    return (f"Rating: {finding['rating']}\nRationale: {finding['rationale']}\n"
            f"Recommended action: {finding['recommended_action']}")


def result_row(case: dict, extracted: dict, assessed: dict, config: dict) -> dict:
    finding = assessed["finding"]
    return {
        **{k: case[k] for k in ("id", "case_type", "dimension", "side", "question", "expected_rating",
                                "expected_answer", "documents", "must_not_cite", "key_figures")},
        "input": f"[{DIMENSION_NAMES[case['dimension']]}; client: {SIDES[case['side']]}] {case['question']}",
        "actual_output": format_output(finding),
        "expected_output": f"Rating: {case['expected_rating']}\n{case['expected_answer']}",
        "retrieval_context": [c["text"] for c in extracted["context"]],
        "retrieval_sources": [{k: c[k] for k in ("document", "start", "end")} for c in extracted["context"]],
        "actual_rating": finding["rating"],
        "clause_found": finding["clause_found"],
        "guards": assessed["guards"],
        "served_by": extracted["served_by"] + assessed["served_by"],
        "config": config,
    }


class UnitCache:
    """One JSON file per unit, keyed by the run config so a reused version tag can't mix configs."""

    def __init__(self, root: Path, config: dict):
        self.root, self.config = root, {k: config[k] for k in ("version", "scope", "top_k", "model")}
        self.root.mkdir(parents=True, exist_ok=True)

    def get_or_run(self, name: str, run: Callable[[], dict]) -> tuple[dict, bool]:
        path = self.root / f"{name}.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["config"] != self.config:
                raise SystemExit(f"{path} was made with {saved['config']}; use a new --version or --fresh")
            return saved["unit"], False
        unit = run()
        path.write_text(json.dumps({"config": self.config, "unit": unit}), encoding="utf-8")
        return unit, True


def run(dataset: Dataset, *, version: str, scope: str, top_k: int, model_name: str, room_dir: Path,
        cache: UnitCache, program: RiskPipeline, encoder, count_tokens, read_text=None,
        log: Callable[[str], None] = print) -> tuple[list[dict], str | None]:
    jurisdiction = dataset.meta.get("jurisdiction", "IN")
    encode = lru_cache(maxsize=256)(encoder.query)
    rooms, rows, stopped = {}, [], None
    workdir = Path(tempfile.mkdtemp(prefix="risknode-deepeval-"))
    try:
        for case in dataset.cases:
            files = tuple(case["documents"])
            key = room_key(files)
            if key not in rooms:
                rooms[key] = index_room(room_dir, files, encoder=encoder, count_tokens=count_tokens,
                                        data_class=dataset.data_class, jurisdiction=jurisdiction, workdir=workdir,
                                        read_text=read_text)
            room = rooms[key]
            config = {"version": version, "scope": scope, "top_k": top_k, "model": model_name,
                      "data_class": dataset.data_class, "jurisdiction": jurisdiction, "guidance": False,
                      "documents": room.documents,
                      "agreement_scope": [room.names[i] for i in room.agreement_ids or []]}
            if stopped is not None:
                continue
            try:
                extracted, fresh = cache.get_or_run(f"{key}__{case['dimension']}__extract", lambda: extract_unit(
                    program, room, case["dimension"], scope=scope, top_k=top_k, encode=encode,
                    jurisdiction=jurisdiction))
                if fresh:
                    log(f"{case['dimension']} [{key}]: {len(extracted['context'])} passages, "
                        f"{len(extracted['facts'])} facts, {len(extracted['served_by'])} calls")
                assessed, fresh = cache.get_or_run(f"{key}__{case['dimension']}__{case['side']}__assess", lambda: assess_unit(
                    program, extracted, case["dimension"], side=case["side"], jurisdiction=jurisdiction))
                if fresh:
                    log(f"{case['dimension']} [{key}] {case['side']}: {assessed['finding']['rating']}"
                        f"{' guards=' + ','.join(assessed['guards']) if assessed['guards'] else ''}")
            except Exception as exc:  # quota or outage: keep what we have, resume next run
                stopped = f"{case['id']}: {type(exc).__name__}: {' '.join(str(exc).split())[:200]}"
                log(f"stopping: {stopped}")
                continue
            rows.append(result_row(case, extracted, assessed, config))
    finally:
        for room in rooms.values():
            room.conn.close()
        shutil.rmtree(workdir, ignore_errors=True)
    return rows, stopped


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", required=True, help="experiment tag, e.g. v1")
    parser.add_argument("--scope", choices=SCOPES, required=True,
                        help="all: every analysed document; agreement: the transaction agreement only (production)")
    parser.add_argument("--top-k", type=int, required=True, help="retrieval limit per dimension")
    parser.add_argument("--model", default="deploy", help="provider pinned for the pipeline (providers.yaml)")
    parser.add_argument("--room", type=Path, default=DEFAULT_ROOM, help="the sample data room folder")
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--cases", default="", help="comma-separated case ids (default: all)")
    parser.add_argument("--fresh", action="store_true", help="discard this version's cached units first")
    args = parser.parse_args(argv)

    from spikes._common import load_env

    load_env()
    from app.llm import build_pinned_lm, load_config
    from ingestion.embed import token_counter
    from retrieval.encoder import Encoder

    dataset = load_cases(args.dataset)
    if args.cases:
        wanted = {c.strip() for c in args.cases.split(",") if c.strip()}
        unknown = wanted - {c["id"] for c in dataset.cases}
        if unknown:
            parser.error(f"unknown case ids: {sorted(unknown)}")
        dataset = Dataset(dataset.meta, [c for c in dataset.cases if c["id"] in wanted])
    room_dir = check_room(args.room)
    if args.fresh:
        shutil.rmtree(CACHE_DIR / args.version, ignore_errors=True)
    model_name = f"{args.model}/{load_config().get(args.model).model}"
    lm = build_pinned_lm(args.model, dataset.data_class, max_tokens=16000, patience_s=900)
    cache = UnitCache(CACHE_DIR / args.version, {"version": args.version, "scope": args.scope,
                                                 "top_k": args.top_k, "model": model_name})
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        rows, stopped = run(dataset, version=args.version, scope=args.scope, top_k=args.top_k, model_name=model_name,
                            room_dir=room_dir, cache=cache, program=RiskPipeline(),
                            encoder=Encoder(), count_tokens=token_counter())
    out = write_jsonl(ARTIFACTS_DIR / f"results_{args.version}.jsonl", rows)
    print(f"{len(rows)}/{len(dataset.cases)} cases -> {out}")
    return 0 if stopped is None else 3


if __name__ == "__main__":
    sys.exit(main())
