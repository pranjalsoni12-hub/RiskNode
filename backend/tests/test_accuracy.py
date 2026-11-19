"""Analysis accuracy: retrieval scoped to the transaction agreement, the client's side in the prompts
and the side guards, clean deal points, and the materiality threshold in requisitions."""

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from app.analysis import Services
from app.llm import _members, load_config
from app.llm.ledger import ProviderLedger
from app.main import create_app
from datasets.build_question_catalog import display_question, load_catalog
from rag.side_guard import drop_buyer_qualifier, mac_floor, unsupported_disproportionate
from reports.assemble import deal_points
from reports.requisitions import format_amount
from tests.fakes import RoutingClient, fake_lm
from tests.test_api import upload
from tests.test_pipeline import FEE, handlers
from tests.test_retrieval import HashEncoder

SPA = ("SHARE PURCHASE AGREEMENT\n\nbetween the Sellers and the Purchaser.\n\n"
       "Section 7.5 Termination Fee. " + FEE + " pursuant to Section 7.4(b).\n\n"
       + "Section 5.1 Conduct of Business. The Sellers shall procure the ordinary course of business. " * 20)
MSA = ("MASTER SERVICES AGREEMENT\n\nbetween Apex Bank Limited and the Service Provider.\n\n"
       + "Clause 14.2 Change of Control. ZEBRAQUARTZ consent of the Bank is required for any transfer. " * 20)
UNKNOWN_ONLY = ("SERVICES TERMS\n\n" + "Clause 3 Fees. " + FEE + ". ZEBRAQUARTZ terms apply. " * 10)
MAE_QUOTE = ("provided that none of the following shall constitute a Material Adverse Effect: (c) changes in Applicable "
             "Law, including any direction of the RBI; (d) the loss of any customer, vendor or lender relationship")


@pytest.fixture
def scoped_api(tmp_path):
    prompts: list[str] = []

    def facts_fn(prompt):
        prompts.append(prompt)
        return []

    def lm_factory(data_class, region):
        return fake_lm(RoutingClient(handlers(facts_fn=facts_fn)), ProviderLedger(tmp_path / "ledger.db"),
                       name="gemini", trains=True)

    services = Services(db_path=tmp_path / "api.db", qdrant=QdrantClient(":memory:"), encoder=HashEncoder(),
                        lm_factory=lm_factory, certified_model="gemini")
    with TestClient(create_app(services)) as client:
        yield client, prompts


def run(client, *documents):
    matter = client.post("/matters", json={"name": "Falcon", "jurisdiction": "IN"}).json()
    for name, text in documents:
        assert upload(client, matter["id"], name, text).status_code == 201
    job = client.post(f"/matters/{matter['id']}/analyses").json()
    assert client.get(f"/analyses/{job['id']}").json()["status"] == "done"
    return matter


# --- retrieval scope -----------------------------------------------------------------------------

def test_analysis_reads_only_the_transaction_agreement(scoped_api):
    client, prompts = scoped_api
    matter = run(client, ("spa.txt", SPA), ("msa.txt", MSA))
    assert prompts and all("ZEBRAQUARTZ" not in p for p in prompts)
    assert any("ordinary course of business" in p for p in prompts)
    documents = {d["filename"]: d["analysed"] for d in client.get(f"/matters/{matter['id']}").json()["documents"]}
    assert documents == {"spa.txt": True, "msa.txt": False}  # the MSA shows as a diligence document


def test_without_a_recognised_agreement_every_analysed_document_is_read(scoped_api):
    client, prompts = scoped_api
    run(client, ("terms.txt", UNKNOWN_ONLY))
    assert any("ZEBRAQUARTZ" in p for p in prompts)


# --- the client's side ---------------------------------------------------------------------------

def finding(rating="Green", action="Proceed."):
    return {"rating": rating, "rationale": "Exclusions are broad.", "fact_ids": ["E1"], "recommended_action": action,
            "clause_found": True}


def test_buy_side_mae_with_counterparty_and_law_carve_outs_is_never_green():
    f = finding()
    assert mac_floor("buy", "material_adverse_change", f, [{"quote": MAE_QUOTE}], ["no carve-back here"])
    assert f["rating"] == "Amber" and "customer, vendor or lender loss" in f["rationale"]
    assert "changes in law or regulation" in f["rationale"]


def test_mae_floor_respects_a_carve_back_the_side_and_other_dimensions():
    with_carve_back = finding()
    assert not mac_floor("buy", "material_adverse_change", with_carve_back, [{"quote": MAE_QUOTE}],
                         ["except to the extent such matters have a disproportionate effect on the Company"])
    vendor = finding()
    assert not mac_floor("vendor", "material_adverse_change", vendor, [{"quote": MAE_QUOTE}], [])
    other = finding()
    assert not mac_floor("buy", "interim_covenants", other, [{"quote": MAE_QUOTE}], [])
    assert with_carve_back["rating"] == vendor["rating"] == other["rating"] == "Green"


