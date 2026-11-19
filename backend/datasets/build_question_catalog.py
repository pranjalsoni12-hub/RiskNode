"""Build rag/maud_questions.json: the MAUD deal-point questions ExtractFacts answers.

    .venv/bin/python -m datasets.build_question_catalog

Built from the train split only, so the option lists never leak gate or sealed answers. MAUD
has two kinds of question: single-choice rows carry the chosen option in `answer`; multi-label
questions have one row per option (`subquestion`) with `label` 1 where it applies.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from app.paths import BACKEND_DIR, VAR_DIR

CATALOG_PATH = BACKEND_DIR / "rag" / "maud_questions.json"
TRAIN_PATH = VAR_DIR / "datasets" / "train.jsonl"
NONE = "<NONE>"
_SUFFIX = re.compile(r"-(?:Answer|Types of R&Ws)(?:\s*\([^)]*\))?\s*$")


def question_id(question: str) -> str:
    return "q" + hashlib.sha256(question.encode()).hexdigest()[:8]


def display_text(question: str) -> str:
    return _SUFFIX.sub("", question).strip()


# Report labels only (the catalog text the prompts use is unchanged): MAUD question names carry
# answer-format suffixes in several spellings, some with an unclosed parenthesis.
_LABEL_SUFFIX = re.compile(r"\s*(?:-\s*|\s)answer\b(?:\s*\([^)]*\)?)?\s*$|\s*\(Y/N\)\s*$", re.I)


def display_question(text: str) -> str:
    """A deal-point question as the report shows it: no '-answer', ' Answer (Y/' or '(Y/N)' tails."""
    label = re.sub(r"\s+", " ", text).strip()
    while (cleaned := _LABEL_SUFFIX.sub("", label).strip()) != label:
        label = cleaned
    return label


def build_catalog(rows: Iterable[dict]) -> list[dict]:
    options: dict[str, set[str]] = defaultdict(set)
    multi: dict[str, bool] = defaultdict(bool)
    meta: dict[str, tuple[str, str]] = {}
    for r in rows:
        q = r["question"]
        meta[q] = (r["dimension"], r.get("text_type", ""))
        if r["subquestion"] != NONE:
            multi[q] = True
            options[q].add(r["subquestion"])
        else:
            options[q].add(r["answer"])
    catalog = []
    for q in sorted(meta, key=lambda q: (meta[q][0], q)):
        catalog.append({
            "id": question_id(q),
            "dimension": meta[q][0],
            "maud_question": q,
            "text": display_text(q),
            "clause_type": meta[q][1],
            "multi": multi[q],
            "options": sorted(options[q]),
        })
    return catalog


def gold_answers(rows: Iterable[dict]) -> dict[tuple[str, str], set[str]]:
    """{(contract, question_id): set of correct options} for an evaluation split."""
    gold: dict[tuple[str, str], set[str]] = {}
    for r in rows:
        key = (r["contract"], question_id(r["question"]))
        if r["subquestion"] == NONE:
            gold[key] = {r["answer"]}
        else:
            gold.setdefault(key, set())
            if r["label"] == "1":
                gold[key].add(r["subquestion"])
    return gold


def load_catalog(path: Path = CATALOG_PATH) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    with TRAIN_PATH.open(encoding="utf-8") as f:
        catalog = build_catalog(json.loads(line) for line in f)
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_PATH.write_text(json.dumps(catalog, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    by_dim = defaultdict(int)
    for q in catalog:
        by_dim[q["dimension"]] += 1
    print(f"{len(catalog)} questions -> {CATALOG_PATH}: {dict(by_dim)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
