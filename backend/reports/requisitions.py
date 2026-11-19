"""Data-room coverage (journey step 3) and the requisition list, the final RFI/DDQ (step 9).

Everything here is code: no LLM writes or sends a requisition. Generation is idempotent. It
upserts by key, never reopens a closed request, and moves an open or sent request to `received`
once an upload satisfies it. Schedules omitted from a public filing are never requested.

Requisitions go to the other side, so their text must not carry the buyer's assessment: the guard
rejects rating words, protection terms, and passages copied from a finding's rationale, action
or quotes (the same rule as the Phase 7 outreach guards).
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import uuid
from collections.abc import Sequence
from datetime import date

from app.schemas import ChecklistCategoryOut, ChecklistItemOut, RequisitionOut
from reports.assemble import matter_profile
from reports.gaps import coverage, load_checklist, lookback_text, normalize_jurisdiction, schedule_gaps

HIGH_PRIORITY = {"transaction_agreement", "disclosure_schedule", "charter_documents", "capitalization_table",
                 "share_title", "material_contracts_schedule", "litigation_schedule", "financial_statements"}
GENERATED_SOURCES = ("checklist", "schedule", "expired")
OTHER = {"id": "other", "name": "Other", "workstream": "legal"}
FINDING_CATEGORY = "deal_documents"
EXPORT_COLUMNS = ("No.", "Domain", "Workstream", "Request", "Reference", "Priority", "Status")
STATUS_LABELS = {"open": "Open", "sent": "Sent", "answered": "Answered", "received": "Received",
                 "not_provided": "Not provided", "closed": "Closed"}

_RATING_WORDS = re.compile(r"\b(?:Red|Amber|Green)\b|\b(?:red|amber|green)[- ]flag(?:ged)?\b|\brated\b")
_PROTECTION_WORDS = re.compile(r"\b(?:indemnit(?:y|ies)|escrow|holdback|price\s+adjustment|walk[- ]away|deal[- ]breaker|"
                               r"condition\s+precedent|condition\s+subsequent|valuation|purchase\s+price)\b", re.I)
SHINGLE = 8  # words in a row shared with a finding counts as copying it


def _matter_documents(conn: sqlite3.Connection, matter_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM documents WHERE matter_id = ? ORDER BY created_at", (matter_id,))]


# Checklist items whose request names the deal's materiality threshold (checklists/standard_dd.yaml
# stays the user's to tune, so the mapping lives here).
MATERIALITY_ITEMS = frozenset({"material_contracts_schedule"})


def format_amount(amount: float, currency: str | None) -> str:
    """'INR 50,00,000' (lakh grouping for rupees), 'USD 5,000,000' otherwise; paise or cents only
    when the amount has them."""
    whole, cents = divmod(round(amount * 100), 100)
    digits = str(whole)
    if (currency or "").upper() == "INR" and len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            head, groups = head[:-2], [head[-2:], *groups]
        digits = ",".join([head, *groups, tail]) if head else ",".join([*groups, tail])
    else:
        digits = f"{whole:,}"
    text = f"{digits}.{cents:02d}" if cents else digits
    return f"{currency.upper()} {text}" if currency else text


def _request_text(item: dict, profile: dict) -> str:
    # Item names keep their own casing ("Registrar of Companies filings", "FC-GPR ...").
    details = [lookback_text(item, profile)]
    if item["id"] in MATERIALITY_ITEMS and profile.get("materiality_amount"):
        details.append(format_amount(profile["materiality_amount"], profile.get("currency")))
    detail = "; ".join(d for d in details if d)
    return f"Please provide: {item['name']}{f' ({detail})' if detail else ''}."


def _template_core(text: str) -> str:
    """A generated request without its trailing '(...)' details, to tell template text from edits."""
    return re.sub(r"\s*\([^()]*\)\.?$|\.$", "", text.strip())


def checklist_view(conn: sqlite3.Connection, matter, today: date | None = None) -> list[ChecklistCategoryOut]:
    profile = matter_profile(matter).model_dump()
    documents = _matter_documents(conn, matter["id"])
    statuses = {st.item["id"]: st for st in coverage(documents, today, jurisdiction=matter["jurisdiction"], profile=profile)}
    disclosure_gap = next((g for g in schedule_gaps(documents) if "Disclosure" in g.item), None)
    out = []
    for category in load_checklist().categories:
        items = []
        for item in category["items"]:
            st = statuses[item["id"]]
            status, detail = st.status, None
            if st.status == "expired":
                detail = f"Expired on {st.expired_on.isoformat()}"
            elif st.status == "manual":
                detail = "Not detectable from titles; track it as a requisition"
            if item["id"] == "disclosure_schedule" and disclosure_gap and st.status != "not_applicable":
                status, detail = ("missing" if disclosure_gap.status == "missing" else st.status), disclosure_gap.detail
            items.append(ChecklistItemOut(id=item["id"], name=item["name"], status=status, documents=st.documents,
                                          detail=detail, lookback=lookback_text(item, profile),
                                          stage=item.get("stage", "diligence")))
        out.append(ChecklistCategoryOut(id=category["id"], name=category["name"], workstream=category["workstream"],
                                        items=items))
    return out


def desired_requisitions(conn: sqlite3.Connection, matter, today: date | None = None) -> dict[str, dict]:
    """key -> requisition fields, for everything the matter is currently missing."""
    profile = matter_profile(matter).model_dump()
    documents = _matter_documents(conn, matter["id"])
    out: dict[str, dict] = {}
    schedules = schedule_gaps(documents)
    for g in schedules:
        if g.status != "missing":  # omitted from a public filing: nothing to request
            continue
        sections = ", ".join(g.references[:25]) + (" and others" if len(g.references) > 25 else "")
        out[g.key] = dict(category=g.category, category_name=g.category_name, workstream=g.workstream, priority="high",
                          text=g.request or f"Please provide the {g.item} for sections {sections}.", reference=g.document,
                          source="schedule")
    disclosure_listed = any("Disclosure" in g.item for g in schedules)
    us = normalize_jurisdiction(matter["jurisdiction"]) == "US"
    for st in coverage(documents, today, jurisdiction=matter["jurisdiction"], profile=profile):
        item = st.item
        if item.get("stage", "diligence") != "diligence":
            continue  # deal papers the buyer already holds, or closing deliverables: not requested from the target
        # US deals: the disclosure-schedule representation the document supports.
        common = dict(category=item["_category"], category_name=item["_category_name"], workstream=item["_workstream"],
                      reference=item.get("rep") if us else None)
        if st.status in ("missing", "manual"):
            if item["id"] == "disclosure_schedule" and disclosure_listed:
                continue
            out[f"checklist:{item['id']}"] = dict(common, source="checklist", text=_request_text(item, profile),
                                                  priority="high" if item["id"] in HIGH_PRIORITY else "normal")
        elif st.status == "expired":
            out[f"expired:{item['id']}"] = dict(
                common, source="expired", priority="high",
                text=f"Please provide a current version of: {item['name']}. The version provided "
                     f"({', '.join(st.documents)}) expired on {st.expired_on.isoformat()}.")
    return out


def generate(conn: sqlite3.Connection, matter, now: float, today: date | None = None) -> tuple[int, int, int]:
    """(created, received, unchanged). Runs inside the caller's transaction."""
    desired = desired_requisitions(conn, matter, today)
    existing = {r["key"]: r for r in conn.execute("SELECT * FROM requisitions WHERE matter_id = ?", (matter["id"],))}
    created = received = unchanged = 0
    for key, fields in desired.items():
        if key in existing:
            row = existing[key]
            # A profile change (threshold, look-back) refreshes open generated text, never counsel's edits.
            if (row["source"] in GENERATED_SOURCES and row["status"] == "open" and row["text"] != fields["text"]
                    and _template_core(row["text"]) == _template_core(fields["text"])):
                conn.execute("UPDATE requisitions SET text = ?, updated_at = ? WHERE id = ?", (fields["text"], now, row["id"]))
            unchanged += 1
            continue
        conn.execute(
            "INSERT INTO requisitions (id, matter_id, key, category, category_name, workstream, priority, text, reference,"
            " source, finding_id, status, note, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'open', NULL, ?, ?)",
            (uuid.uuid4().hex, matter["id"], key, fields["category"], fields["category_name"], fields["workstream"],
             fields["priority"], fields["text"], fields["reference"], fields["source"], now, now),
        )
        created += 1
    for key, row in existing.items():
        if row["source"] in GENERATED_SOURCES and key not in desired and row["status"] in ("open", "sent"):
            conn.execute("UPDATE requisitions SET status = 'received', updated_at = ? WHERE id = ?", (now, row["id"]))
            received += 1
    return created, received, unchanged


