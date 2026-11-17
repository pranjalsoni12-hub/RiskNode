"""Phase 3 API: matter -> upload -> analysis -> findings -> feedback, offline."""

import json

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from app.analysis import Services
from app.llm.ledger import ProviderLedger
from app.main import create_app, extract_text
from retrieval import collections as mc
from tests.fakes import RoutingClient, fake_lm
from tests.test_pipeline import FEE, handlers
from tests.test_retrieval import HashEncoder

TOKEN = "t" * 40
MERGER = (
    "AGREEMENT AND PLAN OF MERGER\n\nby and among Parent, Merger Sub and the Company.\n\n"
    "Section 7.5 Termination Fee. " + FEE + " pursuant to Section 7.4(b).\n\n"
    "Section 1.1 \"Company Material Adverse Effect\" means any change that is materially adverse to the Company.\n\n"
    + "Section 6.1 Conduct of Business. The Company shall conduct its business in the ordinary course. " * 20
)
SHA = "SHAREHOLDERS' AGREEMENT\n\nThe shareholders agree on board seats and transfer restrictions. " * 5
POST_CLOSING = ("POST-CLOSING INTEGRATION UNDERTAKINGS\n\nAfter completion the buyer will integrate payroll, IT systems "
                "and the finance function of the acquired business. ") * 4


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_FEEDBACK_TOKEN", TOKEN)
    calls = []

    def lm_factory(data_class, region):
        calls.append((data_class, region))
        return fake_lm(RoutingClient(handlers()), ProviderLedger(tmp_path / "ledger.db"), name="gemini", trains=True)

    services = Services(db_path=tmp_path / "api.db", qdrant=QdrantClient(":memory:"), encoder=HashEncoder(),
                        lm_factory=lm_factory, certified_model="gemini")
    with TestClient(create_app(services)) as client:
        yield client, services, calls


def upload(client, matter_id, name, text, data_class="public"):
    return client.post(f"/matters/{matter_id}/documents", files={"file": (name, text.encode(), "text/plain")},
                       data={"data_class": data_class})


def analysed_matter(client, data_class="public", region="US"):
    matter = client.post("/matters", json={"name": "Project Elevate", "jurisdiction": "US", "org_region": region}).json()
    assert upload(client, matter["id"], "merger.txt", MERGER, data_class).status_code == 201
    job = client.post(f"/matters/{matter['id']}/analyses")
    assert job.status_code == 202
    return matter, client.get(f"/analyses/{job.json()['id']}").json()


def test_full_flow_stores_verified_findings(api):
    client, services, calls = api
    matter, analysis = analysed_matter(client)
    assert analysis["status"] == "done" and len(analysis["finding_ids"]) == 6 and analysis["executive_summary"]
    assert calls == [("public", "US")]

    findings = client.get(f"/matters/{matter['id']}/findings").json()
    assert {f["dimension"] for f in findings} == {
        "material_adverse_change", "indemnification_and_baskets", "representations_and_warranties",
        "conditions_precedent", "interim_covenants", "deal_protection",
    }
    doc = client.get(f"/matters/{matter['id']}").json()["documents"][0]
    for f in findings:
        for fact in f["facts"]:
            assert MERGER[fact["start"] : fact["end"]] == fact["quote"] and fact["document_id"] == doc["id"]
    assert all(f["certified"] for f in findings)  # served by the certified model's provider name


def test_dtos_expose_no_trace_or_provider_details(api):
    client, _, _ = api
    matter, analysis = analysed_matter(client)
    client.post(f"/matters/{matter['id']}/requisitions/generate")
    mid = matter["id"]
    body = json.dumps([analysis, *(client.get(u).json() for u in (
        f"/matters/{mid}/findings", f"/matters/{mid}", "/matters", f"/matters/{mid}/analyses/latest",
        f"/matters/{mid}/checklist", f"/matters/{mid}/requisitions", f"/matters/{mid}/report"))])
    body += client.get(f"/matters/{mid}/requisitions.csv").text + client.get(f"/matters/{mid}/requisitions/html").text
    from app.openapi import openapi_document
    body += json.dumps(openapi_document())
    for leak in ("trace", "langfuse", "mlflow", "served_by", "m-gemini", "gemini", "groq", "cerebras", "mistral",
                 "zai-org", "glm-", "summary_raw", "checks_json"):
        assert leak not in body.lower(), leak


def test_private_documents_select_the_private_chain_and_region(api):
    client, _, calls = api
    analysed_matter(client, data_class="private", region="eea")
    assert calls == [("private", "EEA")]


