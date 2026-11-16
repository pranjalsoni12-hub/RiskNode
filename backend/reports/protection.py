"""The protection a reviewer assigns a finding at triage (journey step 6).

The instruments follow the reference materials: Khaitan's recommendation buckets (conditions
precedent and subsequent, specific representations, specific indemnities, price adjustments) and
Nilaya's remedy table (escrow, warranty subject to disclosure, walk-away). The order is the
order of "Recommendations by protection" in the report: deal breakers first.
"""

from __future__ import annotations

PROTECTIONS = {
    "walk_away": "Walk-away (deal breaker)",
    "cp": "Condition precedent",
    "cs": "Condition subsequent",
    "specific_warranty": "Specific representation and warranty",
    "specific_indemnity": "Specific indemnity",
    "price_adjustment": "Purchase price adjustment",
    "escrow": "Escrow or holdback",
    "disclosure": "Disclosure against the warranties",
    "none": "No protection needed",
}
