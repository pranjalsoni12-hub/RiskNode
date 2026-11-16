"""Phase 5: checklist v2, profile-aware coverage, triage protection, report formats and the
deterministic requisition list (the final RFI/DDQ)."""

import csv
import io
import re
from datetime import date

import dspy
import pytest

from db import connect
from rag.pipeline import MatterContext, RiskPipeline
from reports.gaps import CONDITIONS, coverage, detect_gaps, load_checklist
from tests.fakes import RoutingClient, fake_lm
from tests.test_api import MERGER, analysed_matter, api, upload  # noqa: F401  (api is a fixture)
from tests.test_pipeline import FEE, handlers, ledger, make_hits, vec  # noqa: F401  (ledger is a fixture)


def doc(filename, text, doc_type="unknown", data_class="private", scope="in_scope"):
    return {"filename": filename, "text": text, "doc_type": doc_type, "data_class": data_class, "scope": scope}


def statuses(documents, **kw):
    return {st.item["id"]: st.status for st in coverage(documents, date(2026, 11, 14), **kw)}


def test_api_doc_type_enum_matches_the_classifier():
    from typing import get_args

    from app.schemas import DocType
    from ingestion.classify import DOC_TYPES
    assert set(get_args(DocType)) == set(DOC_TYPES)


# --- checklist v2 --------------------------------------------------------------------------

def test_checklist_v2_loads_with_resolved_sources_and_compiled_patterns():
    checklist = load_checklist()
    assert len(checklist.categories) >= 17 and len(checklist.items) >= 100
    assert len({i["id"] for i in checklist.items}) == len(checklist.items)
    for item in checklist.items:
        assert set(item["sources"]) <= set(checklist.sources), item["id"]
        assert item.get("condition") in (None, *CONDITIONS)
        assert all(isinstance(p, re.Pattern) for p in item["_patterns"])
    assert {c["workstream"] for c in checklist.categories} == {"legal", "tax", "financial", "commercial"}


@pytest.mark.parametrize("item_id, title", [
    ("roc_filings", "FORM MGT-7 Annual Return for FY 2024-25"),
    ("roc_filings", "Form AOC-4: filing of financial statements"),
    ("roc_filings", "Form CHG-1 Application for registration of creation of charge"),
    ("property_encumbrances", "ENCUMBRANCE CERTIFICATE issued by the Sub-Registrar"),
    ("indirect_tax", "GST Returns (GSTR-1 and GSTR-3B) for April 2024 to March 2025"),
    ("indirect_tax", "GSTR-9 annual return"),
])
def test_reviewer_added_indian_forms_are_detected(item_id, title):
    item = next(i for i in load_checklist().items if i["id"] == item_id)
    assert "REVIEWER" in item["sources"]
    assert statuses([doc("upload.pdf", title)], jurisdiction="IN")[item_id] == "received"


def test_items_filter_by_jurisdiction_condition_and_detection():
    merger = doc("merger.txt", "AGREEMENT AND PLAN OF MERGER", "merger_agreement")
    india = statuses([merger], jurisdiction="IN")
    us = statuses([merger], jurisdiction="US")
    assert india["roc_filings"] == "missing" and us["roc_filings"] == "not_applicable"
    assert us["us_benefit_plans"] == "missing" and india["us_benefit_plans"] == "not_applicable"
    assert statuses([merger], jurisdiction="UK")["roc_filings"] == "missing"  # elsewhere: both sets apply
    # Conditional items need the profile flag; manual items are never "missing".
    assert india["fema_filings"] == "not_applicable"
    assert statuses([merger], jurisdiction="IN", profile={"foreign_investment": True})["fema_filings"] == "missing"
    assert india["change_of_control_consents"] == "manual"
    keys = {g.key for g in detect_gaps([merger], jurisdiction="IN")}
    assert "checklist:roc_filings" in keys and "checklist:change_of_control_consents" not in keys
    assert "checklist:fema_filings" not in keys
    # Gaps carry their domain.
    gap = next(g for g in detect_gaps([merger], jurisdiction="IN") if g.key == "checklist:roc_filings")
    assert (gap.category, gap.workstream) == ("corporate_secretarial", "legal")


def test_a_current_permit_beside_an_expired_one_is_not_a_gap():
    old = doc("permit-2023.txt", "TRADE PERMIT No. 4\nThis permit expires on June 30, 2024.")
    new = doc("permit-2025.txt", "TRADE PERMIT No. 4\nThis permit expires on June 30, 2027.")
    assert statuses([old], jurisdiction="IN")["permits_licences"] == "expired"
    assert statuses([old, new], jurisdiction="IN")["permits_licences"] == "received"


# --- analysis progress ----------------------------------------------------------------------