def test_out_of_scope_upload_is_excluded(api):
    client, services, _ = api
    matter = client.post("/matters", json={"name": "m"}).json()
    doc = upload(client, matter["id"], "integration.txt", POST_CLOSING).json()
    assert doc["scope"] == "out_of_scope" and doc["chunks"] == 0 and "due diligence" in doc["scope_reason"]
    assert doc["doc_type_label"] == "Post-closing document" and not doc["analysed"]
    assert client.post(f"/matters/{matter['id']}/analyses").status_code == 422


def test_existing_shareholders_agreement_is_a_diligence_document(api):
    client, services, _ = api
    matter = client.post("/matters", json={"name": "m"}).json()
    doc = upload(client, matter["id"], "sha.txt", SHA).json()
    # In scope for diligence (D2), but never indexed for the agreement analysis (D1).
    assert (doc["scope"], doc["analysed"], doc["chunks"]) == ("in_scope", False, 0)
    assert not services.qdrant.collection_exists(mc.MATTER_COLLECTION)  # nothing was indexed
    assert client.post(f"/matters/{matter['id']}/analyses").status_code == 422  # nothing to analyse yet
    assert upload(client, matter["id"], "merger.txt", MERGER).status_code == 201
    job = client.post(f"/matters/{matter['id']}/analyses").json()
    assert client.get(f"/analyses/{job['id']}").json()["status"] == "done"
    checklist = {i["id"]: i for c in client.get(f"/matters/{matter['id']}/checklist").json() for i in c["items"]}
    assert checklist["shareholder_agreements"]["status"] == "received"
    assert checklist["shareholder_agreements"]["documents"] == ["sha.txt"]


def test_matters_list_profile_and_latest_analysis(api):
    client, _, _ = api
    first = client.post("/matters", json={"name": "Alpha"}).json()
    assert first["profile"]["report_format"] == "full" and first["profile"]["lookback_years"] == 3
    assert client.get(f"/matters/{first['id']}/analyses/latest").status_code == 404
    matter, analysis = analysed_matter(client)
    listed = client.get("/matters").json()
    assert [m["name"] for m in listed] == ["Project Elevate", "Alpha"]  # newest first
    assert listed[0]["documents"] == 1 and listed[0]["in_scope_documents"] == 1
    assert listed[0]["latest_analysis"] == {"id": analysis["id"], "status": "done", "report_id": analysis["report_id"]}
    assert listed[1]["latest_analysis"] is None

    latest = client.get(f"/matters/{matter['id']}/analyses/latest").json()
    assert latest["id"] == analysis["id"]
    assert latest["progress"] == {"stage": "done", "dimensions_done": 6, "dimensions_total": 6, "dimension": None}

    profile = {"deal_type": "share_purchase", "foreign_investment": True, "report_format": "red_flag",
               "materiality_amount": 5000000, "currency": "INR", "lookback_years": 5}
    patched = client.patch(f"/matters/{matter['id']}", json={"profile": profile}).json()
    assert patched["profile"]["foreign_investment"] is True and patched["profile"]["currency"] == "INR"
    assert client.patch(f"/matters/{matter['id']}", json={"profile": {"currency": "rupees"}}).status_code == 422
    client.delete(f"/matters/{matter['id']}")
    assert client.patch(f"/matters/{matter['id']}", json={"name": "x"}).status_code == 409


def test_analysis_records_progress_and_keeps_the_count_on_failure(api, monkeypatch):
    client, services, _ = api
    from rag.pipeline import RiskPipeline

    stages = []
    original = RiskPipeline.extract_dimension

    def failing_extract(self, matter, dimension):
        stages.append(dimension)
        if len(stages) == 3:
            raise RuntimeError("provider down")
        return original(self, matter, dimension)

    monkeypatch.setattr(RiskPipeline, "extract_dimension", failing_extract)
    services._program = None
    matter = client.post("/matters", json={"name": "m"}).json()
    upload(client, matter["id"], "merger.txt", MERGER)
    job = client.post(f"/matters/{matter['id']}/analyses").json()
    failed = client.get(f"/analyses/{job['id']}").json()
    assert failed["status"] == "failed" and failed["error"] == "The analysis failed."
    assert failed["progress"]["stage"] == "failed" and failed["progress"]["dimensions_done"] == 2


