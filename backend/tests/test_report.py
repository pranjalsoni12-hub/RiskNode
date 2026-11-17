"""Phase 4 report: summary checks, checked summary hop, matrix, gaps, assembly and HTML."""

import json
import re
from datetime import date

import dspy

from rag.checked_summary import CheckedSummary
from reports.gaps import detect_gaps, expiry_dates, referenced_attachments, referenced_schedules
from reports.matrix import build_matrix, first_sentence
from reports.summary_checks import SummaryFinding, check_summary, fail_closed, figures, split_sentences
from tests.fakes import RoutingClient, fake_lm
from tests.test_api import MERGER, POST_CLOSING, SHA, analysed_matter, api, upload  # noqa: F401  (api is a fixture)
from tests.test_pipeline import ledger  # noqa: F401  (fixture)

# From the Phase 3 contract_55 run: the opening sentence cites nothing.
CONTRACT_55_OPENING = ("This transaction presents a market-standard risk profile with no Red findings requiring "
                       "pre-signing resolution.")
DEAL_PROTECTION_SENTENCE = ("Interim covenants and the deal protection package (no-shop with fiduciary out, matching "
                            "rights, $76M termination fee, 12-month tail) are conventional; confirm the fee does not "
                            "exceed ~3-4% of equity value [F5] [F6].")


def findings(action6="Confirm the $76M termination fee; if it exceeds ~3-4% of equity value, negotiate a reduction."):
    return [
        SummaryFinding(1, "Amber", "Material Adverse Change", "Conventional MAE definition.", "Confirm bring-down."),
        SummaryFinding(5, "Green", "Interim Covenants", "Ordinary-course covenants under Section 6.2(a).", "None."),
        SummaryFinding(6, "Green", "Deal Protection", "A 12-month tail fee and a $76,000,000 termination fee.", action6),
        SummaryFinding(3, "Red", "Representations & Warranties", "Narrow knowledge group.", "Expand the knowledge group."),
    ]


# --- sentences and figures ---------------------------------------------------------------

def test_sentence_splitter_keeps_abbreviations_sections_and_money_together():
    text = ("Fees under Section 7.5 of the U.S. deal, e.g. $76.5M, are high [F1]. Next one [F2][F3]. "
            "See Sec. 4.2 (i.e. this) for detail [F4]. Last [F9]")
    assert split_sentences(text) == [
        "Fees under Section 7.5 of the U.S. deal, e.g. $76.5M, are high [F1].",
        "Next one [F2][F3].",
        "See Sec. 4.2 (i.e. this) for detail [F4].",
        "Last [F9]",
    ]


def test_figures_normalize_money_percent_durations_and_dates():
    same = [("$76M", "$76 million", "$76,000,000", "USD 76 million"), ("six-year tail", "6 years", "six (6) years"),
            ("12-month", "twelve months"), ("300%", "300 percent"), ("June 30, 2025",), ("3x",)]
    for group in same:
        values = [figures(t) for t in group]
        assert all(v == values[0] and v for v in values), group
    assert figures("~3-4% of equity") == {("percent", 3.0), ("percent", 4.0)}
    assert figures("five Business Days") == {("duration", 5.0, "business_day")}
    assert figures("$76M") != figures("$7.6M")


# --- check_summary -----------------------------------------------------------------------

def test_check_catches_uncited_dangling_and_uncited_red():
    summary = f"{CONTRACT_55_OPENING} Knowledge qualifiers are narrow [F3]. Unknown point [F9]."
    check = check_summary(summary, findings())
    assert [s.problems for s in check.sentences] == [["cites no finding"], [], ["cites unknown finding F9"]]
    assert check.uncovered_red == [] and not check.passed
    assert check_summary("MAE is conventional [F1].", findings()).uncovered_red == [3]


def test_figures_must_be_in_the_cited_findings():
    assert check_summary(DEAL_PROTECTION_SENTENCE + " Narrow knowledge group [F3].", findings()).passed
    unsupported = check_summary(DEAL_PROTECTION_SENTENCE + " Narrow knowledge group [F3].", findings(action6="Confirm the fee."))
    assert not unsupported.passed
    assert unsupported.sentences[0].problems == ["percent 3.0 is not in the cited findings", "percent 4.0 is not in the cited findings"]
    # Supported by a different finding than the one cited: still a failure.
    wrong = check_summary("The termination fee is $76M [F1]. Narrow knowledge group [F3].", findings())
    assert wrong.sentences[0].problems == ["money $ 76000000.0 is not in the cited findings"]