def test_pipeline_reports_progress_for_each_dimension_then_the_summary(ledger):  # noqa: F811
    _, hits = make_hits(3, 2000, 400)
    seen = []
    context = MatterContext(retrieve=lambda q, k: hits[:k], encode=vec, jurisdiction="US",
                            progress=lambda *event: seen.append(event))
    with dspy.context(lm=fake_lm(RoutingClient(handlers()), ledger), adapter=dspy.ChatAdapter()):
        RiskPipeline()(context, dimensions=["material_adverse_change", "deal_protection"])
    assert seen == [("extracting", "material_adverse_change", 0, 2), ("assessing", "material_adverse_change", 0, 2),
                    ("extracting", "deal_protection", 1, 2), ("assessing", "deal_protection", 1, 2),
                    ("summarizing", None, 2, 2)]


# --- triage and report formats --------------------------------------------------------------

def set_rating(services, finding_id, rating):
    conn = connect(services.db_path)
    with conn:
        conn.execute("UPDATE findings SET rating = ? WHERE id = ?", (rating, finding_id))
    conn.close()


def test_triage_protection_shows_live_in_json_and_html(api):  # noqa: F811
    client, _, _ = api
    matter, analysis = analysed_matter(client)
    fid = analysis["finding_ids"][2]
    assert client.put(f"/findings/{fid}/triage", json={"protection": "nonsense"}).status_code == 422
    assert client.put("/findings/nope/triage", json={"protection": "cp"}).status_code == 404
    body = {"protection": "specific_indemnity", "include_in_disclosure": True, "note": "Ask for a cap carve-out"}
    assert client.put(f"/findings/{fid}/triage", json=body).json() == {"finding_id": fid, **body}

    report = client.get(f"/matters/{matter['id']}/report").json()
    module = next(m for m in report["modules"] if m["id"] == fid)
    assert module["triage"]["protection"] == "specific_indemnity"
    assert next(r for r in report["matrix"] if r["finding_id"] == fid)["protection"] == "specific_indemnity"
    assert report["recommendations"] == [{"protection": "specific_indemnity", "label": "Specific indemnity", "finding_ids": [fid]}]
    html = client.get(f"/reports/{report['id']}/html").text
    assert "Recommendations by protection" in html and "For the disclosure letter" in html and "Ask for a cap carve-out" in html

    client.put(f"/findings/{fid}/triage", json={"protection": "cp"})  # an update replaces it
    report = client.get(f"/matters/{matter['id']}/report").json()
    assert [g["protection"] for g in report["recommendations"]] == ["cp"]


def test_red_flag_and_hybrid_formats(api):  # noqa: F811
    client, services, _ = api
    matter, analysis = analysed_matter(client)
    red, breaker, green = analysis["finding_ids"][0], analysis["finding_ids"][3], analysis["finding_ids"][5]
    set_rating(services, red, "Red")
    set_rating(services, green, "Green")
    client.put(f"/findings/{breaker}/triage", json={"protection": "walk_away"})
    rid = analysis["report_id"]

    full = client.get(f"/reports/{rid}").json()
    assert full["format"] == "full" and len(full["modules"]) == 6

    flagged = client.get(f"/reports/{rid}", params={"format": "red_flag"}).json()
    assert {m["id"] for m in flagged["modules"]} == {r["finding_id"] for r in flagged["matrix"]} == {red, breaker}
    assert any("red-flag report" in a for a in flagged["assumptions"])
    assert all(set(s["finding_ids"]) & {red, breaker} for s in flagged["executive_summary"])

    hybrid = client.get(f"/reports/{rid}", params={"format": "hybrid"}).json()
    assert len(hybrid["matrix"]) == 6 and green not in {m["id"] for m in hybrid["modules"]} and len(hybrid["modules"]) == 5
    html = client.get(f"/reports/{rid}/html", params={"format": "hybrid"}).text
    anchors = set(re.findall(r'id="([^"]+)"', html))
    assert all(link in anchors for link in re.findall(r'href="#([^"]+)"', html))  # no dangling links in any format
    assert "Hybrid report" in html

    # The profile sets the default format.
    client.patch(f"/matters/{matter['id']}", json={"profile": {"report_format": "red_flag"}})
    assert client.get(f"/reports/{rid}").json()["format"] == "red_flag"
    assert client.get(f"/reports/{rid}", params={"format": "bogus"}).status_code == 422


# --- requisitions ---------------------------------------------------------------------------

AGREEMENT_WITH_SCHEDULES = MERGER + "\nExcept as set forth in Section 3.4(a) of the Company Disclosure Letter, none.\n"


