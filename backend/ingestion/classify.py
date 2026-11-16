"""Deterministic document-type and scope classification on upload (architecture.md section 2).

No LLM is involved, so a private document never leaves the machine to be classified. The title
area (the first 4,000 characters) is matched against known document types; the earliest match
wins, because agreements routinely mention other agreements in their recitals.

The target's existing shareholder and investor agreements are diligence documents: in scope, and
counted against the checklist, but not indexed for the transaction-agreement analysis (D1). The
classifier can't tell them from a draft shareholders' agreement for the deal itself, so every
uploaded one is treated as the target's existing agreement.
"""

from __future__ import annotations

import re

TITLE_CHARS = 4_000

# In scope for diligence, but never part of the transaction-agreement analysis.
DILIGENCE_ONLY = frozenset({"shareholders_agreement", "investor_rights_agreement"})

DOC_TYPES = {
    "merger_agreement": "Merger agreement", "share_purchase_agreement": "Share purchase agreement",
    "asset_purchase_agreement": "Asset purchase agreement", "disclosure_schedule": "Disclosure schedule",
    "financial_statements": "Financial statements", "shareholders_agreement": "Shareholders' agreement (existing)",
    "investor_rights_agreement": "Investor rights agreement (existing)",
    "transition_services_agreement": "Transition services agreement", "post_closing_document": "Post-closing document",
    "unknown": "Other",
}

# (doc_type, in_scope, pattern)
_TYPES: tuple[tuple[str, bool, str], ...] = (
    ("shareholders_agreement", True, r"\b(?:share|stock)holders?['’]?\s+agreement\b"),
    ("investor_rights_agreement", True, r"\binvestors?['’]?\s+rights\s+agreement\b"),
    ("transition_services_agreement", False, r"\btransition(?:al)?\s+services?\s+agreement\b"),
    ("post_closing_document", False, r"\bpost[-\s]?(?:closing|completion)\s+(?:adjustment|integration|statement|undertakings?)\b"
                                     r"|\bearn[-\s]?out\s+statement\b|\bcompletion\s+accounts\b"),
    ("merger_agreement", True, r"\b(?:agreement\s+and\s+plan|plan\s+and\s+agreement)\s+of\s+(?:merger|amalgamation)\b"
                               r"|\bmerger\s+agreement\b|\bscheme\s+of\s+arrangement\b"),
    ("share_purchase_agreement", True, r"\b(?:share|stock|securities)\s+(?:purchase|subscription)\s+agreement\b"),
    ("asset_purchase_agreement", True, r"\b(?:asset|business)\s+(?:purchase|transfer)\s+agreement\b"),
    ("disclosure_schedule", True, r"\bdisclosure\s+(?:schedule|letter)\b"),
    ("financial_statements", True, r"\b(?:audited\s+)?financial\s+statements\b|\bbalance\s+sheet\b"),
)
_COMPILED = tuple((t, ok, re.compile(p, re.I)) for t, ok, p in _TYPES)

OUT_OF_SCOPE_REASON = (
    "RiskNode covers the due diligence phase only; transition services agreements and post-closing documents "
    "are excluded from analysis."
)


def analysed(doc_type: str, scope: str) -> bool:
    """Whether a document feeds the transaction-agreement analysis (and so is indexed)."""
    return scope == "in_scope" and doc_type not in DILIGENCE_ONLY


def classify(filename: str, text: str) -> tuple[str, str, str | None]:
    """(doc_type, scope, scope_reason). Unrecognized documents stay in scope as `unknown`."""
    head = f"{filename}\n{text[:TITLE_CHARS]}"
    earliest = None
    for doc_type, in_scope, pattern in _COMPILED:
        m = pattern.search(head)
        if m and (earliest is None or m.start() < earliest[0]):
            earliest = (m.start(), doc_type, in_scope)
    if earliest is None:
        return "unknown", "in_scope", None
    _, doc_type, in_scope = earliest
    return doc_type, ("in_scope" if in_scope else "out_of_scope"), (None if in_scope else OUT_OF_SCOPE_REASON)
