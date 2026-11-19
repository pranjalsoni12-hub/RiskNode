"""Report assembly from stored data only; no LLM call happens here.

`store_report` snapshots an analysis when it finishes: the checked summary with its [F#] tags
resolved to finding IDs, and the Missing Documents Schedule as of then. `load_report` builds
the six sections; documents uploaded after the analysis are left out, and reviewer actions
(Verify, Overrule, Flag) are read live.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime

from app.schemas import (
    AnswerOut, DocumentOut, FactOut, FindingOut, GapOut, MatrixRowOut, MatterProfile, ModuleOut, ProtectionGroupOut,
    ReportOut, ReviewOut, SummarySentenceOut, TriageOut,
)
from ingestion.classify import DOC_TYPES, analysed
from rag.signatures import DIMENSION_NAMES
from reports.gaps import AGREEMENT_TYPES, SCHEDULE_CATEGORY, detect_gaps
from reports.matrix import build_matrix
from reports.protection import PROTECTIONS

SECTIONS = (
    ("scope", "Scope & Documents Reviewed"),
    ("summary", "Executive Summary"),
    ("matrix", "Priority Issues Matrix"),
    ("modules", "Module Breakdowns"),
    ("missing-documents", "Missing Documents Schedule"),
    ("assumptions", "Assumptions & Limitations"),
)

FIXED_ASSUMPTIONS = (
    "This report is an automated first-pass review prepared to support qualified counsel. It is not legal "
    "advice and does not replace a review of the full documents.",
    "Findings cover only the documents listed under Scope & Documents Reviewed, as uploaded. Anything outside "
    "them, including schedules that were not provided, is not reflected.",
    "Every quote is verbatim and has been checked against the uploaded text at the stated location. Extracted "
    "statements that could not be verified were discarded rather than shown.",
    "Ratings: Red must be resolved before signing or needs price or contract protection; Amber needs "
    "negotiation or further diligence; Green is market or needs no action.",
    "Every Executive Summary sentence cites the finding it relies on, and every figure in it appears in that "
    "finding. Sentences that failed this check were removed.",
)
_REVIEW_STATUS = {"verify": "verified", "overrule": "overruled", "flag": "flagged"}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def agreement_document_ids(conn: sqlite3.Connection, matter_id: str) -> list[str] | None:
    """The transaction agreements the six-dimension analysis reads, or None to read every analysed
    document (no recognised agreement). Ancillary contracts (an MSA, a facility agreement) stay
    indexed for diligence but are never quoted as transaction-agreement terms."""
    rows = conn.execute("SELECT id, doc_type, scope FROM documents WHERE matter_id = ? ORDER BY created_at",
                        (matter_id,)).fetchall()
    ids = [r["id"] for r in rows if r["doc_type"] in AGREEMENT_TYPES and analysed(r["doc_type"], r["scope"])]
    return ids or None


def document_out(conn: sqlite3.Connection, row) -> DocumentOut:
    chunks = conn.execute("SELECT COUNT(*) FROM chunks WHERE document_id = ?", (row["id"],)).fetchone()[0]
    scope = agreement_document_ids(conn, row["matter_id"])
    return DocumentOut(id=row["id"], filename=row["filename"], data_class=row["data_class"], doc_type=row["doc_type"],
                       doc_type_label=DOC_TYPES.get(row["doc_type"], row["doc_type"]), scope=row["scope"],
                       scope_reason=row["scope_reason"], chunks=chunks,
                       analysed=analysed(row["doc_type"], row["scope"]) and (scope is None or row["id"] in scope))


def matter_profile(matter) -> MatterProfile:
    return MatterProfile.model_validate_json(matter["profile_json"]) if matter["profile_json"] else MatterProfile()


def finding_out(row, questions: Mapping[str, str]) -> FindingOut:
    facts = json.loads(row["facts_json"])
    return FindingOut(
        id=row["id"], dimension=row["dimension"], dimension_name=DIMENSION_NAMES[row["dimension"]],
        rating=row["rating"], rationale=row["rationale"], recommended_action=row["recommended_action"],
        clause_found=bool(row["clause_found"]),
        facts=[FactOut(id=f"E{i}", **{k: f[k] for k in ("statement", "quote", "document_id", "start", "end", "section_ref")})
               for i, f in enumerate(facts, 1)],
        fact_ids=json.loads(row["fact_ids_json"]),
        answers=deal_points(json.loads(row["answers_json"]), questions),
        certified=bool(row["certified"]),
    )


def deal_points(answers: Sequence[dict], questions: Mapping[str, str]) -> list[AnswerOut]:
    """One row per display label. MAUD asks some points twice (a Y/N and a dropdown variant) whose
    labels match once the dataset suffixes are stripped; the answer with options wins."""
    rows: dict[str, AnswerOut] = {}
    for a in answers:
        label = questions.get(a["question_id"], "")
        key = label.casefold() or a["question_id"]
        if key not in rows or (a["options"] and not rows[key].options):
            rows[key] = AnswerOut(question_id=a["question_id"], question=label, options=a["options"])
    return list(rows.values())


def store_report(conn: sqlite3.Connection, *, matter_id: str, job_id: str, prediction, finding_ids: Sequence[str],
                 now: float, today: date | None = None) -> str:
    """Insert the report row inside the caller's transaction. Finding numbers are 1-based positions."""
    sentences = [
        {"text": s.text, "finding_ids": [finding_ids[n - 1] for n in s.findings if 0 < n <= len(finding_ids)],
         "generated": s.generated}
        for s in prediction.summary_sentences
    ]
    documents = [dict(r) for r in conn.execute("SELECT * FROM documents WHERE matter_id = ?", (matter_id,))]
    matter = conn.execute("SELECT * FROM matters WHERE id = ?", (matter_id,)).fetchone()
    gaps = [g.as_dict() for g in detect_gaps(documents, today, jurisdiction=matter["jurisdiction"],
                                               profile=matter_profile(matter).model_dump())]
    checks = {"summary_raw": prediction.summary_raw, "summary_passed": prediction.summary_passed,
              "summary_dropped": prediction.summary_dropped,
              "side_guards": {r.dimension: list(getattr(r, "guards", [])) for r in prediction.dimensions}}
    report_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO reports (id, matter_id, job_id, summary_json, summary_dropped, gaps_json, checks_json, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (report_id, matter_id, job_id, json.dumps(sentences), prediction.summary_dropped, json.dumps(gaps),
         json.dumps(checks), now),
    )
    return report_id


