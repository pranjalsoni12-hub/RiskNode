"""CheckedSummary: hop 3 with the StrictExtract pattern (architecture.md section 6).

One attempt; if the deterministic summary check fails, dspy.Refine with the check as reward;
whatever still fails is dropped, and every Red finding left uncited gets a code-written line.
Every sentence returned cites a finding, and every figure in it is in the findings it cites.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import dspy
from dspy.utils.exceptions import AdapterParseError

from rag.signatures import SIDES, WriteExecutiveSummary
from reports.summary_checks import SummaryFinding, check_summary, fail_closed, render

logger = logging.getLogger(__name__)


class CheckedSummary(dspy.Module):
    def __init__(self, attempts: int = 3):
        super().__init__()
        self.write = dspy.Predict(WriteExecutiveSummary)
        self.attempts = attempts

    def forward(self, findings: Sequence[SummaryFinding], client_side: str = SIDES["buy"]):
        digest = "\n".join(f.digest_line() for f in findings)
        try:
            raw = self.write(client_side=client_side, findings=digest).executive_summary or ""
        except AdapterParseError:
            logger.warning("WriteExecutiveSummary reply did not parse; refining")
            raw = ""
        checked = check_summary(raw, findings)
        refined = False
        if not checked.passed:
            refine = dspy.Refine(
                module=self.write, N=self.attempts, threshold=1.0,
                reward_fn=lambda _args, pred: check_summary(pred.executive_summary or "", findings).reward,
            )
            best = refine(client_side=client_side, findings=digest)
            if best is not None:
                again = check_summary(best.executive_summary or "", findings)
                if again.reward > checked.reward:
                    raw, checked, refined = best.executive_summary, again, True
        sentences, dropped = fail_closed(checked, findings)
        if dropped or not checked.passed:
            logger.info("summary check: %s", "; ".join(checked.problems()))
        return dspy.Prediction(
            executive_summary=render(sentences),
            sentences=sentences,
            dropped=dropped,
            raw=raw,
            passed=checked.passed,
            refined=refined,
        )
