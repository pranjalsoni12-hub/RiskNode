"""Prompt budgets for provider-aware context packing.

The provider that serves a call is chosen inside FallbackEngine, after the prompt is built, so
the pipeline asks the engine which provider would serve now and packs to that provider's
limits. If the call then cascades to a smaller provider, the engine raises ContextBudgetError
and the pipeline re-packs to `fits_tokens`.
"""

from __future__ import annotations

from dataclasses import dataclass

import dspy

from app.llm.engine import CHARS_PER_TOKEN, ContextBudgetError, FallbackEngine

__all__ = [
    "CHARS_PER_TOKEN", "ContextBudgetError", "DEFAULT_INPUT_BUDGET", "Limits", "budget_error", "call_limits",
    "estimate_tokens", "input_budget",
]

# For LMs without a FallbackEngine (tests, local models) and providers without configured limits.
DEFAULT_INPUT_BUDGET = 32_000
DEFAULT_OUTPUT_TOKENS = 8_000


@dataclass(frozen=True)
class Limits:
    input_tokens: int
    output_tokens: int


def estimate_tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN


def call_limits(lm: dspy.LM | None = None) -> Limits:
    lm = lm or dspy.settings.lm
    requested = getattr(lm, "kwargs", {}).get("max_tokens")
    engine = getattr(lm, "engine", None)
    if not isinstance(engine, FallbackEngine):
        return Limits(DEFAULT_INPUT_BUDGET, requested or DEFAULT_OUTPUT_TOKENS)
    budget, output = engine.serving_limits(requested)
    return Limits(DEFAULT_INPUT_BUDGET if budget is None else budget, output or requested or DEFAULT_OUTPUT_TOKENS)


def input_budget(lm: dspy.LM | None = None) -> int:
    return call_limits(lm).input_tokens


def budget_error(exc: BaseException) -> ContextBudgetError | None:
    """The ContextBudgetError behind `exc`. DSPy 3.4 wraps engine errors (as LMRateLimitError)
    at its LM boundary, keeping the original as the cause."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, ContextBudgetError):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None