def latest_report_id(conn: sqlite3.Connection, matter_id: str) -> str | None:
    row = conn.execute("SELECT id FROM reports WHERE matter_id = ? ORDER BY created_at DESC LIMIT 1", (matter_id,)).fetchone()
    return row["id"] if row else None


def _review(conn: sqlite3.Connection, finding_id: str) -> ReviewOut | None:
    row = conn.execute("SELECT * FROM hil_events WHERE finding_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                       (finding_id,)).fetchone()
    if row is None:
        return None
    return ReviewOut(status=_REVIEW_STATUS[row["action"]], corrected_value=row["corrected_value"], reason=row["reason"])


def triage_out(conn: sqlite3.Connection, finding_id: str) -> TriageOut | None:
    row = conn.execute("SELECT * FROM finding_triage WHERE finding_id = ?", (finding_id,)).fetchone()
    if row is None:
        return None
    return TriageOut(finding_id=finding_id, protection=row["protection"],
                     include_in_disclosure=bool(row["include_in_disclosure"]), note=row["note"])


def shown_in(report_format: str, rating: str, protection: str | None) -> tuple[bool, bool]:
    """(in the matrix, has a module) for one finding under a report format. Red-flag shows only
    Red findings and deal breakers; hybrid gives Green findings a matrix row but no module."""
    flagged = rating == "Red" or protection == "walk_away"
    if report_format == "red_flag":
        return flagged, flagged
    if report_format == "hybrid":
        return True, flagged or rating == "Amber"
    return True, True


def assumptions(matter, reviewed: Sequence[DocumentOut], excluded: Sequence[DocumentOut], findings: Sequence,
                summary_removed: int, generated: int, gaps: Sequence[GapOut]) -> list[str]:
    lines = list(FIXED_ASSUMPTIONS)
    lines.append(f"Market guidance was limited to the deal's jurisdiction ({matter['jurisdiction']}) and general commentary.")
    if excluded:
        lines.append(f"{_plural(len(excluded), 'uploaded document')} outside the due diligence scope "
                     f"{'was' if len(excluded) == 1 else 'were'} excluded: {', '.join(d.filename for d in excluded)}.")
    dropped_facts = sum(f["dropped_facts"] for f in findings)
    dropped_answers = sum(f["dropped_answers"] for f in findings)
    if dropped_facts or dropped_answers:
        lines.append(f"{_plural(dropped_facts, 'extracted statement')} and {_plural(dropped_answers, 'deal-point answer')} "
                     "were discarded because they could not be verified against the documents.")
    if summary_removed:
        lines.append(f"{_plural(summary_removed, 'draft summary sentence')} {'was' if summary_removed == 1 else 'were'} "
                     "removed for lacking a supporting finding or figure.")
    if generated:
        lines.append(f"{_plural(generated, 'summary line')} {'was' if generated == 1 else 'were'} written directly from "
                     "the findings so that every Red finding is covered.")
    missing = [DIMENSION_NAMES[f["dimension"]] for f in findings if not f["clause_found"]]
    if missing:
        lines.append(f"No clause was found for: {', '.join(missing)}. The documents may not address the topic, or it may "
                     "sit in a document that was not provided.")
    uncertified = sum(not f["certified"] for f in findings)
    if uncertified:
        was, has = ("was", "has") if uncertified == 1 else ("were", "have")
        lines.append(f"{_plural(uncertified, 'finding')} {was} produced while the primary review model was unavailable "
                     f"and {has} not passed its quality gate; review with particular care.")
    omitted = [g.item for g in gaps if g.status == "omitted_from_public_filing"]
    if omitted:
        lines.append(f"Schedules omitted from the public filing were not available ({', '.join(omitted)}); "
                     "representations qualified by them could not be checked against them.")
    if not reviewed:
        lines.append("No in-scope documents were reviewed.")
    return lines


def _gap_out(g: Mapping) -> GapOut:
    # Reports stored before checklist v2 have no category: their gaps belong to the deal documents.
    return GapOut(item=g["item"], kind=g["kind"], status=g["status"], detail=g["detail"], document=g["document"],
                  references=g["references"], outreach_eligible=g["outreach"],
                  category=g.get("category", SCHEDULE_CATEGORY), category_name=g.get("category_name") or "Deal documents",
                  workstream=g.get("workstream", "legal"))


def load_report(conn: sqlite3.Connection, report_id: str, questions: Mapping[str, str],
                report_format: str | None = None) -> ReportOut | None:
    report = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    if report is None:
        return None
    matter = conn.execute("SELECT * FROM matters WHERE id = ?", (report["matter_id"],)).fetchone()
    report_format = report_format or matter_profile(matter).report_format
    documents = [document_out(conn, d) for d in conn.execute(
        "SELECT * FROM documents WHERE matter_id = ? AND created_at <= ? ORDER BY created_at",
        (report["matter_id"], report["created_at"]))]
    findings = conn.execute("SELECT * FROM findings WHERE job_id = ? ORDER BY position", (report["job_id"],)).fetchall()
    number = {f["id"]: f["position"] for f in findings}
    triage = {f["id"]: triage_out(conn, f["id"]) for f in findings}
    shown = {f["id"]: shown_in(report_format, f["rating"], triage[f["id"]] and triage[f["id"]].protection)
             for f in findings}
    in_matrix = {fid for fid, (row, _) in shown.items() if row}
    with_module = {fid for fid, (_, module) in shown.items() if module}

    sentences = [
        SummarySentenceOut(text=s["text"], finding_ids=s["finding_ids"], finding_numbers=[number[i] for i in s["finding_ids"]],
                           generated=s["generated"])
        for s in json.loads(report["summary_json"])
        if report_format == "full" or set(s["finding_ids"]) & in_matrix  # red-flag: only sentences about what it shows
    ]
    modules = [ModuleOut(**finding_out(f, questions).model_dump(), number=f["position"], review=_review(conn, f["id"]),
                         triage=triage[f["id"]])
               for f in findings if f["id"] in with_module]
    matrix = [MatrixRowOut(finding_id=r.finding_id, number=r.number, dimension_name=r.dimension_name, rating=r.rating,
                           issue=r.issue, action=r.action, protection=triage[r.finding_id] and triage[r.finding_id].protection)
              for r in build_matrix(findings) if r.finding_id in in_matrix]
    recommendations = [
        ProtectionGroupOut(protection=p, label=label, finding_ids=ids)
        for p, label in PROTECTIONS.items() if p != "none"
        for ids in [[r.finding_id for r in matrix if r.protection == p]] if ids
    ]
    gaps = [_gap_out(g) for g in json.loads(report["gaps_json"])]
    reviewed = [d for d in documents if d.scope == "in_scope"]
    excluded = [d for d in documents if d.scope == "out_of_scope"]
    lines = assumptions(matter, reviewed, excluded, findings, report["summary_dropped"],
                        sum(s.generated for s in sentences), gaps)
    if report_format != "full":
        hidden = len(findings) - len(with_module)
        lines.append(("This is a red-flag report: only Red findings and deal breakers are shown"
                      if report_format == "red_flag" else
                      "This is a hybrid report: Green findings appear in the matrix without a module breakdown")
                     + f" ({_plural(hidden, 'finding')} without a module).")
    return ReportOut(
        id=report["id"], matter_id=report["matter_id"], analysis_id=report["job_id"], created_at=report["created_at"],
        matter_name=matter["name"], jurisdiction=matter["jurisdiction"], format=report_format,
        documents_reviewed=reviewed, documents_excluded=excluded,
        executive_summary=sentences, summary_sentences_removed=report["summary_dropped"],
        matrix=matrix, recommendations=recommendations, modules=modules, missing_documents=gaps, assumptions=lines,
    )


def report_date(report: ReportOut) -> str:
    return datetime.fromtimestamp(report.created_at).strftime("%d %B %Y")  # the server's local date
