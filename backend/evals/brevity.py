"""Executive Summary verbosity penalty (architecture.md section 9a).

The score is the minimum of a strict LLM judge and a deterministic anchor, so either can fail a
bloated summary. Coverage (every Red present, every claim linked to a finding) is checked
elsewhere and blocks on its own; brevity never compensates for a missing issue.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import dspy

WORD_BUDGET_BASE = 60
WORD_BUDGET_PER_RED = 30
WORD_BUDGET_PER_AMBER = 20
WORD_BUDGET_CAP = 400

FILLER_PHRASES = (
    "it is important to note",
    "it should be noted",
    "it is worth noting",
    "it is worth mentioning",
    "please note",
    "as mentioned",
    "as noted above",
    "in conclusion",
    "in summary",
    "to summarize",
    "overall",
    "comprehensive",
    "robust",
    "various",
    "in order to",
    "a number of",
    "due to the fact that",
    "at this point in time",
    "it is crucial",
    "plays a crucial role",
    "needless to say",
    "it goes without saying",
)
_HEDGE_STACK = re.compile(r"\b(?:may|might|could)\s+(?:potentially|possibly|perhaps|conceivably)\b", re.I)
_WORD = re.compile(r"[A-Za-z0-9$%][\w$%.,'’-]*")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


class JudgeSummaryBrevity(dspy.Signature):
    """Judge whether a due diligence Executive Summary meets Tier 1 law firm brevity.
    Flag every span that adds no information: filler, restatement, hedging, throat-clearing,
    or detail that belongs in the module breakdowns. Score 1.0 only if every sentence carries
    a distinct finding or recommended action."""

    executive_summary: str = dspy.InputField()
    findings_digest: str = dspy.InputField(desc="One line per finding: ID, rating, issue")
    bloated_spans: list[str] = dspy.OutputField(desc="Verbatim spans copied from the summary that add no information")
    brevity_score: float = dspy.OutputField(desc="0.0 (bloated) to 1.0 (every sentence earns its place)")
    critique: str = dspy.OutputField(desc="Concrete edits that would make the summary tighter")


def word_budget(n_red: int, n_amber: int) -> int:
    return min(WORD_BUDGET_CAP, WORD_BUDGET_BASE + WORD_BUDGET_PER_RED * n_red + WORD_BUDGET_PER_AMBER * n_amber)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'").replace("“", '"').replace("”", '"')).strip().lower()


@dataclass(frozen=True)
class BrevityCheck:
    score: float
    words: int
    budget: int
    filler: dict[str, int]
    hedges: int
    repeated_phrases: list[str]
    avg_sentence_words: float
    feedback: str


def deterministic_brevity(summary: str, n_red: int, n_amber: int) -> BrevityCheck:
    words = _WORD.findall(summary)
    budget = word_budget(n_red, n_amber)
    lowered = _normalize(summary)

    filler = {p: n for p in FILLER_PHRASES if (n := len(re.findall(rf"\b{re.escape(p)}\b", lowered)))}
    hedges = len(_HEDGE_STACK.findall(summary))
    tokens = [w.lower().strip(".,") for w in words]
    six_grams = Counter(" ".join(tokens[i : i + 6]) for i in range(len(tokens) - 5))
    repeated = sorted(g for g, n in six_grams.items() if n > 1)
    sentences = [s for s in _SENTENCE_END.split(summary.strip()) if s]
    avg_sentence = len(words) / len(sentences) if sentences else 0.0

    over_ratio = max(0, len(words) - budget) / budget
    penalty = (
        min(0.5, over_ratio)
        + min(0.3, 0.05 * sum(filler.values()))
        + min(0.15, 0.05 * hedges)
        + min(0.2, 0.05 * len(repeated))
        + (0.1 if avg_sentence > 30 else 0.0)
    )

    notes = []
    if len(words) > budget:
        notes.append(f"Over budget by {len(words) - budget} words ({len(words)}/{budget}).")
    if filler:
        notes.append("Filler: " + ", ".join(f"'{p}' x{n}" for p, n in filler.items()) + ".")
    if hedges:
        notes.append(f"{hedges} stacked hedge(s) such as 'may potentially'.")
    if repeated:
        notes.append(f"Repeated phrasing: '{repeated[0]}'" + (f" and {len(repeated) - 1} more." if len(repeated) > 1 else "."))
    if avg_sentence > 30:
        notes.append(f"Sentences average {avg_sentence:.0f} words; split or cut.")

    return BrevityCheck(
        score=max(0.0, 1.0 - penalty),
        words=len(words),
        budget=budget,
        filler=filler,
        hedges=hedges,
        repeated_phrases=repeated,
        avg_sentence_words=avg_sentence,
        feedback=" ".join(notes),
    )


@dataclass(frozen=True)
class BrevityResult:
    score: float
    deterministic: BrevityCheck
    judge_score: float
    verified_spans: list[str]
    rejected_spans: list[str] = field(default_factory=list)
    feedback: str = ""


def findings_digest(findings: Sequence[Mapping[str, str]]) -> str:
    return "\n".join(f"{f['id']} | {f['rating']} | {f['issue']}" for f in findings)


def judge_brevity(
    summary: str,
    findings: Sequence[Mapping[str, str]],
    *,
    judge: Callable[..., dspy.Prediction] | None = None,
) -> BrevityResult:
    """Score a summary. Run inside dspy.context(lm=<JUDGE_MODEL lm>); `judge` is injectable for tests."""
    ratings = Counter(f["rating"].lower() for f in findings)
    check = deterministic_brevity(summary, ratings["red"], ratings["amber"])

    verdict = (judge or dspy.Predict(JudgeSummaryBrevity))(
        executive_summary=summary, findings_digest=findings_digest(findings)
    )
    normalized_summary = _normalize(summary)
    spans = [s for s in (verdict.bloated_spans or []) if s.strip()]
    verified = [s for s in spans if _normalize(s) in normalized_summary]
    rejected = [s for s in spans if s not in verified]
    judge_score = min(1.0, max(0.0, float(verdict.brevity_score)))

    parts = [check.feedback]
    if verified:
        parts.append("Cut: " + "; ".join(f"'{s}'" for s in verified) + ".")
    if verdict.critique:
        parts.append(verdict.critique.strip())
    return BrevityResult(
        score=min(judge_score, check.score),
        deterministic=check,
        judge_score=judge_score,
        verified_spans=verified,
        rejected_spans=rejected,
        feedback=" ".join(p for p in parts if p),
    )