def test_a_purchaser_is_never_told_to_add_a_knowledge_qualifier():
    f = finding("Amber", "Negotiate to expand the definition of Sellers' Knowledge, or at least impose a duty to make "
                         "reasonable inquiries, and consider adding a knowledge qualifier (e.g., \"to the best of their "
                         "knowledge\") to protect the buyer.")
    assert drop_buyer_qualifier("buy", f)
    assert "knowledge qualifier (" not in f["recommended_action"] and "protect the buyer" not in f["recommended_action"]
    assert f["recommended_action"].startswith("Negotiate to expand the definition of Sellers' Knowledge")
    assert f["recommended_action"].endswith("Resist any further knowledge qualifiers in the sellers' favour.")
    seller = finding("Amber", "Consider adding a knowledge qualifier to the IP warranty.")
    assert not drop_buyer_qualifier("vendor", seller)


def test_disproportionate_impact_answers_need_the_words_in_the_text():
    catalog = {q["id"]: q for q in load_catalog()}
    asked = [q["id"] for q in catalog.values() if "disproportionate" in q["text"]][:2]
    answers = [{"question_id": asked[0], "options": ["Yes"]}, {"question_id": asked[1], "options": ["No"]}]
    assert unsupported_disproportionate(answers, catalog, ["(d) the loss of any customer"]) == 1
    assert answers[0]["options"] == ["No"]
    kept = [{"question_id": asked[0], "options": ["Yes"]}]
    assert unsupported_disproportionate(kept, catalog, ["disproportionately affects the Company"]) == 0
    assert kept[0]["options"] == ["Yes"]


def test_the_client_side_reaches_the_rating_prompt(tmp_path):
    prompts = []
    hs = handlers()
    finding_handler = hs["finding"]
    hs["finding"] = lambda p: prompts.append(p) or finding_handler(p)
    services = Services(db_path=tmp_path / "api.db", qdrant=QdrantClient(":memory:"), encoder=HashEncoder(),
                        lm_factory=lambda d, r: fake_lm(RoutingClient(hs), ProviderLedger(tmp_path / "l.db"),
                                                        name="gemini", trains=True), certified_model="gemini")
    with TestClient(create_app(services)) as client:
        matter = client.post("/matters", json={"name": "Sell", "jurisdiction": "IN",
                                               "profile": {"side": "vendor"}}).json()
        upload(client, matter["id"], "spa.txt", SPA)
        client.post(f"/matters/{matter['id']}/analyses")
    assert prompts and all("sell-side (acting for the sellers)" in p for p in prompts)


# --- deal points ---------------------------------------------------------------------------------

def test_deal_point_labels_lose_dataset_suffixes_and_duplicates():
    catalog = load_catalog()
    labels = {q["id"]: display_question(q["text"]) for q in catalog}
    assert not any(l.lower().endswith(("answer", "(y/n)", "(y/")) for l in labels.values())
    assert labels["qc27a1dbd"] == "Knowledge Definition limited to one or more identified persons"
    rows = deal_points([{"question_id": "q9d9634f8", "options": []},
                        {"question_id": "qbb6fd683", "options": ["Arising from/out of"]},
                        {"question_id": "q67f3002f", "options": []}, {"question_id": "qba095565", "options": []}],
                       labels)
    assert [r.question for r in rows] == ["Relational language (MAE carveout)",
                                          "Acquisition Proposal required to be publicly disclosed"]
    assert rows[0].options == ["Arising from/out of"]


# --- materiality and keys ------------------------------------------------------------------------

def test_amounts_use_lakh_grouping_for_rupees():
    assert format_amount(5_000_000, "INR") == "INR 50,00,000"
    assert format_amount(123_456_789, "INR") == "INR 12,34,56,789"
    assert format_amount(5_000_000, "USD") == "USD 5,000,000"
    assert format_amount(1500.5, "EUR") == "EUR 1,500.50"


def test_materiality_threshold_reaches_the_request_and_follows_the_profile(scoped_api):
    client, _ = scoped_api
    profile = {"materiality_amount": 5_000_000, "currency": "INR"}
    matter = client.post("/matters", json={"name": "Falcon", "jurisdiction": "IN", "profile": profile}).json()
    upload(client, matter["id"], "spa.txt", SPA)

    def schedule_request():
        rows = client.post(f"/matters/{matter['id']}/requisitions/generate").json()["requisitions"]
        return next(r for r in rows if r["category"] == "material_contracts" and r["priority"] == "high")

    assert schedule_request()["text"].endswith("above the agreed materiality threshold (INR 50,00,000).")
    client.patch(f"/matters/{matter['id']}", json={"profile": {**profile, "materiality_amount": 7_500_000}})
    row = schedule_request()
    assert row["text"].endswith("(INR 75,00,000).")
    edited = "Please provide the material contracts schedule, with values."
    assert client.patch(f"/requisitions/{row['id']}", json={"text": edited}).status_code == 200
    assert schedule_request()["text"] == edited  # counsel's wording is never regenerated


def test_api_keys_are_stripped_when_read():
    members = _members((load_config().get("groq"),), {"GROQ_API_KEY": "  gsk_example\n"}, 10)
    assert members[0].client.api_key == "gsk_example"