def test_fail_closed_drops_bad_sentences_and_covers_every_red():
    check = check_summary(f"{CONTRACT_55_OPENING} MAE is conventional [F1].", findings())
    sentences, dropped = fail_closed(check, findings())
    assert dropped == 1
    assert [(s.text, s.findings, s.generated) for s in sentences] == [
        ("MAE is conventional.", [1], False),
        ("Representations & Warranties is rated Red: Expand the knowledge group.", [3], True),
    ]


def test_checked_summary_refines_then_fails_closed(ledger):  # noqa: F811
    bad = {"executive_summary": f"{CONTRACT_55_OPENING} The fee is capped at 2% [F6]."}
    client = RoutingClient({"advice": lambda p: {"discussion": "d", "advice": {"write": "cite findings"}},
                            "executive_summary": lambda p: bad})
    with dspy.context(lm=fake_lm(client, ledger), adapter=dspy.ChatAdapter()):
        out = CheckedSummary()(findings())
    assert out.dropped == 2 and not out.passed and out.refined is False
    assert out.executive_summary == "Representations & Warranties is rated Red: Expand the knowledge group. [F3]"
    assert sum("Your output fields are" in str(r.system) and "`executive_summary`" in str(r.system) for r in client.requests) == 4


def test_checked_summary_digest_lists_key_terms(ledger):  # noqa: F811
    good = {"executive_summary": "Narrow knowledge group [F3]."}
    client = RoutingClient({"executive_summary": lambda p: good})
    fs = findings()
    fs[3].key_terms = ["Knowledge means the actual knowledge of the CEO"]
    with dspy.context(lm=fake_lm(client, ledger), adapter=dspy.ChatAdapter()):
        out = CheckedSummary()(fs)
    assert out.passed and out.dropped == 0 and len(client.requests) == 1
    assert "Key terms: Knowledge means the actual knowledge of the CEO" in client.requests[0].messages[0].text


# --- matrix --------------------------------------------------------------------------------

def test_matrix_sorts_by_rating_then_dimension_order():
    rows = [
        {"id": "a", "position": 1, "dimension": "material_adverse_change", "rating": "Green", "rationale": "Fine. More.", "recommended_action": "x"},
        {"id": "b", "position": 2, "dimension": "indemnification_and_baskets", "rating": "Red", "rationale": "Cap is low.", "recommended_action": "x"},
        {"id": "c", "position": 6, "dimension": "deal_protection", "rating": "Amber", "rationale": "Fee high.", "recommended_action": "x"},
        {"id": "d", "position": 4, "dimension": "conditions_precedent", "rating": "Amber", "rationale": "Outside date.", "recommended_action": "x"},
    ]
    assert [r.finding_id for r in build_matrix(rows)] == ["b", "d", "c", "a"]
    assert build_matrix(rows)[-1].issue == "Fine."
    assert first_sentence("Section 7.5 applies. Then more.") == "Section 7.5 applies."


# --- gaps ------------------------------------------------------------------------------------

AGREEMENT = ("AGREEMENT AND PLAN OF MERGER\n\nExcept as set forth in Section 3.4(a) of the Company Disclosure Letter, "
             "and Section 3.12 of the Company Disclosure Letter, the Company has no liabilities. "
             "Parent Disclosure Schedule Section 4.2 lists consents.")


def doc(filename, text, doc_type, data_class="private", scope="in_scope"):
    return {"filename": filename, "text": text, "doc_type": doc_type, "data_class": data_class, "scope": scope}


def test_referenced_schedules_are_grouped_by_party():
    assert referenced_schedules(AGREEMENT) == {"Company Disclosure Letter": {"3.4(a)", "3.12"},
                                               "Parent Disclosure Schedule": {"4.2"}}


def test_missing_schedules_until_a_disclosure_letter_covers_them():
    merger = doc("merger.txt", AGREEMENT, "merger_agreement")
    gaps = {g.item: g for g in detect_gaps([merger])}
    assert gaps["Company Disclosure Letter"].status == "missing" and gaps["Company Disclosure Letter"].references == ["3.4(a)", "3.12"]
    assert "Disclosure schedules or disclosure letter" not in gaps  # not listed twice

    letter = doc("cdl.txt", "COMPANY DISCLOSURE LETTER\n\nSection 3.4\nLiabilities: none.\n", "disclosure_schedule")
    gaps = {g.item: g for g in detect_gaps([merger, letter])}
    assert gaps["Company Disclosure Letter"].references == ["3.12"] and gaps["Company Disclosure Letter"].status == "missing"
    assert "Disclosure schedules or disclosure letter" not in gaps


