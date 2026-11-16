"""Typed DSPy signatures for the three hops (architecture.md section 4).

These three predictors are the only parts of the optimized artifact: GEPA evolves their
instructions, and demos are selected separately (section 13).
"""

from __future__ import annotations

from typing import Literal

import dspy
from pydantic import BaseModel, Field

Rating = Literal["Red", "Amber", "Green"]

DIMENSION_NAMES = {
    "material_adverse_change": "Material Adverse Change",
    "indemnification_and_baskets": "Indemnification & Baskets",
    "representations_and_warranties": "Representations & Warranties",
    "conditions_precedent": "Conditions Precedent",
    "interim_covenants": "Interim Covenants",
    "deal_protection": "Deal Protection",
}

# From the dimension descriptions in the project-root dspy_eval_engine.py, plus Deal Protection.
DIMENSION_BRIEFS = {
    "material_adverse_change": "Definition of Material Adverse Effect/Change, its exclusions (e.g. pandemics, "
    "market or industry changes, changes in law) and disproportionate-impact carve-backs.",
    "indemnification_and_baskets": "Indemnity terms: liability caps, de minimis thresholds, tipping vs. "
    "deductible baskets, survival periods and exclusive-remedy provisions. Exclude D&O indemnification and "
    "insurance of the target's directors and officers; that is not buyer indemnity. For a public target, no "
    "post-closing indemnity is standard market practice and should not be rated Red.",
    "representations_and_warranties": "Key representations, fundamental warranties, the definition of "
    "Knowledge and knowledge qualifiers.",
    "conditions_precedent": "Closing conditions: accuracy of representations (bring-down standard), covenant "
    "performance, regulatory approvals (e.g. antitrust), third-party consents, no-MAE condition, outside date.",
    "interim_covenants": "Restrictions on the target between signing and closing (ordinary course, negative "
    "covenants) and the efforts standard for obtaining approvals.",
    "deal_protection": "No-shop, fiduciary outs, change of recommendation, matching rights, termination and "
    "reverse termination fees, tail periods and remedies such as specific performance.",
}


class Fact(BaseModel):
    statement: str = Field(description="One key term, stated plainly")
    quote: str = Field(description="Verbatim text copied exactly from the cited passage, at least a full clause")
    passage_id: str = Field(description="The passage the quote is copied from, e.g. P3")
    section_ref: str = Field(default="", description="Section number or heading, if shown, e.g. Section 7.5")


class QuestionAnswer(BaseModel):
    question_id: str
    options: list[str] = Field(description="Chosen option texts, copied exactly; empty if the passages don't say")
    passage_id: str = Field(default="", description="Passage the answer is based on")


class RiskFinding(BaseModel):
    rating: Rating
    rationale: str
    fact_ids: list[str] = Field(description="IDs of the facts relied on, e.g. E1")
    recommended_action: str = Field(description="The next diligence or negotiation step for the buyer")
    clause_found: bool


class ExtractFacts(dspy.Signature):
    """Extract the key terms of one risk dimension from passages of a transaction agreement.

    Quote only text that appears verbatim in the cited passage. Answer each question only from
    the passages, choosing option texts exactly as listed (one option unless several may apply);
    leave options empty when the passages do not address the question."""

    dimension_brief: str = dspy.InputField()
    questions: str = dspy.InputField(desc="Deal-point questions with their ids and allowed options")
    passages: str = dspy.InputField(desc="Numbered excerpts [P1], [P2], ... from the agreement")
    facts: list[Fact] = dspy.OutputField()
    answers: list[QuestionAnswer] = dspy.OutputField()


class AssessRisk(dspy.Signature):
    """Rate the buyer's due diligence risk for one dimension from the extracted facts.

    Red: must be resolved before signing, or needs price or contract protection. Amber: needs
    negotiation or further diligence. Green: market terms or no action. Rely on reference
    guidance only when its jurisdiction matches the deal. If no clause was found, rate the gap."""

    dimension: str = dspy.InputField()
    jurisdiction: str = dspy.InputField()
    facts: str = dspy.InputField(desc="Verified facts, each with an id like E1 and a verbatim quote")
    guidance: str = dspy.InputField(desc="Reference commentary with its jurisdiction; may be empty")
    finding: RiskFinding = dspy.OutputField()


class WriteExecutiveSummary(dspy.Signature):
    """Write a short Tier 1 executive summary for the buyer from the findings alone.

    End every sentence with the finding ids it relies on, like [F2]. Cover every Red finding.
    Introduce no fact that is not in the findings."""

    findings: str = dspy.InputField(desc="One line per finding: id, rating, dimension, rationale, action")
    executive_summary: str = dspy.OutputField()
