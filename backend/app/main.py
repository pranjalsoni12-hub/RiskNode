"""FastAPI app: matters, uploads, analyses, findings, reports, HIL feedback and triage, data-room
coverage, requisitions, outreach to the target and the deal memory (precedents).

    .venv/bin/python -m uvicorn app.main:app --port 8000      # from backend/; loads RiskNode_Workspace/.env

`create_app(services)` takes injectable services so tests run offline.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse

from app.analysis import Services, analysed_data_classes, run_analysis
from app.auth import admin_token_valid
from app.schemas import (
    AnalysisOut, AnalysisProgress, ChecklistCategoryOut, DataClassIn, DocumentContextOut, DocumentOut, FeedbackIn,
    FeedbackOut, FindingOut, GenerateOut, LatestAnalysisOut, MatterIn, MatterListItemOut, MatterOut, MatterPatch,
    OutreachConfigOut, OutreachDraftOut, OutreachIn, OutreachSendIn, OutreachSendOut, PrecedentOut, ReportFormat,
    ReportOut, RequisitionIn, RequisitionOut, RequisitionPatch, TriageIn, TriageOut,
)
from datasets.build_question_catalog import display_question, load_catalog
from db import connect
from ingestion.classify import analysed, classify
from ingestion.tag import DIMENSIONS
import outreach
from reports import precedents
from reports import requisitions as rq
from reports.assemble import document_out, finding_out, latest_report_id, load_report, matter_profile
from reports.render import render_html, render_requisitions_html
from retrieval.matter_index import close_matter, expire_matters, index_document, sweep_orphans

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MIN_TEXT_CHARS = 200
MAX_QUOTE_CHARS = 4_000      # the longest span the context route returns
CONTEXT_CHARS = 600          # characters shown either side of it
_PUBLIC_ERRORS = {"RateLimitError": "LLM capacity is exhausted for now; retry later.",
                  "ContextBudgetError": "LLM capacity is exhausted for now; retry later."}
DEFAULT_FRONTEND_URL = "http://localhost:3000"


def cors_origins(value: str | None) -> list[str]:
    """Browser origins allowed to call the API: FRONTEND_URL, comma-separated, exact origins only.

    The frontend proxies /api server-side, so browsers normally never call the API directly; this
    is the second line. A wildcard is refused rather than quietly opening the API to every site.
    """
    origins = [o.strip().rstrip("/") for o in (value or DEFAULT_FRONTEND_URL).split(",") if o.strip()]
    for origin in origins:
        parts = urlsplit(origin)
        if parts.scheme not in ("http", "https") or not parts.hostname or "*" in origin or parts.path or parts.query:
            raise ValueError(f"FRONTEND_URL entry {origin!r} is not an exact http(s) origin")
    return origins


def extract_text(filename: str, data: bytes) -> str:
    name = filename.lower()
    if name.endswith((".txt", ".md")):
        return data.decode("utf-8", errors="replace")
    if name.endswith(".pdf"):
        import fitz  # PyMuPDF, local: uploads are never sent to a parsing service

        # Ligature glyphs come out as one character ("ﬁnancial"), which defeats title patterns and quotes.
        flags = fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_PRESERVE_LIGATURES
        with fitz.open(stream=data, filetype="pdf") as pdf:
            return "\n\n".join(page.get_text(flags=flags) for page in pdf)
    raise HTTPException(415, "Upload a .txt, .md or .pdf file")


def context_window(text: str, start: int, end: int) -> tuple[str, str]:
    """Up to CONTEXT_CHARS either side of a span, trimmed to whole words."""
    lo, hi = max(0, start - CONTEXT_CHARS), min(len(text), end + CONTEXT_CHARS)
    before, after = text[lo:start], text[end:hi]
    if lo > 0 and " " in before:
        before = before[before.index(" ") + 1 :]
    if hi < len(text) and " " in after:
        after = after[: after.rindex(" ")]
    return before, after


def create_app(services: Services) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app):
        conn = connect(services.db_path)
        try:
            expire_matters(conn, services.qdrant)
            sweep_orphans(conn, services.qdrant)
        finally:
            conn.close()
        yield

    app = FastAPI(title="RiskNode", lifespan=lifespan)
    # No credentials and no Authorization header cross-origin: the browser never holds the admin token.
    app.add_middleware(CORSMiddleware, allow_origins=cors_origins(os.environ.get("FRONTEND_URL")),
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Content-Type"],
                       allow_credentials=False, max_age=600)
    questions = {q["id"]: display_question(q["text"]) for q in load_catalog()}

    def db():
        return connect(services.db_path)

    def matter_or_404(conn, matter_id: str):
        row = conn.execute("SELECT * FROM matters WHERE id = ?", (matter_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "matter not found")
        return row

    def open_matter_or_409(conn, matter_id: str):
        matter = matter_or_404(conn, matter_id)
        if matter["status"] != "open":
            raise HTTPException(409, "matter is closed")
        return matter

    def matter_out(conn, row) -> MatterOut:
        docs = conn.execute("SELECT * FROM documents WHERE matter_id = ? ORDER BY created_at", (row["id"],)).fetchall()
        return MatterOut(id=row["id"], name=row["name"], jurisdiction=row["jurisdiction"], org_region=row["org_region"],
                         status=row["status"], created_at=row["created_at"], profile=matter_profile(row),
                         documents=[document_out(conn, d) for d in docs])

    def analysis_out(row) -> AnalysisOut:
        result = json.loads(row["result_json"]) if row["result_json"] else {}
        error = None
        if row["error"]:
            kind = row["error"].split(":", 1)[0]
            error = _PUBLIC_ERRORS.get(kind, "The analysis failed.")
        if row["progress_json"]:
            progress = AnalysisProgress.model_validate_json(row["progress_json"])
        else:  # not started yet, or run before progress was recorded
            stage = {"queued": "queued", "running": "extracting", "done": "done", "failed": "failed"}[row["status"]]
            done = len(DIMENSIONS) if row["status"] == "done" else 0
            progress = AnalysisProgress(stage=stage, dimensions_done=done, dimensions_total=len(DIMENSIONS))
        return AnalysisOut(id=row["id"], matter_id=row["matter_id"], status=row["status"], error=error,
                           executive_summary=result.get("executive_summary"), finding_ids=result.get("finding_ids", []),
                           report_id=result.get("report_id"), progress=progress)

    def latest_job(conn, matter_id: str):
        return conn.execute("SELECT * FROM job_queue WHERE matter_id = ? AND kind = 'analysis' ORDER BY created_at DESC,"
                            " rowid DESC LIMIT 1", (matter_id,)).fetchone()

    def report_or_404(conn, report_id: str, report_format: str | None = None) -> ReportOut:
        report = load_report(conn, report_id, questions, report_format)
        if report is None:
            raise HTTPException(404, "report not found")
        return report

    def finding_or_404(conn, finding_id: str):
        finding = conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone()
        if finding is None:
            raise HTTPException(404, "finding not found")
        return finding

    def requisition_out(conn, matter_id: str, requisition_id: str) -> RequisitionOut:
        return next(r for r in rq.list_requisitions(conn, matter_id) if r.id == requisition_id)

    def guard_or_422(conn, matter_id: str, text: str) -> None:
        problems = rq.guard_problems(conn, matter_id, text)
        if problems:
            raise HTTPException(422, "A requisition goes to the other side, so it can't be sent because "
                                     + "; ".join(problems) + ".")

    # --- matters ---------------------------------------------------------------------------

    @app.get("/matters", response_model=list[MatterListItemOut])
    def list_matters():
        conn = db()
        try:
            out = []
            for m in conn.execute("SELECT * FROM matters ORDER BY created_at DESC"):
                docs = conn.execute("SELECT scope FROM documents WHERE matter_id = ?", (m["id"],)).fetchall()
                job = latest_job(conn, m["id"])
                latest = None
                if job is not None:
                    result = json.loads(job["result_json"]) if job["result_json"] else {}
                    latest = LatestAnalysisOut(id=job["id"], status=job["status"], report_id=result.get("report_id"))
                out.append(MatterListItemOut(id=m["id"], name=m["name"], jurisdiction=m["jurisdiction"], status=m["status"],
                                             created_at=m["created_at"], documents=len(docs),
                                             in_scope_documents=sum(d["scope"] == "in_scope" for d in docs),
                                             latest_analysis=latest))
            return out
        finally:
            conn.close()

    @app.post("/matters", response_model=MatterOut, status_code=201)
    def create_matter(body: MatterIn):
        conn = db()
        try:
            now = time.time()
            matter_id = uuid.uuid4().hex
            expires = now + body.expires_in_days * 86400 if body.expires_in_days else None
            with conn:
                conn.execute(
                    "INSERT INTO matters (id, name, jurisdiction, org_region, created_at, expires_at, profile_json)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (matter_id, body.name, body.jurisdiction.upper(), body.org_region.upper() if body.org_region else None,
                     now, expires, body.profile.model_dump_json()),
                )
            return matter_out(conn, matter_or_404(conn, matter_id))
        finally:
            conn.close()

    @app.get("/matters/{matter_id}", response_model=MatterOut)
    def get_matter(matter_id: str):
        conn = db()
        try:
            return matter_out(conn, matter_or_404(conn, matter_id))
        finally:
            conn.close()

    @app.patch("/matters/{matter_id}", response_model=MatterOut)
    def patch_matter(matter_id: str, body: MatterPatch):
        conn = db()
        try:
            open_matter_or_409(conn, matter_id)
            with conn:
                if body.name is not None:
                    conn.execute("UPDATE matters SET name = ? WHERE id = ?", (body.name, matter_id))
                if body.profile is not None:
                    conn.execute("UPDATE matters SET profile_json = ? WHERE id = ?", (body.profile.model_dump_json(), matter_id))
            return matter_out(conn, matter_or_404(conn, matter_id))
        finally:
            conn.close()

    @app.delete("/matters/{matter_id}", response_model=MatterOut)
    def delete_matter(matter_id: str):
        conn = db()
        try:
            matter_or_404(conn, matter_id)
            close_matter(conn, services.qdrant, matter_id)
            return matter_out(conn, matter_or_404(conn, matter_id))
        finally:
            conn.close()

    # --- documents -------------------------------------------------------------------------

    @app.post("/matters/{matter_id}/documents", response_model=DocumentOut, status_code=201)
    async def upload_document(matter_id: str, file: UploadFile = File(...), data_class: DataClassIn = Form(...)):
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "File exceeds 25 MB")
        text = extract_text(file.filename or "", data).replace("\x00", "")  # Postgres text cannot hold NUL
        if len(text.strip()) < MIN_TEXT_CHARS:
            raise HTTPException(422, "No text layer found; scanned documents need OCR, which RiskNode does not run")
        conn = db()
        try:
            open_matter_or_409(conn, matter_id)
            doc_type, scope, reason = classify(file.filename or "", text)
            document_id = uuid.uuid4().hex
            with conn:
                conn.execute(
                    "INSERT INTO documents (id, matter_id, filename, data_class, doc_type, scope, scope_reason, sha256, text,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (document_id, matter_id, file.filename, data_class, doc_type, scope, reason,
                     hashlib.sha256(data).hexdigest(), text, time.time()),
                )
            if analysed(doc_type, scope):  # diligence-only documents never reach the agreement analysis
                index_document(conn, services.qdrant, services.encoder, document_id, services.count_tokens)
            return document_out(conn, conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone())
        finally:
            conn.close()

    @app.get("/documents/{document_id}/context", response_model=DocumentContextOut)
    def document_context(document_id: str, start: int = Query(ge=0), end: int = Query(ge=1)):
        conn = db()
        try:
            doc = conn.execute("SELECT id, filename, text FROM documents WHERE id = ?", (document_id,)).fetchone()
            if doc is None:
                raise HTTPException(404, "document not found")
            text = doc["text"]
            if not (start < end <= len(text)):
                raise HTTPException(422, "start and end must satisfy 0 <= start < end <= document length")
            if end - start > MAX_QUOTE_CHARS:
                raise HTTPException(422, f"the span may be at most {MAX_QUOTE_CHARS} characters")
            before, after = context_window(text, start, end)
            return DocumentContextOut(document_id=doc["id"], filename=doc["filename"], start=start, end=end,
                                      before=before, quote=text[start:end], after=after)
        finally:
            conn.close()

    # --- analyses --------------------------------------------------------------------------

    @app.post("/matters/{matter_id}/analyses", response_model=AnalysisOut, status_code=202)
    def start_analysis(matter_id: str, background: BackgroundTasks):
        conn = db()
        try:
            open_matter_or_409(conn, matter_id)
            if not analysed_data_classes(conn, matter_id):
                raise HTTPException(422, "upload a transaction agreement or other in-scope document for analysis first")
            job_id = uuid.uuid4().hex
            with conn:
                conn.execute("INSERT INTO job_queue (id, matter_id, kind, status, created_at) VALUES (?, ?, 'analysis', 'queued', ?)",
                             (job_id, matter_id, time.time()))
            background.add_task(run_analysis, services, job_id)
            return analysis_out(conn.execute("SELECT * FROM job_queue WHERE id = ?", (job_id,)).fetchone())
        finally:
            conn.close()

    @app.get("/matters/{matter_id}/analyses/latest", response_model=AnalysisOut)
    def latest_analysis(matter_id: str):
        conn = db()
        try:
            matter_or_404(conn, matter_id)
            job = latest_job(conn, matter_id)
            if job is None:
                raise HTTPException(404, "no analysis has run for this matter")
            return analysis_out(job)
        finally:
            conn.close()

    @app.get("/analyses/{job_id}", response_model=AnalysisOut)
    def get_analysis(job_id: str):
        conn = db()
        try:
            row = conn.execute("SELECT * FROM job_queue WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "analysis not found")
            return analysis_out(row)
        finally:
            conn.close()

    @app.get("/matters/{matter_id}/findings", response_model=list[FindingOut])
    def list_findings(matter_id: str):
        conn = db()
        try:
            matter_or_404(conn, matter_id)
            rows = conn.execute("SELECT * FROM findings WHERE matter_id = ? ORDER BY created_at, position", (matter_id,))
            return [finding_out(r, questions) for r in rows]
        finally:
            conn.close()

    # --- reports ---------------------------------------------------------------------------

    @app.get("/matters/{matter_id}/report", response_model=ReportOut)
    def latest_report(matter_id: str, format: ReportFormat | None = None):
        conn = db()
        try:
            matter_or_404(conn, matter_id)
            report_id = latest_report_id(conn, matter_id)
            if report_id is None:
                raise HTTPException(404, "no report yet: run an analysis first")
            return report_or_404(conn, report_id, format)
        finally:
            conn.close()

    @app.get("/reports/{report_id}", response_model=ReportOut)
    def get_report(report_id: str, format: ReportFormat | None = None):
        conn = db()
        try:
            return report_or_404(conn, report_id, format)
        finally:
            conn.close()

    @app.get("/reports/{report_id}/html", response_class=HTMLResponse)
    def report_html(report_id: str, format: ReportFormat | None = None):
        conn = db()
        try:
            return HTMLResponse(render_html(report_or_404(conn, report_id, format)))
        finally:
            conn.close()

    # --- reviewer actions ------------------------------------------------------------------

    @app.post("/findings/{finding_id}/feedback", response_model=FeedbackOut, status_code=201)
    def feedback(finding_id: str, body: FeedbackIn, authorization: str | None = Header(default=None)):
        if body.action == "overrule" and not (body.corrected_value and body.reason):
            raise HTTPException(422, "an Overrule needs a corrected value and a reason")
        if body.training_eligible and not admin_token_valid(authorization):
            raise HTTPException(403, "training_eligible feedback requires a valid admin token")
        conn = db()
        try:
            finding = finding_or_404(conn, finding_id)
            if body.training_eligible:
                # Training data must come from public (or consented) sources.
                doc_ids = {f["document_id"] for f in json.loads(finding["facts_json"])}
                classes = {r["data_class"] for r in conn.execute(
                    f"SELECT data_class FROM documents WHERE matter_id = ? AND scope = 'in_scope'"
                    f"{' AND id IN (' + ','.join('?' * len(doc_ids)) + ')' if doc_ids else ''}",
                    (finding["matter_id"], *doc_ids))}
                if "private" in classes:
                    raise HTTPException(422, "findings from private documents are never training-eligible")
            event_id = uuid.uuid4().hex
            with conn:
                conn.execute(
                    "INSERT INTO hil_events (id, finding_id, action, corrected_value, reason, reviewer, training_eligible,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (event_id, finding_id, body.action, body.corrected_value, body.reason, body.reviewer,
                     int(body.training_eligible), time.time()),
                )
                if body.action in ("verify", "overrule"):  # a Flag is a question, not a position
                    precedents.record(conn, finding_id, "verified" if body.action == "verify" else "overruled",
                                      now=time.time(), note=body.reason, reviewer_rating=body.corrected_value)
            return FeedbackOut(id=event_id, finding_id=finding_id, action=body.action, training_eligible=body.training_eligible)
        finally:
            conn.close()

    @app.put("/findings/{finding_id}/triage", response_model=TriageOut)
    def triage(finding_id: str, body: TriageIn):
        conn = db()
        try:
            finding_or_404(conn, finding_id)
            with conn:
                conn.execute(
                    "INSERT INTO finding_triage (finding_id, protection, include_in_disclosure, note, updated_at)"
                    " VALUES (?, ?, ?, ?, ?) ON CONFLICT(finding_id) DO UPDATE SET protection = excluded.protection,"
                    " include_in_disclosure = excluded.include_in_disclosure, note = excluded.note,"
                    " updated_at = excluded.updated_at",
                    (finding_id, body.protection, int(body.include_in_disclosure), body.note, time.time()),
                )
                precedents.record_triage(conn, finding_id, protection=body.protection, note=body.note, now=time.time())
            return TriageOut(finding_id=finding_id, **body.model_dump())
        finally:
            conn.close()

    # --- data-room coverage and requisitions -----------------------------------------------

    @app.get("/matters/{matter_id}/checklist", response_model=list[ChecklistCategoryOut])
    def checklist(matter_id: str):
        conn = db()
        try:
            return rq.checklist_view(conn, matter_or_404(conn, matter_id))
        finally:
            conn.close()

    @app.get("/matters/{matter_id}/requisitions", response_model=list[RequisitionOut])
    def list_requisitions(matter_id: str):
        conn = db()
        try:
            matter_or_404(conn, matter_id)
            return rq.list_requisitions(conn, matter_id)
        finally:
            conn.close()

    @app.post("/matters/{matter_id}/requisitions/generate", response_model=GenerateOut)
    def generate_requisitions(matter_id: str):
        conn = db()
        try:
            matter = open_matter_or_409(conn, matter_id)
            with conn:
                created, received, unchanged = rq.generate(conn, matter, time.time())
            return GenerateOut(created=created, received=received, unchanged=unchanged,
                               requisitions=rq.list_requisitions(conn, matter_id))
        finally:
            conn.close()

    @app.post("/matters/{matter_id}/requisitions", response_model=RequisitionOut, status_code=201)
    def add_requisition(matter_id: str, body: RequisitionIn):
        conn = db()
        try:
            open_matter_or_409(conn, matter_id)
            guard_or_422(conn, matter_id, body.text)
            priority, category = body.priority or "normal", body.category
            if body.finding_id is not None:
                finding = finding_or_404(conn, body.finding_id)
                if finding["matter_id"] != matter_id:
                    raise HTTPException(422, "the finding belongs to another matter")
                category = category or rq.FINDING_CATEGORY
                priority = body.priority or ("high" if finding["rating"] == "Red" else "normal")
            found = rq.load_checklist().category(category) if category else None
            if category and found is None and category != rq.OTHER["id"]:
                raise HTTPException(422, "unknown category")
            found = found or rq.OTHER
            now, requisition_id = time.time(), uuid.uuid4().hex
            with conn:
                conn.execute(
                    "INSERT INTO requisitions (id, matter_id, key, category, category_name, workstream, priority, text,"
                    " reference, source, finding_id, status, note, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'open', NULL, ?, ?)",
                    (requisition_id, matter_id, f"manual:{requisition_id}", found["id"], found["name"], found["workstream"],
                     priority, body.text, "finding" if body.finding_id else "manual", body.finding_id, now, now),
                )
            return requisition_out(conn, matter_id, requisition_id)
        finally:
            conn.close()

    @app.patch("/requisitions/{requisition_id}", response_model=RequisitionOut)
    def patch_requisition(requisition_id: str, body: RequisitionPatch):
        conn = db()
        try:
            row = conn.execute("SELECT * FROM requisitions WHERE id = ?", (requisition_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "requisition not found")
            if body.text is not None:
                guard_or_422(conn, row["matter_id"], body.text)
            with conn:
                conn.execute(
                    "UPDATE requisitions SET status = COALESCE(?, status), note = COALESCE(?, note), text = COALESCE(?, text),"
                    " updated_at = ? WHERE id = ?",
                    (body.status, body.note, body.text, time.time(), requisition_id),
                )
            return requisition_out(conn, row["matter_id"], requisition_id)
        finally:
            conn.close()

    @app.get("/matters/{matter_id}/requisitions.csv", response_class=PlainTextResponse)
    def requisitions_csv(matter_id: str):
        conn = db()
        try:
            matter_or_404(conn, matter_id)
            return PlainTextResponse(rq.to_csv(rq.list_requisitions(conn, matter_id)), media_type="text/csv",
                                     headers={"Content-Disposition": 'attachment; filename="requisitions.csv"'})
        finally:
            conn.close()

    @app.get("/matters/{matter_id}/requisitions/html", response_class=HTMLResponse)
    def requisitions_html(matter_id: str):
        conn = db()
        try:
            matter = matter_or_404(conn, matter_id)
            return HTMLResponse(render_requisitions_html(matter["name"], rq.list_requisitions(conn, matter_id)))
        finally:
            conn.close()

    # --- outreach: requests to the target -------------------------------------------------

    def outreach_requisitions(conn, matter_id: str, ids: list[str]) -> list[RequisitionOut]:
        wanted = set(ids)
        chosen = [r for r in rq.list_requisitions(conn, matter_id) if r.id in wanted]
        if len(chosen) != len(wanted):
            raise HTTPException(422, "every request must belong to this deal")
        for r in chosen:
            if r.source in outreach.GUARDED_SOURCES:
                guard_or_422(conn, matter_id, r.text)
        return chosen

    @app.get("/outreach/config", response_model=OutreachConfigOut)
    def outreach_config():
        return OutreachConfigOut(mode="live" if outreach.live_config() else "sandbox")

    @app.post("/matters/{matter_id}/outreach/compose", response_model=OutreachDraftOut)
    def compose_outreach(matter_id: str, body: OutreachIn):
        conn = db()
        try:
            matter = matter_or_404(conn, matter_id)
            return outreach.compose(body.channel, matter["name"], outreach_requisitions(conn, matter_id, body.requisition_ids))
        finally:
            conn.close()

    @app.post("/matters/{matter_id}/outreach/send", response_model=OutreachSendOut)
    def send_outreach(matter_id: str, body: OutreachSendIn):
        config = outreach.live_config()
        if config is None:
            raise HTTPException(409, "Sending is switched off (sandbox mode): copy the email or open it in your mail app.")
        recipient = body.recipient.strip()
        if not outreach.EMAIL.fullmatch(recipient):
            raise HTTPException(422, "enter one email address for the recipient")
        conn = db()
        try:
            open_matter_or_409(conn, matter_id)
            guard_or_422(conn, matter_id, body.subject)
            chosen = outreach_requisitions(conn, matter_id, body.requisition_ids)
            previous = conn.execute("SELECT * FROM outreach_log WHERE idempotency_key = ?", (body.idempotency_key,)).fetchone()
            if previous is not None:
                if previous["matter_id"] != matter_id or previous["status"] == "pending":
                    raise HTTPException(409, "this send is already in progress")
                if previous["status"] == "sent":
                    return OutreachSendOut(status="sent", sent=len(json.loads(previous["requisition_ids_json"])))
            text = outreach.email_body(outreach.items_for(chosen))
            ids = [r.id for r in chosen]
            log_id, now = uuid.uuid4().hex, time.time()
            with conn:
                if previous is None:
                    conn.execute(
                        "INSERT INTO outreach_log (id, matter_id, idempotency_key, channel, recipient, subject, body,"
                        " requisition_ids_json, status, created_at, updated_at) VALUES (?, ?, ?, 'email', ?, ?, ?, ?,"
                        " 'pending', ?, ?)",
                        (log_id, matter_id, body.idempotency_key, recipient, body.subject, text, json.dumps(ids), now, now))
                else:  # a failed attempt with the same key: retry it
                    log_id = previous["id"]
                    conn.execute("UPDATE outreach_log SET status = 'pending', error = NULL, updated_at = ? WHERE id = ?",
                                 (now, log_id))
            try:
                message_ref = outreach.postmark_send(config, to=recipient, subject=body.subject, body=text)
            except outreach.SendError as exc:
                with conn:
                    conn.execute("UPDATE outreach_log SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
                                 (str(exc), time.time(), log_id))
                raise HTTPException(502, str(exc)) from None
            with conn:
                conn.execute("UPDATE outreach_log SET status = 'sent', message_ref = ?, updated_at = ? WHERE id = ?",
                             (message_ref, time.time(), log_id))
                sent = conn.execute(
                    f"UPDATE requisitions SET status = 'sent', updated_at = ? WHERE matter_id = ? AND status = 'open'"
                    f" AND id IN ({','.join('?' * len(ids))})", (time.time(), matter_id, *ids)).rowcount
            return OutreachSendOut(status="sent", sent=sent)
        finally:
            conn.close()

    # --- deal memory -----------------------------------------------------------------------

    @app.get("/precedents", response_model=list[PrecedentOut])
    def list_precedents(q: str | None = Query(default=None, max_length=200),
                        dimension: list[str] = Query(default=[]),
                        exclude_matter: str | None = Query(default=None, max_length=64),
                        limit: int = Query(default=50, ge=1, le=precedents.SEARCH_LIMIT)):
        unknown = [d for d in dimension if d not in DIMENSIONS]
        if unknown:
            raise HTTPException(422, f"unknown dimension {unknown[0]!r}")
        conn = db()
        try:
            return precedents.search(conn, q=q, dimensions=dimension, exclude_matter=exclude_matter, limit=limit)
        finally:
            conn.close()

    return app


def default_services() -> Services:
    from qdrant_client import QdrantClient

    from app.llm import build_lm
    from ingestion.embed import link_baked_models, token_counter
    from retrieval.encoder import Encoder
    from spikes._common import load_env

    load_env()
    link_baked_models()  # before token_counter() loads the dense model
    qdrant = QdrantClient(url=os.environ["QDRANT_URL"], api_key=os.environ["QDRANT_API_KEY"], timeout=120)
    return Services(
        db_path=None,  # DATABASE_URL (Neon) when set, else the local SQLite file
        qdrant=qdrant,
        encoder=Encoder(),
        lm_factory=lambda data_class, region: build_lm(data_class, region=region, max_tokens=16000, patience_s=600),
        certified_model=os.environ.get("CERTIFIED_MODEL", "").strip() or "deploy",
        reference=qdrant,
        count_tokens=token_counter(),
    )


def __getattr__(name):  # `uvicorn app.main:app` builds the real services lazily
    if name == "app":
        return create_app(default_services())
    raise AttributeError(name)
