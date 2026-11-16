"""Build the reference corpus: extract, chunk, tag, de-duplicate, then embed.

    .venv/bin/python -m ingestion.build_corpus

Writes var/corpus/{parents,chunks}.jsonl, vectors.jsonl and report.json, and exits non-zero if
any Phase 1 corpus check fails.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from app.paths import VAR_DIR, data_root
from ingestion.chunk import MAX_CHILD_TOKENS, Parent, build_children, build_parents, content_id, normalize
from ingestion.embed import embed_chunks, token_counter
from ingestion.extract import TIMESTAMP, benchmark_snippets, sections_for
from ingestion.tag import dimension_tags

SOURCES_PATH = Path(__file__).with_name("sources.yaml")
CORPUS_DIR = VAR_DIR / "corpus"
_MATCH_PREFIX_CHARS = 160


def load_sources(path: Path = SOURCES_PATH) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["sources"]


def build(root: Path, sources: list[dict], count_tokens) -> tuple[list[dict], list[dict], dict]:
    parents: dict[str, dict] = {}
    chunks: dict[str, dict] = {}
    per_source: dict[str, Counter] = defaultdict(Counter)
    duplicates = 0
    benchmark_source = None

    def add_parent(parent: Parent, meta: dict, benchmark_categories=()):
        nonlocal duplicates
        if parent.id in parents:
            return
        parents[parent.id] = {
            "id": parent.id, "source": parent.source, "title": parent.title, "text": parent.text,
            "pages": list(parent.pages) if parent.pages else None, **meta,
            "benchmark_categories": sorted(benchmark_categories),
        }
        per_source[parent.source]["parents"] += 1
        for child in build_children(parent, count_tokens):
            if child.id in chunks:
                duplicates += 1
                continue
            chunks[child.id] = {
                "id": child.id, "parent_id": parent.id, "source": parent.source, "text": child.text,
                "position": child.position, "tokens": child.tokens, "dimension_tags": dimension_tags(child.text),
                **meta,
            }
            per_source[parent.source]["chunks"] += 1

    excluded = []
    for entry in sources:
        if entry.get("exclude"):
            excluded.append({"path": entry["path"], "reason": entry["exclude"]})
            continue
        if entry["kind"] == "benchmark":
            benchmark_source = entry
            continue
        path = root / entry["path"]
        meta = {"doc_type": entry["doc_type"], "jurisdiction": entry["jurisdiction"], "kind": entry["kind"]}
        sections = sections_for(entry["kind"], path)
        for parent in build_parents(sections, path.name, fill=entry["kind"] == "pdf"):
            add_parent(parent, meta)

    # Benchmark snippets: tag the parent they came from, or add them as their own chunk.
    benchmark = {"snippets": 0, "matched": 0, "added": 0}
    if benchmark_source:
        by_source = defaultdict(list)
        for p in parents.values():
            by_source[p["source"]].append(p)
        jurisdiction_of = {Path(e["path"]).name: e.get("jurisdiction", "general") for e in sources if not e.get("exclude")}
        for snippet in benchmark_snippets(root / benchmark_source["path"]):
            benchmark["snippets"] += 1
            probe = normalize(snippet["text"])[:_MATCH_PREFIX_CHARS]
            home = next((p for p in by_source.get(snippet["source"], []) if probe in normalize(p["text"])), None)
            if home:
                home["benchmark_categories"] = sorted(set(home["benchmark_categories"]) | set(snippet["categories"]))
                benchmark["matched"] += 1
                continue
            parent = Parent(content_id("benchmark", snippet["text"]), snippet["source"], "", snippet["text"], None)
            meta = {
                "doc_type": "benchmark_snippet",
                "jurisdiction": jurisdiction_of.get(snippet["source"], "general"),
                "kind": "benchmark",
            }
            add_parent(parent, meta, snippet["categories"])
            benchmark["added"] += 1

    for chunk in chunks.values():
        chunk["benchmark_categories"] = parents[chunk["parent_id"]]["benchmark_categories"]

    report = {
        "sources": {s: dict(c) for s, c in sorted(per_source.items())},
        "excluded": excluded,
        "totals": {"parents": len(parents), "chunks": len(chunks), "duplicate_chunks_skipped": duplicates},
        "benchmark": benchmark,
        "jurisdiction": dict(Counter(c["jurisdiction"] for c in chunks.values())),
        "doc_type": dict(Counter(c["doc_type"] for c in chunks.values())),
        "dimension_tags": dict(Counter(t for c in chunks.values() for t in c["dimension_tags"])),
        "untagged_dimension_chunks": sum(1 for c in chunks.values() if not c["dimension_tags"]),
        "max_chunk_tokens": max(c["tokens"] for c in chunks.values()),
    }
    return sorted(parents.values(), key=lambda p: p["id"]), sorted(chunks.values(), key=lambda c: c["id"]), report


def exit_checks(chunks: list[dict], report: dict, sources: list[dict]) -> list[str]:
    failures = []
    if not report["excluded"]:
        failures.append("no exclusions recorded")
    transcript_chunks = [c for c in chunks if c["kind"] == "transcript"]
    if not transcript_chunks:
        failures.append("no transcript chunks")
    if any(TIMESTAMP.search(c["text"]) or "[00:" in c["text"] for c in transcript_chunks):
        failures.append("transcript chunks still contain timestamps")
    if not any(c["kind"] == "pdf" and "howson" in c["source"].lower() for c in chunks):
        failures.append("Howson book missing")
    untagged = [c["id"] for c in chunks if not c.get("jurisdiction") or not c.get("doc_type")]
    if untagged:
        failures.append(f"{len(untagged)} chunks missing jurisdiction or doc_type")
    if report["max_chunk_tokens"] > MAX_CHILD_TOKENS:
        failures.append(f"a chunk has {report['max_chunk_tokens']} tokens (limit {MAX_CHILD_TOKENS})")
    expected = {Path(s["path"]).name for s in sources if not s.get("exclude") and s.get("kind") != "benchmark"}
    missing = expected - set(report["sources"])
    if missing:
        failures.append(f"sources produced no chunks: {sorted(missing)}")
    return failures


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def main() -> int:
    sources = load_sources()
    parents, chunks, report = build(data_root(), sources, token_counter())
    CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    write_jsonl(CORPUS_DIR / "parents.jsonl", parents)
    write_jsonl(CORPUS_DIR / "chunks.jsonl", chunks)
    embed_chunks(chunks, CORPUS_DIR / "vectors.jsonl")
    report["vectors"] = len(chunks)

    failures = exit_checks(chunks, report, sources)
    report["exit_checks"] = {"passed": not failures, "failures": failures}
    (CORPUS_DIR / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))

    print(json.dumps({k: report[k] for k in ("totals", "benchmark", "jurisdiction", "max_chunk_tokens", "exit_checks")}, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
