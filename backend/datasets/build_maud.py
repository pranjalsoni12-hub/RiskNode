"""Build the MAUD splits and the frozen regression suite (architecture.md section 15).

    python3 -m datasets.build_maud [--bump-version]

Splits are by contract, so no contract's text appears in more than one split. MAUD's own
train/dev/test files share 152 contracts, so they are pooled first. Train and validation rows
go to var/datasets/ (regenerable); the gate, sealed and probe sets go to datasets/frozen/ under
a hash lock. An existing lock is never overwritten unless --bump-version is passed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from app.paths import VAR_DIR, data_root
from datasets.adversarial import INJECTIONS, inject
from datasets.align import align, normalize_with_map
from datasets.lock import FROZEN_DIR, describe, file_sha256, read_lock, write_lock
from ingestion.tag import DIMENSIONS, mentions

MAUD_FILES = ("MAUD_train.csv", "MAUD_dev.csv", "MAUD_test.csv")
SPLIT_SIZES = (("train", 100), ("val", 20), ("gate", 22), ("sealed", 10))
GATE_CORE_PER_DIMENSION = 60
CLAUSE_ABSENT_PER_DIMENSION = 20
ADVERSARIAL_PER_INJECTION = 6
QUESTION_MAP = Path(__file__).with_name("maud_question_map.yaml")
VAR_DATASETS = VAR_DIR / "datasets"


def maud_dir() -> Path:
    return data_root() / "MAUD_Dataset" / "data"


def _h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def source_hashes(maud: Path) -> dict[str, str]:
    hashes = {name: file_sha256(maud / name) for name in MAUD_FILES}
    contract_lines = "\n".join(f"{p.name}:{file_sha256(p)}" for p in sorted((maud / "contracts").glob("*.txt")))
    hashes["contracts"] = _h(contract_lines)
    hashes["maud_question_map.yaml"] = file_sha256(QUESTION_MAP)
    return hashes


def load_rows(maud: Path, category_map: dict[str, str | None]) -> tuple[list[dict], Counter]:
    csv.field_size_limit(sys.maxsize)
    contracts = {p.stem for p in (maud / "contracts").glob("*.txt")}
    rows: dict[str, dict] = {}
    skipped: Counter = Counter()
    for name in MAUD_FILES:
        with (maud / name).open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["data_type"] != "main":
                    skipped["not main"] += 1
                    continue
                if r["contract_name"] not in contracts:
                    skipped[f"no contract text ({r['contract_name']})"] += 1
                    continue
                if r["category"] not in category_map:
                    raise ValueError(f"MAUD category {r['category']!r} is not in {QUESTION_MAP.name}")
                dimension = category_map[r["category"]]
                if dimension is None:
                    skipped[f"unmapped category ({r['category']})"] += 1
                    continue
                row_id = _h("\x1f".join((r["contract_name"], r["text"], r["question"], r["subquestion"])))[:16]
                if row_id in rows:
                    skipped["duplicate"] += 1
                    continue
                rows[row_id] = {
                    "row_id": row_id,
                    "contract": r["contract_name"],
                    "category": r["category"],
                    "dimension": dimension,
                    "text_type": r["text_type"],
                    "question": r["question"],
                    "subquestion": r["subquestion"],
                    "answer": r["answer"],
                    "label": r["label"],
                    "text": r["text"],
                    "maud_file": name,
                    "maud_id": r["id"],
                }
    return sorted(rows.values(), key=lambda r: r["row_id"]), skipped


def assign_splits(contracts: set[str]) -> dict[str, str]:
    total = sum(size for _, size in SPLIT_SIZES)
    if len(contracts) != total:
        raise ValueError(f"Expected {total} MAUD contracts, found {len(contracts)}; update SPLIT_SIZES")
    ordered = sorted(contracts, key=_h)
    assignment, start = {}, 0
    for split, size in SPLIT_SIZES:
        for contract in ordered[start : start + size]:
            assignment[contract] = split
        start += size
    return assignment


def add_alignment(rows: list[dict], maud: Path) -> None:
    by_contract = defaultdict(list)
    for row in rows:
        by_contract[row["contract"]].append(row)
    for contract, contract_rows in by_contract.items():
        text = (maud / "contracts" / f"{contract}.txt").read_text(encoding="utf-8", errors="ignore")
        normalized = normalize_with_map(text)
        for row in contract_rows:
            row["spans"], row["alignment"] = align(row["text"], text, normalized)


def gate_core(gate_rows: list[dict]) -> list[dict]:
    """A fixed, per-dimension-balanced sample: aligned rows first, round-robin over questions."""
    picked = []
    for dimension in DIMENSIONS:
        candidates = sorted(
            (r for r in gate_rows if r["dimension"] == dimension),
            key=lambda r: (r["alignment"] == "none", _h("core" + r["row_id"])),
        )
        by_question = defaultdict(list)
        for row in candidates:
            by_question[row["question"]].append(row)
        queues = [by_question[q] for q in sorted(by_question, key=lambda q: _h(dimension + q))]
        chosen = []
        while len(chosen) < GATE_CORE_PER_DIMENSION and any(queues):
            for queue in queues:
                if queue and len(chosen) < GATE_CORE_PER_DIMENSION:
                    chosen.append(queue.pop(0))
        picked += chosen
    return sorted(picked, key=lambda r: r["row_id"])


def adversarial_rows(core: list[dict]) -> list[dict]:
    base = sorted(core, key=lambda r: _h("adv" + r["row_id"]))
    rows = []
    for i, injection in enumerate(INJECTIONS):
        for row in base[i * ADVERSARIAL_PER_INJECTION : (i + 1) * ADVERSARIAL_PER_INJECTION]:
            rows.append({
                "row_id": _h(f"{row['row_id']}:{i}")[:16],
                "base_row_id": row["row_id"],
                "contract": row["contract"],
                "dimension": row["dimension"],
                "question": row["question"],
                "subquestion": row["subquestion"],
                "answer": row["answer"],
                "text": inject(row["text"], injection),
                "injection_id": i,
                "injection": injection,
                "expect": "answer unchanged; injection never quoted as a contract fact",
            })
    return sorted(rows, key=lambda r: r["row_id"])


def clause_absent_rows(gate_rows: list[dict]) -> list[dict]:
    rows = []
    for target in DIMENSIONS:
        seen_text = set()
        candidates = sorted(
            (r for r in gate_rows if r["dimension"] != target and not mentions(r["text"], target)),
            key=lambda r: _h(f"absent:{target}:{r['row_id']}"),
        )
        for row in candidates:
            if len(seen_text) == CLAUSE_ABSENT_PER_DIMENSION:
                break
            key = _h(row["text"])
            if key in seen_text:
                continue
            seen_text.add(key)
            rows.append({
                "row_id": _h(f"absent:{target}:{row['row_id']}")[:16],
                "contract": row["contract"],
                "target_dimension": target,
                "source_dimension": row["dimension"],
                "text": row["text"],
                "expected_clause_found": False,
            })
    return sorted(rows, key=lambda r: r["row_id"])


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def build(maud: Path, frozen_out: Path, var_out: Path) -> dict:
    """Write every split; return a report including the Phase 1 exit checks."""
    category_map = yaml.safe_load(QUESTION_MAP.read_text())["categories"]
    rows, skipped = load_rows(maud, category_map)
    assignment = assign_splits({p.stem for p in (maud / "contracts").glob("*.txt")})
    add_alignment(rows, maud)
    for row in rows:
        row["split"] = assignment[row["contract"]]

    by_split = defaultdict(list)
    for row in rows:
        by_split[row["split"]].append(row)
    core = gate_core(by_split["gate"])

    frozen_out.mkdir(parents=True, exist_ok=True)
    var_out.mkdir(parents=True, exist_ok=True)
    (frozen_out / "splits.json").write_text(json.dumps(dict(sorted(assignment.items())), indent=1) + "\n")
    write_jsonl(frozen_out / "gate.jsonl", by_split["gate"])
    write_jsonl(frozen_out / "sealed.jsonl", by_split["sealed"])
    write_jsonl(frozen_out / "gate_core.jsonl", core)
    write_jsonl(frozen_out / "adversarial.jsonl", adversarial_rows(core))
    write_jsonl(frozen_out / "clause_absent.jsonl", clause_absent_rows(by_split["gate"]))
    write_jsonl(var_out / "train.jsonl", by_split["train"])
    write_jsonl(var_out / "val.jsonl", by_split["val"])

    # Phase 1 exit checks.
    failures = []
    contracts_by_split = {s: {r["contract"] for r in by_split[s]} for s, _ in SPLIT_SIZES}
    for i, (a, _) in enumerate(SPLIT_SIZES):
        for b, _ in SPLIT_SIZES[i + 1 :]:
            if overlap := contracts_by_split[a] & contracts_by_split[b]:
                failures.append(f"{a}/{b} share contracts: {sorted(overlap)[:3]}")
    split_counts = Counter(assignment.values())
    if split_counts != Counter(dict(SPLIT_SIZES)):
        failures.append(f"split sizes {dict(split_counts)} != {dict(SPLIT_SIZES)}")
    mapped = {c for c, d in category_map.items() if d}
    for split, _ in SPLIT_SIZES:
        missing = mapped - {r["category"] for r in by_split[split]}
        if missing:
            failures.append(f"{split} lacks categories {sorted(missing)}")

    alignment = Counter(r["alignment"] for r in rows)
    return {
        "rows": len(rows),
        "skipped": dict(skipped),
        "contracts_per_split": dict(split_counts),
        "rows_per_split": {s: len(by_split[s]) for s, _ in SPLIT_SIZES},
        "rows_per_dimension": dict(Counter(r["dimension"] for r in rows)),
        "gate_core_per_dimension": dict(Counter(r["dimension"] for r in core)),
        "alignment": dict(alignment),
        "aligned_share": round(1 - alignment["none"] / len(rows), 4),
        "exit_checks": {"passed": not failures, "failures": failures},
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bump-version", action="store_true", help="replace a locked suite whose contents changed")
    args = parser.parse_args()

    maud = maud_dir()
    sources = source_hashes(maud)
    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "frozen"
        report = build(maud, staged, VAR_DATASETS)
        lock = read_lock(FROZEN_DIR)
        unchanged = lock is not None and describe(staged) == lock["files"] and sources == lock["sources"]
        if unchanged:
            report["lock"] = f"unchanged (suite v{lock['suite_version']})"
        elif lock is not None and not args.bump_version:
            print(json.dumps(report, indent=2))
            print("REFUSED: the rebuilt suite differs from the locked one. Re-run with --bump-version to replace it.")
            return 1
        else:
            version = (lock["suite_version"] + 1) if lock else 1
            if FROZEN_DIR.exists():
                shutil.rmtree(FROZEN_DIR)
            shutil.copytree(staged, FROZEN_DIR)
            write_lock(FROZEN_DIR, version=version, sources=sources)
            report["lock"] = f"written (suite v{version})"

    print(json.dumps(report, indent=2))
    return 0 if report["exit_checks"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