def guard_problems(conn: sqlite3.Connection, matter_id: str, text: str) -> list[str]:
    """Why a requisition text can't go to the other side (empty when it can)."""
    problems = []
    if _RATING_WORDS.search(text):
        problems.append("it mentions a risk rating")
    if _PROTECTION_WORDS.search(text):
        problems.append("it mentions a protection, price or valuation term")
    words = re.findall(r"\w+", text.lower())
    shingles = {" ".join(words[i : i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}
    if shingles:
        for f in conn.execute("SELECT rationale, recommended_action, facts_json FROM findings WHERE matter_id = ?", (matter_id,)):
            source = " ".join([f["rationale"], f["recommended_action"], *(x["quote"] for x in json.loads(f["facts_json"]))])
            source_words = re.findall(r"\w+", source.lower())
            if shingles & {" ".join(source_words[i : i + SHINGLE]) for i in range(len(source_words) - SHINGLE + 1)}:
                problems.append("it copies text from a finding or a quoted clause")
                break
    return problems


def _category_order() -> dict[str, int]:
    order = {c["id"]: i for i, c in enumerate(load_checklist().categories)}
    order[OTHER["id"]] = len(order)
    return order


def list_requisitions(conn: sqlite3.Connection, matter_id: str) -> list[RequisitionOut]:
    order = _category_order()
    rows = sorted(conn.execute("SELECT * FROM requisitions WHERE matter_id = ?", (matter_id,)),
                  key=lambda r: (order.get(r["category"], len(order)), {"high": 0, "normal": 1, "low": 2}[r["priority"]],
                                 r["created_at"], r["key"]))
    return [RequisitionOut(id=r["id"], number=i, category=r["category"], category_name=r["category_name"],
                           workstream=r["workstream"], priority=r["priority"], text=r["text"], reference=r["reference"],
                           source=r["source"], finding_id=r["finding_id"], status=r["status"], note=r["note"],
                           updated_at=r["updated_at"])
            for i, r in enumerate(rows, 1)]


def export_rows(requisitions: Sequence[RequisitionOut]) -> list[list[str]]:
    """Only what may go to the other side: no finding id, note, source or assessment."""
    return [[str(r.number), r.category_name, r.workstream.capitalize(), r.text, r.reference or "",
             r.priority.capitalize(), STATUS_LABELS[r.status]] for r in requisitions]


def to_csv(requisitions: Sequence[RequisitionOut]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    writer.writerows(export_rows(requisitions))
    return buffer.getvalue()