def test_document_context_returns_the_quote_in_its_surroundings(api):
    client, _, _ = api
    matter, analysis = analysed_matter(client)
    fact = next(f for finding in client.get(f"/matters/{matter['id']}/findings").json() for f in finding["facts"])
    url = f"/documents/{fact['document_id']}/context"
    ctx = client.get(url, params={"start": fact["start"], "end": fact["end"]}).json()
    assert ctx["quote"] == fact["quote"] == MERGER[fact["start"] : fact["end"]]
    assert len(ctx["before"]) <= 600 and len(ctx["after"]) <= 600
    assert MERGER.find(ctx["before"] + ctx["quote"] + ctx["after"]) >= 0
    assert client.get(url, params={"start": 10, "end": 5}).status_code == 422
    assert client.get(url, params={"start": 0, "end": len(MERGER) + 1}).status_code == 422
    assert client.get(url, params={"start": 0, "end": 4001}).status_code == 422
    assert client.get("/documents/nope/context", params={"start": 0, "end": 5}).status_code == 404
    client.delete(f"/matters/{matter['id']}")  # still readable after the matter closes, like the report
    assert client.get(url, params={"start": fact["start"], "end": fact["end"]}).status_code == 200


@pytest.mark.sqlite_only
def test_old_database_gains_new_columns(tmp_path):
    import sqlite3

    from db import connect

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE job_queue (id TEXT PRIMARY KEY, matter_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,"
                " error TEXT, result_json TEXT, created_at REAL NOT NULL, started_at REAL, finished_at REAL)")
    old.execute("INSERT INTO job_queue (id, matter_id, kind, status, created_at) VALUES ('j', 'm', 'analysis', 'done', 1)")
    old.commit()
    old.close()
    conn = connect(path)
    assert "progress_json" in {r[1] for r in conn.execute("PRAGMA table_info(job_queue)")}
    assert "profile_json" in {r[1] for r in conn.execute("PRAGMA table_info(matters)")}
    assert conn.execute("SELECT status FROM job_queue WHERE id = 'j'").fetchone()[0] == "done"
    conn.close()
    connect(path).close()  # idempotent


def test_upload_rejects_unknown_types_and_empty_text(api):
    client, _, _ = api
    matter = client.post("/matters", json={"name": "m"}).json()
    assert client.post(f"/matters/{matter['id']}/documents", files={"file": ("a.docx", b"x", "application/octet-stream")},
                       data={"data_class": "public"}).status_code == 415
    assert upload(client, matter["id"], "short.txt", "too short").status_code == 422


def test_pdf_ligatures_are_expanded():
    import io

    import fitz

    # MuPDF's default serif font shapes "fi" and "ffi" into single ligature glyphs.
    story = fitz.Story(html="<p>Audited financial statements of the office, certified.</p>", user_css="body{font-family:serif}")
    buffer = io.BytesIO()
    writer = fitz.DocumentWriter(buffer)
    device = writer.begin_page(fitz.paper_rect("a4"))
    story.place(fitz.Rect(50, 50, 500, 800))
    story.draw(device)
    writer.end_page()
    writer.close()
    assert extract_text("a.pdf", buffer.getvalue()).strip() == "Audited financial statements of the office, certified."


def test_feedback_rules_and_admin_token_gate(api, monkeypatch):
    client, _, _ = api
    matter, analysis = analysed_matter(client)
    fid = analysis["finding_ids"][0]
    url = f"/findings/{fid}/feedback"

    anon = client.post(url, json={"action": "verify"})
    assert anon.status_code == 201 and anon.json()["training_eligible"] is False
    assert client.post(url, json={"action": "flag", "reason": "check"}).status_code == 201
    assert client.post(url, json={"action": "overrule", "corrected_value": "Red"}).status_code == 422

    elevate = {"action": "overrule", "corrected_value": "Red", "reason": "fee too high", "training_eligible": True}
    assert client.post(url, json=elevate).status_code == 403
    assert client.post(url, json=elevate, headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert client.post(url, json=elevate, headers={"Authorization": TOKEN}).status_code == 403  # scheme required
    ok = client.post(url, json=elevate, headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 201 and ok.json()["training_eligible"] is True

    monkeypatch.setenv("ADMIN_FEEDBACK_TOKEN", "short")  # misconfigured: fail closed
    assert client.post(url, json=elevate, headers={"Authorization": "Bearer short"}).status_code == 403
    monkeypatch.delenv("ADMIN_FEEDBACK_TOKEN")
    assert client.post(url, json=elevate, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 403


def test_private_findings_are_never_training_eligible(api):
    client, _, _ = api
    _, analysis = analysed_matter(client, data_class="private")
    r = client.post(f"/findings/{analysis['finding_ids'][0]}/feedback",
                    json={"action": "verify", "training_eligible": True}, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 422


def test_closing_a_matter_removes_its_vectors(api):
    client, services, _ = api
    matter, _ = analysed_matter(client)
    assert mc.count_points(services.qdrant, matter["id"]) > 0
    assert client.delete(f"/matters/{matter['id']}").json()["status"] == "closed"
    assert mc.count_points(services.qdrant, matter["id"]) == 0
    assert upload(client, matter["id"], "merger.txt", MERGER).status_code == 409
