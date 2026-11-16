"""Offline tests for the brevity, tool economy and prompt length metrics."""

import dspy
import pytest
from dspy.utils import DummyLM

from evals.brevity import deterministic_brevity, judge_brevity, word_budget
from evals.prompt_length import (
    LengthPenalty,
    attach_instruction_stats,
    instruction_stats,
    prompt_length_gate,
    with_length_penalty,
)
from evals.tool_economy import score_tool_economy

FINDINGS = [
    {"id": "F1", "rating": "Red", "issue": "MAE definition omits pandemic carve-out"},
    {"id": "F2", "rating": "Amber", "issue": "Indemnity cap at 10% of price"},
    {"id": "F3", "rating": "Green", "issue": "Ordinary-course covenant is market"},
]
TIGHT = (
    "Red: the MAE definition has no pandemic carve-out (F1); negotiate one before signing. "
    "Amber: indemnity is capped at 10% of price (F2); seek a fundamental-warranty carve-out."
)
BLOATED = (
    "It is important to note that, overall, this comprehensive review identified various issues. "
    "In order to fully understand the position, it is important to note that the MAE definition "
    "may potentially omit a pandemic carve-out, which could possibly be a concern for the buyer. "
) * 3


# --- brevity -------------------------------------------------------------------------------

def test_word_budget_scales_with_findings_and_caps():
    assert word_budget(0, 0) == 60
    assert word_budget(1, 1) == 110
    assert word_budget(20, 20) == 400


def test_tight_summary_scores_full_marks():
    check = deterministic_brevity(TIGHT, n_red=1, n_amber=1)
    assert check.score == 1.0 and check.feedback == ""


def test_bloated_summary_is_penalized_with_actionable_feedback():
    check = deterministic_brevity(BLOATED, n_red=1, n_amber=1)
    assert check.score < 0.3
    assert "Over budget" in check.feedback
    assert "'it is important to note' x6" in check.feedback
    assert check.hedges == 6 and check.repeated_phrases


def test_judge_spans_must_be_verbatim_and_score_is_the_stricter_part():
    def fake_judge(**_):
        return dspy.Prediction(
            bloated_spans=["seek a fundamental-warranty carve-out", "a span the summary never contained"],
            brevity_score=0.7,
            critique="Drop the second recommendation.",
        )

    result = judge_brevity(TIGHT, FINDINGS, judge=fake_judge)
    assert result.verified_spans == ["seek a fundamental-warranty carve-out"]
    assert result.rejected_spans == ["a span the summary never contained"]
    assert result.score == pytest.approx(0.7)  # judge is stricter than the deterministic 1.0
    assert "Drop the second recommendation." in result.feedback


def test_judge_cannot_rescue_a_bloated_summary():
    result = judge_brevity(BLOATED, FINDINGS, judge=lambda **_: dspy.Prediction(bloated_spans=[], brevity_score=1.0, critique=""))
    assert result.score == result.deterministic.score < 0.3


def test_judge_score_is_clamped():
    result = judge_brevity(TIGHT, FINDINGS, judge=lambda **_: dspy.Prediction(bloated_spans=[], brevity_score=3.0, critique=""))
    assert result.judge_score == 1.0


# --- tool economy --------------------------------------------------------------------------

TOOLS = {"get_gaps", "list_contacts", "create_draft"}


def trajectory(*steps):
    """steps: (tool_name, args, observation)."""
    out = {}
    for i, (name, args, observation) in enumerate(steps):
        out |= {f"thought_{i}": "", f"tool_name_{i}": name, f"tool_args_{i}": args, f"observation_{i}": observation}
    return out


GAPS = ("get_gaps", {"matter_id": "m1"}, "{'g1': ..., 'g2': ...}")
CONTACTS = ("list_contacts", {"matter_id": "m1"}, "{'c1': ...}")
FINISH = ("finish", {}, "Completed.")


def draft(contact, gaps, observation="draft 1 created (not sent)"):
    return ("create_draft", {"contact_id": contact, "gap_ids": gaps, "subject": "s", "body": "b"}, observation)


def score(*steps, optimal=3):
    return score_tool_economy(trajectory(*steps), allowed_tools=TOOLS, optimal_calls=optimal)


def test_optimal_run_scores_one():
    result = score(GAPS, CONTACTS, draft("c1", ["g1", "g2"]), FINISH)
    assert result.score == 1.0 and result.finished


def test_hallucinated_tool_zeroes_the_score():
    result = score(GAPS, CONTACTS, ("send_email", {"to": "x"}, "Execution error in send_email: ..."), FINISH)
    assert result.score == 0.0 and result.hallucinated == ["send_email"]


