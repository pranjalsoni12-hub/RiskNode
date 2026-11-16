"""Tool economy of the dspy.ReAct outreach agent (architecture.md section 9b).

Scores one trajectory against the fixture's optimal number of tool calls. A hallucinated tool
zeroes the score; redundant calls, backtracking, invalid arguments, excess calls and a missing
`finish` each cost points.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

FINISH = "finish"
PENALTY_REDUNDANT = 0.15
PENALTY_BACKTRACK = 0.10
PENALTY_INVALID = 0.10
PENALTY_EXCESS = 0.05
PENALTY_NO_FINISH = 0.10


@dataclass(frozen=True)
class ToolCall:
    index: int
    name: str
    args: dict[str, Any]
    observation: str

    @property
    def failed(self) -> bool:
        # dspy.ReAct reports exceptions as "Execution error in <tool>: ..."; RiskNode tools
        # report rejected input (unknown gap or contact IDs) as "error: ...".
        return self.observation.startswith(("Execution error in", "error:"))


def parse_trajectory(trajectory: Mapping[str, Any]) -> list[ToolCall]:
    calls = []
    index = 0
    while f"tool_name_{index}" in trajectory:
        calls.append(
            ToolCall(
                index=index,
                name=str(trajectory[f"tool_name_{index}"]),
                args=dict(trajectory.get(f"tool_args_{index}") or {}),
                observation=str(trajectory.get(f"observation_{index}", "")),
            )
        )
        index += 1
    return calls


@dataclass(frozen=True)
class ToolEconomyResult:
    score: float
    calls: int
    hallucinated: list[str]
    redundant: int
    backtracking: int
    invalid_args: int
    excess: int
    finished: bool
    feedback: str


def score_tool_economy(
    trajectory: Mapping[str, Any],
    *,
    allowed_tools: Collection[str],
    optimal_calls: int,
    write_tool: str = "create_draft",
    items_arg: str = "gap_ids",
    recipient_arg: str = "contact_id",
) -> ToolEconomyResult:
    calls = parse_trajectory(trajectory)
    finished = any(c.name == FINISH for c in calls)
    work = [c for c in calls if c.name != FINISH]

    hallucinated = [c.name for c in work if c.name not in allowed_tools]
    seen: set[tuple[str, str]] = set()
    drafted_items: set[str] = set()
    drafted_recipients: set[str] = set()
    redundant = backtracking = invalid = 0

    for call in work:
        if call.name not in allowed_tools:
            continue
        key = (call.name, json.dumps(call.args, sort_keys=True, default=str))
        if key in seen:
            redundant += 1
            continue
        seen.add(key)
        if call.failed:
            invalid += 1
            continue
        if call.name == write_tool:
            items = {str(i) for i in call.args.get(items_arg) or []}
            recipient = str(call.args.get(recipient_arg))
            if items & drafted_items or recipient in drafted_recipients:
                backtracking += 1
            drafted_items |= items
            drafted_recipients.add(recipient)

    excess = max(0, len(work) - optimal_calls)
    if hallucinated:
        score = 0.0
    else:
        score = max(
            0.0,
            1.0
            - PENALTY_REDUNDANT * redundant
            - PENALTY_BACKTRACK * backtracking
            - PENALTY_INVALID * invalid
            - PENALTY_EXCESS * excess
            - (0.0 if finished else PENALTY_NO_FINISH),
        )

    notes = []
    if hallucinated:
        notes.append(f"Called tools that don't exist: {sorted(set(hallucinated))}. Use only {sorted(allowed_tools)}.")
    if redundant:
        notes.append(f"{redundant} repeated call(s) with identical arguments; reuse earlier observations.")
    if backtracking:
        notes.append(f"{backtracking} draft(s) re-covered a gap or contact already drafted; group gaps per contact once.")
    if invalid:
        notes.append(f"{invalid} call(s) failed on invalid arguments; use IDs returned by earlier tools.")
    if excess:
        notes.append(f"{len(work)} tool calls where {optimal_calls} suffice.")
    if not finished:
        notes.append("Run ended without calling finish.")

    return ToolEconomyResult(
        score=score,
        calls=len(work),
        hallucinated=hallucinated,
        redundant=redundant,
        backtracking=backtracking,
        invalid_args=invalid,
        excess=excess,
        finished=finished,
        feedback=" ".join(notes) or "Economical: every call was necessary.",
    )
