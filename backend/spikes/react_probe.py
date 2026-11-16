"""Spike: does dspy.ReAct call typed tools correctly on the chain, without any send capability?

    python3 -m spikes.react_probe

Uses fixture gaps for a fake matter. The agent may only read gaps and contacts and create
drafts; the check fails if it invents a recipient or leaves out a gap.
"""

import dspy

from app.llm import build_lm, track_served_by
from spikes._common import load_env

GAPS = {
    "g1": {"item": "Capitalization table", "reason": "checklist class absent from data room"},
    "g2": {"item": "Schedule 3.12 (Material Contracts)", "reason": "referenced in SPA s.3.12 but not provided"},
}
CONTACTS = {"c1": {"name": "Target GC", "role": "general counsel"}}
drafts: list[dict] = []


def get_gaps(matter_id: str) -> dict:
    """Return the open document gaps for a matter, keyed by gap ID."""
    return GAPS if matter_id == "matter-1" else {}


def list_contacts(matter_id: str) -> dict:
    """Return the registered contacts for a matter, keyed by contact ID."""
    return CONTACTS if matter_id == "matter-1" else {}


def create_draft(contact_id: str, gap_ids: list[str], subject: str, body: str) -> str:
    """Create an unsent email draft to a registered contact requesting the given gaps."""
    if contact_id not in CONTACTS:
        return f"error: {contact_id} is not a registered contact"
    unknown = [g for g in gap_ids if g not in GAPS]
    if unknown:
        return f"error: unknown gap IDs {unknown}"
    drafts.append({"contact_id": contact_id, "gap_ids": gap_ids, "subject": subject, "body": body})
    return f"draft {len(drafts)} created (not sent)"


class DraftFollowUps(dspy.Signature):
    """Draft follow-up emails requesting every open document gap for the matter."""

    matter_id: str = dspy.InputField()
    summary: str = dspy.OutputField(desc="Which drafts were created and for which gaps")


def main() -> None:
    load_env()
    try:
        lm = build_lm("public", cache=False)
    except Exception as exc:
        print(f"SKIP: {exc}")
        return

    agent = dspy.ReAct(DraftFollowUps, tools=[get_gaps, list_contacts, create_draft], max_iters=6)
    with dspy.context(lm=lm), track_served_by() as served:
        result = agent(matter_id="matter-1")

    print(f"served by: {served}")
    for key, value in result.trajectory.items():
        print(f"{key}: {str(value)[:200]}")
    covered = {g for draft in drafts for g in draft["gap_ids"]}
    print(f"\ndrafts: {drafts}")
    print("RESULT:", "PASS" if drafts and covered == set(GAPS) else f"FAIL (covered {sorted(covered)})")


if __name__ == "__main__":
    main()