def test_redundant_call_costs_redundancy_and_excess():
    result = score(GAPS, GAPS, CONTACTS, draft("c1", ["g1", "g2"]), FINISH)
    assert result.redundant == 1 and result.excess == 1
    assert result.score == pytest.approx(1 - 0.15 - 0.05)


def test_backtracking_split_drafts_to_one_contact():
    result = score(GAPS, CONTACTS, draft("c1", ["g1"]), draft("c1", ["g2"]), FINISH)
    assert result.backtracking == 1
    assert result.score == pytest.approx(1 - 0.10 - 0.05)


def test_invalid_arguments_and_missing_finish():
    result = score(GAPS, CONTACTS, draft("c9", ["g1", "g2"], "error: c9 is not a registered contact"), draft("c1", ["g1", "g2"]))
    assert result.invalid_args == 1 and not result.finished
    assert result.score == pytest.approx(1 - 0.10 - 0.05 - 0.10)


def test_parses_a_real_dspy_react_trajectory():
    def get_gaps(matter_id: str) -> dict:
        """Open gaps."""
        return {"g1": "cap table"}

    answers = [
        {"next_thought": "Look up gaps.", "next_tool_name": "get_gaps", "next_tool_args": {"matter_id": "m1"}},
        {"next_thought": "Done.", "next_tool_name": "finish", "next_tool_args": {}},
        {"reasoning": "One gap found.", "summary": "g1 open"},
    ]
    agent = dspy.ReAct("matter_id -> summary", tools=[get_gaps], max_iters=3)
    with dspy.context(lm=DummyLM(answers), adapter=dspy.ChatAdapter()):
        result = agent(matter_id="m1")

    economy = score_tool_economy(result.trajectory, allowed_tools={"get_gaps"}, optimal_calls=1)
    assert economy.calls == 1 and economy.finished and economy.score == 1.0


# --- prompt length -------------------------------------------------------------------------

class Short(dspy.Signature):
    """Label the clause."""

    clause: str = dspy.InputField()
    label: str = dspy.OutputField()


def test_instruction_stats_counts_tokens_and_rule_lines():
    program = dspy.Predict(Short.with_instructions("Label the clause.\n- Always cite.\n- Never guess.\nMust be terse."))
    tokens, rules = instruction_stats(program)
    assert tokens == pytest.approx(len(program.signature.instructions) / 4, abs=1)
    assert rules == 3


def test_length_penalty_never_outweighs_one_correct_example():
    n = 20
    penalty = LengthPenalty(valset_size=n, cap_tokens=2000)
    assert penalty.max_penalty == pytest.approx(0.025)
    assert penalty(10_000) == penalty(2000) == pytest.approx(0.025)

    def mean_score(correct, tokens):
        return sum((1.0 if i < correct else 0.0) - penalty(tokens) for i in range(n)) / n

    assert mean_score(15, tokens=2000) > mean_score(14, tokens=1)    # accuracy wins over length
    assert mean_score(15, tokens=300) > mean_score(15, tokens=1500)  # equal accuracy: shorter wins


def test_penalized_metric_reads_prediction_stats_and_adds_feedback():
    def base(gold, pred, trace=None, pred_name=None, pred_trace=None):
        return dspy.Prediction(score=1.0, feedback="Correct.")

    metric = with_length_penalty(base, valset_size=10, cap_tokens=1000, rule_line_threshold=2)
    program = dspy.Predict(Short.with_instructions("- Always cite.\n- Never guess.\n- Must be terse.\n" + "x" * 1996))
    pred = attach_instruction_stats(program, dspy.Prediction(label="mac"))

    out = metric(dspy.Example(label="mac"), pred)
    assert out.score == pytest.approx(1.0 - 0.05 * min(pred.instruction_tokens, 1000) / 1000)
    assert "Correct." in out.feedback and "3 rule-style lines" in out.feedback


def test_penalized_metric_accepts_float_metrics():
    metric = with_length_penalty(lambda *a: 0.5, valset_size=10, cap_tokens=100)
    pred = dspy.Prediction(label="x", instruction_tokens=100, instruction_rule_lines=0)
    assert metric(dspy.Example(), pred).score == pytest.approx(0.45)


def test_missing_instruction_stats_fails_loudly():
    metric = with_length_penalty(lambda *a: 1.0, valset_size=10, cap_tokens=100)
    with pytest.raises(ValueError, match="attach_instruction_stats"):
        metric(dspy.Example(), dspy.Prediction(label="x"))


@pytest.mark.parametrize(
    "challenger, gain, passed",
    [(1250, 0.0, True), (1300, 1.9, False), (1300, 2.0, True)],
)
def test_prompt_length_gate(challenger, gain, passed):
    assert prompt_length_gate(challenger, 1000, gain)[0] is passed
