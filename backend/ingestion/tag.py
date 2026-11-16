"""Dimension tags by word-boundary keyword match.

Starts from the `keywords` in the project-root build_eval_groundtruth.py, with Deal Protection
added. Matching uses word boundaries, so "mae" no longer matches inside other words, and the
generic "carve-out" is dropped from MAC because it appears just as often in indemnity clauses.
"""

from __future__ import annotations

import re

DIMENSIONS = (
    "material_adverse_change",
    "indemnification_and_baskets",
    "representations_and_warranties",
    "conditions_precedent",
    "interim_covenants",
    "deal_protection",
)

DIMENSION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "material_adverse_change": (
        r"material adverse (?:change|effect)", r"mac clause", r"mae", r"disproportionate(?:ly)? (?:impact|affect)",
    ),
    "indemnification_and_baskets": (
        r"indemnit(?:y|ies)", r"indemnif\w*", r"basket", r"de minimis", r"cap on liability", r"deductible",
        r"survival period", r"fundamental warrant(?:y|ies)",
    ),
    "representations_and_warranties": (
        r"representations? and warrant(?:y|ies)", r"knowledge qualifier", r"disclosure (?:letter|schedule)",
        r"bring-?down",
    ),
    "conditions_precedent": (
        r"conditions? precedent", r"closing conditions?", r"conditions? to (?:the )?closing", r"regulatory approvals?",
        r"cci approval", r"antitrust", r"hart-scott-rodino", r"hsr act", r"drop[- ]dead date", r"long[- ]stop date",
    ),
    "interim_covenants": (
        r"interim covenants?", r"ordinary course(?: of business)?", r"negative covenants?", r"conduct of (?:the )?business",
        r"restrictive covenants?",
    ),
    "deal_protection": (
        r"no-? ?shop", r"go-? ?shop", r"fiduciary out", r"(?:reverse )?termination fee", r"break(?:-up)? fee",
        r"matching rights?", r"superior (?:proposal|offer)", r"acquisition proposal", r"deal protection",
        r"exclusivity", r"non-?solicitation", r"change (?:of|in) recommendation", r"intervening event",
    ),
}

_PATTERNS = {
    dimension: re.compile(r"\b(?:" + "|".join(keywords) + r")\b", re.I)
    for dimension, keywords in DIMENSION_KEYWORDS.items()
}


def dimension_tags(text: str) -> list[str]:
    return [dimension for dimension in DIMENSIONS if _PATTERNS[dimension].search(text)]


def mentions(text: str, dimension: str) -> bool:
    return bool(_PATTERNS[dimension].search(text))
