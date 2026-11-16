"""Retrieval sub-queries per risk dimension.

Each dimension covers several clause families that sit in different parts of an agreement, so
one query per family is retrieved and the results fused. Wording comes from the dimension
descriptions in dspy_eval_engine.py and the keywords in build_eval_groundtruth.py (both in the
project root), extended to the clause families MAUD labels. Phase 3 signatures reuse the same
descriptions. Written once against the val split; never tuned on the gate split.
"""

from __future__ import annotations

DIMENSION_QUERIES: dict[str, tuple[str, ...]] = {
    "material_adverse_change": (
        "definition of Material Adverse Effect or Material Adverse Change on the business, financial condition "
        "or results of operations of the Company",
        "Material Adverse Effect exclusions and carve-outs: changes in general economic conditions, the industry, "
        "law or GAAP, pandemics, acts of war or terrorism, the announcement of the transaction",
        "disproportionate impact on the Company relative to other participants in the industry",
    ),
    "indemnification_and_baskets": (
        "indemnification of Losses by the Seller, basket, deductible, de minimis threshold and cap on liability",
        "survival period of representations and warranties; fundamental representations; exclusive remedy",
    ),
    "representations_and_warranties": (
        "definition of Knowledge: the actual knowledge of executive officers after reasonable inquiry",
        "representations and warranties of the Company qualified by knowledge or by the disclosure schedule",
    ),
    "conditions_precedent": (
        "conditions to the obligations of each party to effect the Merger; closing conditions",
        "accuracy of representations and warranties at the Closing (bring-down) and performance of covenants "
        "as a condition to closing",
        "regulatory approvals, expiration of the HSR Act waiting period, antitrust clearance and no injunction",
        "no Material Adverse Effect has occurred as a condition; outside date or drop dead date for termination",
    ),
    "interim_covenants": (
        "conduct of business pending the Merger in the ordinary course of business consistent with past practice",
        "negative covenants: without Parent's consent the Company shall not issue securities, incur indebtedness, "
        "declare dividends, make acquisitions or capital expenditures",
        "reasonable best efforts or commercially reasonable efforts to obtain regulatory approvals and consummate the Merger",
    ),
    "deal_protection": (
        "no solicitation of Acquisition Proposals (no-shop); non-solicitation of alternative transactions",
        "change of recommendation and fiduciary out for a Superior Proposal or Intervening Event",
        "matching rights: notice period during which Parent may propose to amend the terms before a change of recommendation",
        "termination fee or reverse termination fee payable upon termination; tail period for an Acquisition Proposal",
        "specific performance, remedies and limitations on liability for breach",
    ),
}