def test_requisitions_generate_idempotently_and_track_receipt(api):  # noqa: F811
    client, _, _ = api
    matter = client.post("/matters", json={"name": "Project Elevate", "jurisdiction": "IN"}).json()
    mid = matter["id"]
    upload(client, mid, "merger.txt", AGREEMENT_WITH_SCHEDULES, data_class="private")
    first = client.post(f"/matters/{mid}/requisitions/generate").json()
    assert first["created"] > 20 and first["received"] == 0
    by_key = {r["text"]: r for r in first["requisitions"]}
    schedule = next(r for r in first["requisitions"] if r["source"] == "schedule")
    assert schedule["text"] == "Please provide the Company Disclosure Letter for sections 3.4(a)." and schedule["priority"] == "high"
    roc = next(r for r in first["requisitions"] if "registrar of companies" in r["text"].lower())
    assert roc["category_name"] == "Corporate and secretarial" and roc["status"] == "open"
    assert any("since incorporation" in t for t in by_key)          # look-back from the checklist
    assert not any("term sheet" in t.lower() for t in by_key)       # pre-signing deal papers are not requested
    assert [r["number"] for r in first["requisitions"]] == list(range(1, len(first["requisitions"]) + 1))

    again = client.post(f"/matters/{mid}/requisitions/generate").json()
    assert (again["created"], again["received"], again["unchanged"]) == (0, 0, first["created"])

    # Closing one by hand sticks; uploading a document that satisfies another marks it received.
    client.patch(f"/requisitions/{roc['id']}", json={"status": "closed", "note": "Filed on MCA; checked"})
    upload(client, mid, "roc.txt", ("FORM MGT-7 ANNUAL RETURN filed with the Registrar of Companies. " * 5))
    cap = next(r for r in first["requisitions"] if "capitalization table" in r["text"].lower())
    upload(client, mid, "captable.txt", "CAPITALIZATION TABLE\n" + "Shareholder A holds 100 shares. " * 10)
    third = client.post(f"/matters/{mid}/requisitions/generate").json()
    after = {r["id"]: r for r in third["requisitions"]}
    assert after[roc["id"]]["status"] == "closed" and after[roc["id"]]["note"] == "Filed on MCA; checked"
    assert after[cap["id"]]["status"] == "received" and third["received"] == 1


def test_public_filing_schedules_are_never_requested(api):  # noqa: F811
    client, _, _ = api
    matter = client.post("/matters", json={"name": "m", "jurisdiction": "US"}).json()
    upload(client, matter["id"], "merger.txt", AGREEMENT_WITH_SCHEDULES, data_class="public")
    reqs = client.post(f"/matters/{matter['id']}/requisitions/generate").json()["requisitions"]
    assert not [r for r in reqs if r["source"] == "schedule"]
    # US deals reference the disclosure-schedule representation each document supports.
    assert any(r["reference"] == "Capital Structure" for r in reqs)


def test_manual_requisitions_are_guarded_and_exports_carry_no_assessment(api):  # noqa: F811
    client, services, _ = api
    matter, analysis = analysed_matter(client)
    mid, fid = matter["id"], analysis["finding_ids"][0]
    set_rating(services, fid, "Red")
    client.put(f"/findings/{fid}/triage", json={"protection": "specific_indemnity", "note": "internal only"})

    for text in ("This is rated Red by our team; please explain.",               # a rating
                 "We will need a specific indemnity for the fee.",                # a protection
                 f"Please confirm: {FEE} for any reason.",                        # a quoted clause
                 "Please explain the valuation impact of the fee."):              # valuation
        assert client.post(f"/matters/{mid}/requisitions", json={"text": text, "finding_id": fid}).status_code == 422, text

    ok = client.post(f"/matters/{mid}/requisitions",
                     json={"text": "Please provide board minutes approving the termination fee terms.", "finding_id": fid})
    assert ok.status_code == 201
    req = ok.json()
    assert (req["source"], req["priority"], req["category"]) == ("finding", "high", "deal_documents")  # Red finding
    assert client.patch(f"/requisitions/{req['id']}", json={"text": "Rated Amber, please explain"}).status_code == 422
    assert client.post(f"/matters/{mid}/requisitions", json={"text": "Anything else?", "category": "nope"}).status_code == 422
    other = client.post(f"/matters/{mid}/requisitions", json={"text": "Please provide the group chart."}).json()
    assert other["category"] == "other" and other["priority"] == "normal"
    client.post(f"/matters/{mid}/requisitions/generate")

    exported = client.get(f"/matters/{mid}/requisitions.csv")
    assert exported.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(exported.text)))
    assert rows[0] == ["No.", "Domain", "Workstream", "Request", "Reference", "Priority", "Status"]
    html = client.get(f"/matters/{mid}/requisitions/html").text
    for body in (exported.text, html):
        assert "Please provide board minutes approving the termination fee terms." in body
        for secret in (fid, "internal only", "specific indemnity", FEE, "Red"):
            assert secret not in body, secret


def test_requisitions_need_an_open_matter(api):  # noqa: F811
    client, _, _ = api
    matter, _ = analysed_matter(client)
    client.delete(f"/matters/{matter['id']}")
    assert client.post(f"/matters/{matter['id']}/requisitions/generate").status_code == 409
    assert client.post(f"/matters/{matter['id']}/requisitions", json={"text": "Please provide X."}).status_code == 409
    assert client.get(f"/matters/{matter['id']}/requisitions").status_code == 200
