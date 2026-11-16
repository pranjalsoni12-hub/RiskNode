"""Spike: the smallest real GEPA run on the certified model, to measure tokens per metric call.

    python3 -m spikes.gepa_probe

Uses a toy clause-labelling task with public, synthetic text. Prints lineage (parents), scores
and tokens spent, so the nightly GEPA budget in architecture.md section 13 can be sized.
"""

import os
from typing import Literal

import dspy

from app.llm import build_pinned_lm, default_ledger
from spikes._common import SPIKE_VAR_DIR, load_env

CLAUSES = [
    ("Company Material Adverse Effect excludes changes in general economic conditions.", "mac"),
    ("Buyer may terminate if a Material Adverse Effect has occurred and is continuing.", "mac"),
    ("Seller shall indemnify Buyer for Losses exceeding the Basket of $500,000.", "indemnity"),
    ("Indemnifiable Losses are capped at 10% of the Purchase Price.", "indemnity"),
    ("Until Closing, the Company shall conduct its business in the ordinary course.", "covenant"),
    ("The Company shall not incur Indebtedness above $1,000,000 before Closing.", "covenant"),
    ("Closing is conditioned on expiry of the HSR Act waiting period.", "condition"),
    ("The obligation to close requires all Required Consents to be obtained.", "condition"),
]


class LabelClause(dspy.Signature):
    """Label the M&A clause by risk dimension."""

    clause: str = dspy.InputField()
    label: Literal["mac", "indemnity", "covenant", "condition"] = dspy.OutputField()


def metric(gold, pred, trace=None, pred_name=None, pred_trace=None):
    correct = pred.label == gold.label
    feedback = "Correct." if correct else f"Expected {gold.label!r} but got {pred.label!r} for: {gold.clause}"
    return dspy.Prediction(score=float(correct), feedback=feedback)


def main() -> None:
    load_env()
    certified = os.environ.get("CERTIFIED_MODEL", "gemini")
    try:
        task_lm = build_pinned_lm(certified, cache=False)
        reflection_lm = build_pinned_lm(certified, temperature=1.0, max_tokens=8000, cache=False)
    except Exception as exc:
        print(f"SKIP: {exc}")
        return

    examples = [dspy.Example(clause=c, label=l).with_inputs("clause") for c, l in CLAUSES]
    ledger = default_ledger()
    _, tokens_before = ledger.usage_today(certified)

    optimizer = dspy.GEPA(
        metric=metric,
        max_metric_calls=24,
        reflection_lm=reflection_lm,
        track_stats=True,
        log_dir=str(SPIKE_VAR_DIR / "gepa_probe"),
        num_threads=1,
    )
    with dspy.context(lm=task_lm):
        optimized = optimizer.compile(dspy.Predict(LabelClause), trainset=examples[:4], valset=examples[4:])

    _, tokens_after = ledger.usage_today(certified)
    results = optimized.detailed_results
    spent = tokens_after - tokens_before
    print(f"candidates: {len(results.candidates)}  parents: {results.parents}")
    print(f"val scores: {results.val_aggregate_scores}")
    print(f"metric calls: {results.total_metric_calls}  tokens on {certified}: {spent}")
    if results.total_metric_calls:
        print(f"~{spent / results.total_metric_calls:.0f} tokens per metric call on this toy task")
    print(f"best instruction:\n{optimized.signature.instructions}")


if __name__ == "__main__":
    main()
