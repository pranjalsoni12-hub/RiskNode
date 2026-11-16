"""StrictExtract: a cheap first attempt, then dspy.Refine only when the deterministic reward fails.

dspy.Refine forces temperature 1.0 on every attempt, so it is never the first attempt
(architecture.md section 4). The reward is 1.0 only when every quote verifies against the
packed passages and every answer names a known question and only its listed options. Whatever
still fails after Refine is dropped and counted; nothing unverified is returned.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

import dspy
from dspy.utils.exceptions import AdapterParseError

from datasets.align import normalize_with_map
from rag.context import Passage, render_passages, render_questions
from rag.quotes import verify_quote
from rag.signatures import ExtractFacts

logger = logging.getLogger(__name__)


def _get(item, key, default=None):
    return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)


def _norm(text: str) -> str:
    return normalize_with_map(text)[0]


@dataclass
class Checked:
    facts: list[dict] = field(default_factory=list)
    answers: list[dict] = field(default_factory=list)
    dropped_facts: int = 0
    dropped_answers: int = 0

    @property
    def reward(self) -> float:
        total = len(self.facts) + len(self.answers) + self.dropped_facts + self.dropped_answers
        return 1.0 if total == 0 else (len(self.facts) + len(self.answers)) / total


def check(pred, passages: Sequence[Passage], questions: Sequence[dict]) -> Checked:
    by_pid = {p.pid: p for p in passages}
    by_qid = {q["id"]: q for q in questions}
    out = Checked()

    for fact in _get(pred, "facts", None) or []:
        quote = _get(fact, "quote", "") or ""
        cited = by_pid.get(str(_get(fact, "passage_id", "")).strip().strip("[]"))
        # The cited passage first; a quote from another packed passage is still verbatim context.
        order = ([cited] if cited else []) + [p for p in passages if p is not cited]
        for passage in order:
            span = verify_quote(quote, passage.text, passage.start)
            if span:
                out.facts.append({
                    "statement": _get(fact, "statement", ""),
                    "quote": passage.text[span[0] - passage.start : span[1] - passage.start],
                    "document_id": passage.document_id,
                    "start": span[0],
                    "end": span[1],
                    "section_ref": _get(fact, "section_ref", "") or "",
                })
                break
        else:
            out.dropped_facts += 1

    seen = set()
    for answer in _get(pred, "answers", None) or []:
        q = by_qid.get(str(_get(answer, "question_id", "")).strip())
        chosen = list(_get(answer, "options", None) or [])
        canonical = {_norm(o): o for o in q["options"]} if q else {}
        mapped = [canonical.get(_norm(str(o))) for o in chosen]
        if q is None or q["id"] in seen or None in mapped or (not q["multi"] and len(mapped) > 1):
            out.dropped_answers += 1
            continue
        seen.add(q["id"])
        out.answers.append({"question_id": q["id"], "options": sorted(set(mapped))})
    return out


class StrictExtract(dspy.Module):
    def __init__(self, attempts: int = 3):
        super().__init__()
        self.extract = dspy.Predict(ExtractFacts)
        self.attempts = attempts

    def forward(self, *, dimension_brief: str, questions: Sequence[dict], passages: Sequence[Passage]):
        kwargs = {
            "dimension_brief": dimension_brief,
            "questions": render_questions(questions),
            "passages": render_passages(passages),
        }
        try:
            checked = check(self.extract(**kwargs), passages, questions)
        except AdapterParseError:  # e.g. a reply cut off mid-JSON: a failed attempt, so Refine
            logger.warning("ExtractFacts reply did not parse; refining")
            checked = Checked(dropped_facts=1)
        refined = False
        if checked.reward < 1.0:
            refine = dspy.Refine(
                module=self.extract, N=self.attempts, threshold=1.0,
                reward_fn=lambda _args, pred: check(pred, passages, questions).reward,
            )
            best = refine(**kwargs)
            if best is not None:
                again = check(best, passages, questions)
                if again.reward > checked.reward:
                    checked, refined = again, True
        return dspy.Prediction(
            facts=checked.facts,
            answers=checked.answers,
            dropped_facts=checked.dropped_facts,
            dropped_answers=checked.dropped_answers,
            reward=checked.reward,
            refined=refined,
        )
