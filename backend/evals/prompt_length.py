"""Anti-bloat length penalty for the GEPA metric (architecture.md section 13).

GEPA scores its validation set through dspy.Evaluate, which calls the metric with no trace, so
the metric can't read a candidate's instructions from the trace. Instead the pipeline reports
its own instruction size on every prediction (`attach_instruction_stats`) and
`with_length_penalty` reads it from there.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass

import dspy

CHARS_PER_TOKEN = 4
RULE_LINE = re.compile(r"^\s*(?:[-*•]|\d+[.)]|(?:always|never|must|do not|don't|ensure)\b)", re.I | re.M)


def text_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def instruction_stats(module: dspy.Module) -> tuple[int, int]:
    """Total instruction tokens and rule-style lines across all predictors."""
    instructions = [predictor.signature.instructions for _, predictor in module.named_predictors()]
    return sum(text_tokens(i) for i in instructions), sum(len(RULE_LINE.findall(i)) for i in instructions)


def attach_instruction_stats(module: dspy.Module, prediction: dspy.Prediction) -> dspy.Prediction:
    """Called at the end of RiskPipeline.forward so every prediction carries its program's size."""
    prediction.instruction_tokens, prediction.instruction_rule_lines = instruction_stats(module)
    return prediction


@dataclass(frozen=True)
class LengthPenalty:
    valset_size: int
    cap_tokens: int

    @property
    def max_penalty(self) -> float:
        # Under half of one example's worth (1/N): any accuracy difference outweighs length.
        return 0.5 / self.valset_size

    def __call__(self, tokens: int) -> float:
        return self.max_penalty * min(tokens, self.cap_tokens) / self.cap_tokens


def _score_and_feedback(result) -> tuple[float, str]:
    if isinstance(result, (int, float)):
        return float(result), ""
    return float(result["score"]), result.get("feedback") or ""


def with_length_penalty(
    metric: Callable,
    *,
    valset_size: int,
    cap_tokens: int,
    rule_line_threshold: int = 12,
) -> Callable:
    """Wrap a GEPA feedback metric so equal-accuracy candidates are ranked shorter-first."""
    penalty = LengthPenalty(valset_size=valset_size, cap_tokens=cap_tokens)

    def penalized(gold, pred, trace=None, pred_name=None, pred_trace=None):
        tokens = pred.get("instruction_tokens") if hasattr(pred, "get") else None
        if tokens is None:
            raise ValueError("Prediction lacks instruction_tokens; RiskPipeline.forward must call attach_instruction_stats")
        score, feedback = _score_and_feedback(metric(gold, pred, trace, pred_name, pred_trace))
        cost = penalty(tokens)

        note = f"Instructions total {tokens} tokens (length penalty {cost:.4f})."
        rules = pred.get("instruction_rule_lines") or 0
        if rules > rule_line_threshold:
            note += f" {rules} rule-style lines: merge overlapping rules into consolidated guidance."
        return dspy.Prediction(score=score - cost, feedback=f"{feedback} {note}".strip())

    return penalized


def prompt_length_gate(challenger_tokens: int, champion_tokens: int, macro_f1_gain_points: float) -> tuple[bool, str]:
    """Gate criterion: no more than 1.25x the champion's instructions unless macro-F1 gains 2+ points."""
    limit = 1.25 * champion_tokens
    if challenger_tokens <= limit:
        return True, f"{challenger_tokens} tokens within {limit:.0f}"
    if macro_f1_gain_points >= 2.0:
        return True, f"{challenger_tokens} tokens over {limit:.0f}, allowed by a {macro_f1_gain_points:.1f}-point gain"
    return False, f"{challenger_tokens} tokens over {limit:.0f} without a 2-point macro-F1 gain"
