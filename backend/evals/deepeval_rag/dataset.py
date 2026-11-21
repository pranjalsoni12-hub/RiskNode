"""The golden dataset and JSONL helpers.

The cases are grounded in the fictional NexaPay sample data room only. A case may name sample-room
files; nothing here reads datasets/frozen, and any name that points at the gate or sealed splits is
refused, so those splits can never reach the pipeline, the judge or Langfuse.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from evals.deepeval_rag import DATASET_PATH
from ingestion.tag import DIMENSIONS

REQUIRED = ("id", "case_type", "dimension", "side", "question", "expected_rating", "expected_answer")
CASE_TYPES = ("core", "numerical", "polarity", "cross_document_trap", "unaddressed_point", "missing_clause")
SIDES = ("buy", "vendor")
RATINGS = ("Red", "Amber", "Green")
DATA_CLASSES = ("public", "private")
_FORBIDDEN = re.compile(r"(?:^|[^a-z])(?:frozen|gate|gate_core|sealed)(?:[^a-z]|$)", re.I)


class DatasetError(ValueError):
    pass


@dataclass(frozen=True)
class Dataset:
    meta: dict
    cases: list[dict]

    @property
    def data_class(self) -> str:
        return self.meta["data_class"]


def check_document(name: str) -> str:
    """A plain sample-room filename: no directories, no gate/sealed/frozen material."""
    if not name or name != os.path.basename(name) or name in (".", "..") or "\\" in name:
        raise DatasetError(f"document {name!r} must be a plain filename in the sample room")
    if _FORBIDDEN.search(name):
        raise DatasetError(f"document {name!r} looks like a gate/sealed eval split; those never leave datasets/frozen")
    if not name.lower().endswith((".pdf", ".txt", ".md")):
        raise DatasetError(f"document {name!r} must be a .pdf, .txt or .md file")
    return name


def check_room(room: Path) -> Path:
    resolved = room.resolve()
    if any(_FORBIDDEN.search(part) for part in resolved.parts):
        raise DatasetError(f"refusing to read documents from {room}: it looks like a frozen eval split")
    return resolved


def _check_case(case: dict, documents: Sequence[str]) -> dict:
    missing = [k for k in REQUIRED if not case.get(k)]
    if missing:
        raise DatasetError(f"case {case.get('id', '?')}: missing {missing}")
    for key, allowed in (("case_type", CASE_TYPES), ("dimension", DIMENSIONS), ("side", SIDES),
                         ("expected_rating", RATINGS)):
        if case[key] not in allowed:
            raise DatasetError(f"case {case['id']}: {key} {case[key]!r} not in {list(allowed)}")
    case = {**case, "documents": [check_document(d) for d in case.get("documents") or documents]}
    case.setdefault("must_not_cite", [])
    case.setdefault("key_figures", [])
    return case


def load_cases(path: Path = DATASET_PATH) -> Dataset:
    rows = read_jsonl(path)
    if not rows or "_meta" not in rows[0]:
        raise DatasetError(f"{path}: the first row must be the _meta header")
    meta = rows[0]["_meta"]
    if meta.get("data_class") not in DATA_CLASSES:
        raise DatasetError(f"{path}: _meta.data_class must be one of {DATA_CLASSES}")
    documents = [check_document(d) for d in meta.get("documents", [])]
    cases = [_check_case(r, documents) for r in rows[1:]]
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        raise DatasetError(f"{path}: duplicate case ids")
    return Dataset(meta, cases)


def read_jsonl(path: Path) -> list[dict]:
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path: Path, rows: Iterable[dict]) -> Path:
    """Atomic: a reader never sees a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def write_json(path: Path, data) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path