def test_public_filings_report_omitted_schedules_never_for_outreach():
    gaps = detect_gaps([doc("merger.txt", AGREEMENT, "merger_agreement", data_class="public")])
    omitted = [g for g in gaps if g.kind == "referenced_schedule"]
    assert omitted and all(g.status == "omitted_from_public_filing" and not g.outreach for g in omitted)
    stated = AGREEMENT + " Schedules have been omitted pursuant to Item 601(a)(5) of Regulation S-K."
    assert all(g.status == "omitted_from_public_filing" for g in detect_gaps([doc("m.txt", stated, "merger_agreement")])
               if g.kind == "referenced_schedule")


MSA = ("MASTER SERVICES AGREEMENT\n\n9.1 The Service Provider shall comply with Schedule C (Information Security\n"
       "& Audit Standards) and Annexure II. The services are set out in Schedule A. Fees are in Exhibit B.\n"
       "Schedule 3.4 lists consents; Exhibit 10.1 is filed separately.\n\nSCHEDULE A – SERVICES\nPayment gateway.\n")


def test_lettered_and_roman_attachments_are_referenced_with_titles():
    assert referenced_attachments(MSA) == {"Schedule C": "Information Security & Audit Standards", "Annexure II": None,
                                           "Schedule A": None, "Exhibit B": None}
    assert referenced_attachments("Appendix B. See Annex IV and Schedule A-1 and schedule c.") == {
        "Appendix B": None, "Annex IV": None}
    assert referenced_attachments("as disclosed in Annexure II (Existing Encumbrances & Charge Filing Certificate (Form CHG-1)).") == {
        "Annexure II": "Existing Encumbrances & Charge Filing Certificate (Form CHG-1)"}


def test_missing_attachments_until_a_heading_covers_them():
    gaps = {g.key: g for g in detect_gaps([doc("msa.pdf", MSA, "unknown")]) if g.key.startswith("attachment:")}
    assert set(gaps) == {"attachment:msa.pdf:Schedule C", "attachment:msa.pdf:Annexure II", "attachment:msa.pdf:Exhibit B"}
    c = gaps["attachment:msa.pdf:Schedule C"]
    assert c.item == "Schedule C (Information Security & Audit Standards)" and c.status == "missing" and c.outreach
    assert c.request == "Please provide Schedule C (Information Security & Audit Standards), referenced in msa.pdf."
    # A reference wrapped to the start of a line is not the attachment; a heading in any document is.
    wrapped = doc("w.pdf", "MASTER SERVICES AGREEMENT\nThe provider complies with\nSchedule C (Information Security).", "unknown")
    assert any(g.key == "attachment:w.pdf:Schedule C" for g in detect_gaps([wrapped]))
    standards = doc("isas.pdf", "SCHEDULE\xa0C\xa0–\xa0INFORMATION SECURITY\nControls.\n\nExhibit B: Fees\nAnnex II.\n", "unknown")
    assert not [g for g in detect_gaps([doc("msa.pdf", MSA, "unknown"), standards]) if g.document == "msa.pdf"
                and g.key.startswith("attachment:")]


def test_public_filings_group_omitted_attachments_and_never_request_them():
    gaps = [g for g in detect_gaps([doc("msa.pdf", MSA, "unknown", data_class="public")]) if g.key.startswith("attachment:")]
    assert len(gaps) == 1 and gaps[0].status == "omitted_from_public_filing" and not gaps[0].outreach
    assert gaps[0].references == ["Annexure II", "Exhibit B", "Schedule C"] and gaps[0].request is None


def test_checklist_classes_and_expired_permits():
    merger = doc("merger.txt", AGREEMENT, "merger_agreement")
    permit = doc("permit.txt", "ENVIRONMENTAL PERMIT No. 12\n\nThis permit expires on June 30, 2024.", "unknown")
    gaps = detect_gaps([merger, permit], today=date(2026, 11, 14))
    keyed = {g.key: g for g in gaps}
    assert keyed["expired:permits_licences"].status == "expired" and keyed["expired:permits_licences"].document == "permit.txt"
    assert keyed["expired:permits_licences"].category_name == "Regulatory, licences and permits"
    assert "checklist:permits_licences" not in keyed and "checklist:capitalization_table" in keyed
    assert "checklist:transaction_agreement" not in keyed
    # A merger agreement's table of contents never satisfies other checklist items.
    toc = doc("m2.txt", "AGREEMENT AND PLAN OF MERGER\nSection 3.10 Employee Benefit Plans\nSection 3.11 Tax Returns",
              "merger_agreement")
    assert "checklist:tax_returns" in {g.key for g in detect_gaps([toc])}
    assert expiry_dates("Licence valid until 31 January 2027; expiration date: 2025-03-01") == [date(2027, 1, 31), date(2025, 3, 1)]


