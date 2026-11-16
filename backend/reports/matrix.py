"""Priority Issues Matrix: built in code from the findings, never by the LLM."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ingestion.tag import DIMENSIONS
from rag.signatures import DIMENSION_NAMES

RATING_ORDER = {"Red": 0, "Amber": 1, "Green": 2}
_FIRST_SENTENCE = re.compile(r"^(.+?[.!?])(?=\s+[A-Z(]|$)", re.S)


@dataclass(frozen=True)
class MatrixRow:
    finding_id: str
    number: int          # the finding's [F#] number
    dimension: str
    dimension_name: str
    rating: str
    issue: str           # first sentence of the rationale
    action: str


def first_sentence(text: str, limit: int = 320) -> str:
    text = " ".join(text.split())
    m = _FIRST_SENTENCE.match(text)
    sentence = m.group(1) if m else text
    return sentence if len(sentence) <= limit else sentence[: limit - 1].rsplit(" ", 1)[0] + "…"


def matrix_key(finding) -> tuple[int, int]:
    return RATING_ORDER[finding["rating"]], DIMENSIONS.index(finding["dimension"])


def build_matrix(findings: Sequence) -> list[MatrixRow]:
    """Rows sorted Red, Amber, Green, then by the fixed dimension order. `findings` are rows or
    dicts with id, position, dimension, rating, rationale and recommended_action."""
    return [
        MatrixRow(f["id"], f["position"], f["dimension"], DIMENSION_NAMES[f["dimension"]], f["rating"],
                  first_sentence(f["rationale"]), f["recommended_action"])
        for f in sorted(findings, key=matrix_key)
    ]
