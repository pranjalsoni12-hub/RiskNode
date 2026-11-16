"""Provider-aware context packing (architecture.md section 4, "Select" and "Isolate").

Retrieved children arrive in rank order. Each is expanded to its parent section when the parent
fits the remaining budget, and otherwise kept as the child alone, so a tight budget (Groq) packs
precise children instead of truncating a parent mid-clause. Questions are split into batches when
one call can't hold their prompt overhead or their answers.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import dspy

from app.llm.budget import Limits, estimate_tokens
from retrieval.matter_index import Hit

MARGIN = 0.95                    # pack to 95% of the budget: the estimate is 4 characters per token
MIN_CONTEXT_TOKENS = 1_000       # below this, split the questions rather than starve the context
OUTPUT_RESERVE_TOKENS = 1_200    # facts and hidden reasoning, before any question answers
OUTPUT_TOKENS_PER_QUESTION = 60


@dataclass(frozen=True)
class Passage:
    pid: str
    document_id: str
    start: int
    end: int
    text: str


def render_passage(pid: str, text: str) -> str:
    return f"[{pid}]\n{text}"


def render_passages(passages: Sequence[Passage]) -> str:
    return "\n\n".join(render_passage(p.pid, p.text) for p in passages)


def pack(hits: Sequence[Hit], budget_tokens: int) -> list[Passage]:
    passages: list[Passage] = []
    taken: dict[str, list[tuple[int, int]]] = {}
    used = 0

    def overlaps(doc: str, start: int, end: int) -> bool:
        return any(a < end and start < b for a, b in taken.get(doc, ()))

    for h in hits:
        if overlaps(h.document_id, h.start, h.end):
            continue  # already covered by a packed parent or child
        candidates = [(h.start, h.end, h.text)]
        if not overlaps(h.document_id, h.parent_start, h.parent_end):
            candidates.insert(0, (h.parent_start, h.parent_end, h.parent_text))
        pid = f"P{len(passages) + 1}"
        for start, end, text in candidates:
            cost = estimate_tokens(render_passage(pid, text)) + 1
            if used + cost <= budget_tokens:
                passages.append(Passage(pid, h.document_id, start, end, text))
                taken.setdefault(h.document_id, []).append((start, end))
                used += cost
                break
    return passages


def render_questions(questions: Sequence[dict]) -> str:
    if not questions:
        return "(none for this dimension: extract facts only)"
    lines = []
    for q in questions:
        options = " ; ".join(f'"{o}"' for o in q["options"])
        lines.append(f"{q['id']} | {q['text']} | {'any of' if q['multi'] else 'one of'}: {options}")
    return "\n".join(lines)


def prompt_overhead(predictor: dspy.Predict, **inputs) -> int:
    """Estimated tokens of the rendered prompt for these inputs (instructions, demos, fields)."""
    adapter = dspy.settings.adapter or dspy.ChatAdapter()
    messages = adapter.format(predictor.signature, predictor.demos, inputs)
    return estimate_tokens("".join(str(m.get("content", "")) for m in messages))


def plan_batches(
    questions: Sequence[dict], limits: Limits, overhead: Callable[[Sequence[dict]], int]
) -> list[tuple[list[dict], int]]:
    """[(questions, context budget)] so each call fits the serving provider's input and output."""
    per_call = max(1, (limits.output_tokens - OUTPUT_RESERVE_TOKENS) // OUTPUT_TOKENS_PER_QUESTION)
    pending = [list(questions[i : i + per_call]) for i in range(0, len(questions), per_call)] or [[]]
    planned = []
    while pending:
        batch = pending.pop(0)
        context = int(MARGIN * limits.input_tokens) - overhead(batch)
        if context < MIN_CONTEXT_TOKENS and len(batch) > 1:
            half = len(batch) // 2
            pending[:0] = [batch[:half], batch[half:]]
            continue
        planned.append((batch, max(0, context)))
    return planned