# --- API and HTML --------------------------------------------------------------------------

SECTION_IDS = ("scope", "summary", "matrix", "modules", "missing-documents", "assumptions")


def section_html(html, section_id):
    m = re.search(rf'<section id="{section_id}"[^>]*>(.*?)</section>', html, re.S)
    return m.group(1) if m else ""


def test_report_json_and_html_render_all_six_sections(api):  # noqa: F811
    client, _, _ = api
    matter, analysis = analysed_matter(client)
    assert upload(client, matter["id"], "sha.txt", SHA).status_code == 201  # after the analysis: not in the report
    report = client.get(f"/matters/{matter['id']}/report").json()
    assert report["id"] == analysis["report_id"] == client.get(f"/reports/{analysis['report_id']}").json()["id"]
    assert [d["filename"] for d in report["documents_reviewed"]] == ["merger.txt"] and report["documents_excluded"] == []
    assert len(report["modules"]) == 6 and len(report["matrix"]) == 6
    assert report["executive_summary"][0]["finding_numbers"] == [1]
    assert report["executive_summary"][0]["finding_ids"] == [analysis["finding_ids"][0]]
    assert any("not legal advice" in a for a in report["assumptions"])

    html = client.get(f"/reports/{analysis['report_id']}/html").text
    for section_id in SECTION_IDS:
        body = re.sub(r"<[^>]+>", "", section_html(html, section_id))
        assert len(body.split()) > 3, section_id
    anchors = set(re.findall(r'id="([^"]+)"', html))
    links = re.findall(r'href="#(finding-[^"]+)"', section_html(html, "summary"))
    assert links and all(link in anchors for link in links)
    assert all(f"finding-{fid}" in anchors for fid in analysis["finding_ids"])
    assert "@media print" in html and "break-before: page" in html


def test_report_lists_excluded_documents_with_their_reason(api):  # noqa: F811
    client, _, _ = api
    matter = client.post("/matters", json={"name": "Project Elevate", "jurisdiction": "US"}).json()
    upload(client, matter["id"], "integration.txt", POST_CLOSING)
    upload(client, matter["id"], "sha.txt", SHA)
    upload(client, matter["id"], "merger.txt", MERGER)
    job_id = client.post(f"/matters/{matter['id']}/analyses").json()["id"]
    report_id = client.get(f"/analyses/{job_id}").json()["report_id"]
    report = client.get(f"/reports/{report_id}").json()
    assert [d["filename"] for d in report["documents_excluded"]] == ["integration.txt"]
    # The target's existing shareholders' agreement is reviewed, as a diligence document.
    assert [(d["filename"], d["analysed"]) for d in report["documents_reviewed"]] == [("sha.txt", False), ("merger.txt", True)]
    html = client.get(f"/reports/{report['id']}/html").text
    scope = section_html(html, "scope")
    assert "integration.txt" in scope and "due diligence phase only" in scope and "not part of the agreement analysis" in scope
    assert any("integration.txt" in a for a in report["assumptions"])


def test_reviewer_actions_show_live_and_nothing_internal_leaks(api):  # noqa: F811
    client, _, _ = api
    matter, analysis = analysed_matter(client)
    fid = analysis["finding_ids"][1]
    client.post(f"/findings/{fid}/feedback", json={"action": "overrule", "corrected_value": "Red", "reason": "cap too low"})
    report = client.get(f"/matters/{matter['id']}/report").json()
    module = next(m for m in report["modules"] if m["id"] == fid)
    assert module["review"] == {"status": "overruled", "corrected_value": "Red", "reason": "cap too low"}
    html = client.get(f"/reports/{report['id']}/html").text
    assert "Reviewer correction" in html and "cap too low" in html
    body = (json.dumps(report) + html).lower()
    for leak in ("trace", "langfuse", "mlflow", "served_by", "m-gemini", "summary_raw"):
        assert leak not in body
    assert client.get("/reports/nope").status_code == 404
    empty = client.post("/matters", json={"name": "m"}).json()
    assert client.get(f"/matters/{empty['id']}/report").status_code == 404
