"""Deterministic checks that hold a finding to the client's side of the deal, whatever the model wrote.

The prompts carry the same rules (AssessRisk); these are the floor. Each returns what it changed, so
the analysis can count it in the report's internal checks.

* MAC floor: acting for the purchaser, an MAE that excludes counterparty loss or changes in law,
  with no disproportionate-impact carve-back anywhere in the retrieved text, is never Green.
* Knowledge qualifiers protect the sellers: a purchaser is never advised to add one.
* A "disproportionate impact" deal point is only answered Yes when the retrieved text says so.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

CARVE_OUTS = (
    ("customer, vendor or lender loss", re.compile(r"\b(?:customers?|clients?|vendors?|suppliers?|lenders?|"
                                                   r"counterpart(?:y|ies))\b", re.I)),
    ("changes in law or regulation", re.compile(r"\b(?:changes?\s+in\s+(?:applicable\s+)?law|regulat\w*|RBI|NPCI|SEBI|"
                                                r"Reserve Bank)\b", re.I)),
)
DISPROPORTIONATE = re.compile(r"disproportionat", re.I)
# ", and consider adding a knowledge qualifier (e.g., "to the best of ...") to protect the buyer"
_ADD_QUALIFIER = re.compile(
    r",?\s*(?:and\s+|or\s+)?(?:consider\s+|to\s+)?(?:add(?:ing)?|includ(?:e|ing)|insert(?:ing)?|introduc(?:e|ing))\s+"
    r"(?:an?\s+)?(?:(?:appropriate|seller|sellers'?)\s+)?knowledge[- ]qualifiers?(?:\([^)]*\)|[^.;()])*", re.I)


def mac_floor(side: str, dimension: str, finding: dict, facts: Sequence[dict], evidence: Iterable[str]) -> bool:
    """Raise a buy-side Green MAC finding to Amber when its exclusions shift counterparty or
    regulatory risk onto the purchaser with no disproportionate-impact carve-back."""
    if side != "buy" or dimension != "material_adverse_change" or finding["rating"] != "Green":
        return False
    quotes = [f["quote"] for f in facts]
    if any(DISPROPORTIONATE.search(text) for text in [*quotes, *evidence]):
        return False
    found = [label for label, pattern in CARVE_OUTS if any(pattern.search(q) for q in quotes)]
    if not found:
        return False
    finding["rating"] = "Amber"
    finding["rationale"] = (
        f"{finding['rationale'].rstrip()} Rated Amber rather than Green: the MAE exclusions cover "
        f"{' and '.join(found)} with no disproportionate-impact carve-back, so that risk sits with the purchaser."
    ).strip()
    return True


def drop_buyer_qualifier(side: str, finding: dict) -> bool:
    """Remove advice to add a knowledge qualifier from a purchaser's recommended action."""
    if side != "buy":
        return False
    action = finding["recommended_action"]
    cleaned = _ADD_QUALIFIER.sub("", action)
    if cleaned == action:
        return False
    cleaned = re.sub(r"\s+([.,;])", r"\1", cleaned).strip()
    cleaned = re.sub(r"[,;]\s*$", "", cleaned)
    if cleaned and not cleaned.endswith("."):
        cleaned += "."
    sentence = "Resist any further knowledge qualifiers in the sellers' favour."
    finding["recommended_action"] = f"{cleaned} {sentence}".strip() if cleaned else sentence
    return True


def unsupported_disproportionate(answers: list[dict], catalog: dict[str, dict], evidence: Iterable[str]) -> int:
    """Answer "No" to every disproportionate-impact deal point the retrieved text never supports.
    Returns how many answers changed."""
    if any(DISPROPORTIONATE.search(text) for text in evidence):
        return 0
    changed = 0
    for answer in answers:
        question = catalog.get(answer["question_id"])
        if question is None or "disproportionate" not in question["text"].lower() or "No" not in question["options"]:
            continue
        if answer["options"] and answer["options"] != ["No"]:
            answer["options"] = ["No"]
            changed += 1
    return changed
