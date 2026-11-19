"""Deal memory: reviewer decisions become precedents other deals can search; closed deals stay browsable."""

import json

from db import connect
from tests.test_api import analysed_matter, api  # noqa: F401  (fixture)


def precedents(client, **params):
    response = client.get("/precedents", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_verify_overrule_and_triage_become_precedents_once(api):  # noqa: F811
    client, services, _ = api
    matter, analysis = analysed_matter(client)
    f1, f2, f3 = analysis["finding_ids"][:3]
    client.post(f"/findings/{f1}/feedback", json={"action": "verify", "reason": "Market for Indian SPAs."})
    client.post(f"/findings/{f1}/feedback", json={"action": "verify", "reason": "Confirmed on second read."})
    client.post(f"/findings/{f2}/feedback", json={"action": "overrule", "corrected_value": "red",
                                                  "reason": "Uncapped exposure for this target."})
    client.post(f"/findings/{f3}/feedback", json={"action": "flag", "reason": "Check with partner"})
    client.put(f"/findings/{f3}/triage", json={"protection": "escrow", "note": "Escrow 10% for 18 months agreed."})

    rows = precedents(client)
    assert sorted(r["kind"] for r in rows) == ["overruled", "triaged", "verified"]  # one per finding and kind; no flag
    by_kind = {r["kind"]: r for r in rows}
    assert by_kind["verified"]["counsel_note"] == "Confirmed on second read."
    assert by_kind["overruled"]["reviewer_rating"] == "Red" and by_kind["overruled"]["rating"] == "Amber"
    assert by_kind["triaged"]["protection"] == "escrow" and by_kind["triaged"]["deal_name"] == "Project Elevate"
    assert all(r["side"] == "buy" and r["position"] for r in rows)

    # No quoted clause or rationale from the deal's documents is copied into the log.
    conn = connect(services.db_path)
    stored = [dict(r) for r in conn.execute("SELECT * FROM precedents")]
    quotes = [f["quote"] for r in conn.execute("SELECT facts_json FROM findings") for f in json.loads(r["facts_json"])]
    conn.close()
    assert quotes and not any(q in json.dumps(stored) for q in quotes)

    client.put(f"/findings/{f3}/triage", json={"protection": "none", "note": ""})
    assert sorted(r["kind"] for r in precedents(client)) == ["overruled", "verified"]


def test_search_filters_by_text_dimension_and_other_deals(api):  # noqa: F811
    client, _, _ = api
    first, a1 = analysed_matter(client)
    second, a2 = analysed_matter(client)
    client.put(f"/findings/{a1['finding_ids'][0]}/triage", json={"protection": "specific_indemnity",
                                                                 "note": "Tax indemnity agreed"})
    client.put(f"/findings/{a2['finding_ids'][1]}/triage", json={"protection": "cp", "note": "Lender NOC as a CP"})

    assert [r["matter_id"] for r in precedents(client, exclude_matter=second["id"])] == [first["id"]]
    assert [r["counsel_note"] for r in precedents(client, q="lender noc")] == ["Lender NOC as a CP"]
    dimension = next(f for f in client.get(f"/matters/{first['id']}/findings").json()
                     if f["id"] == a1["finding_ids"][0])["dimension"]
    assert {r["dimension"] for r in precedents(client, dimension=dimension)} == {dimension}
    assert client.get("/precedents", params={"dimension": "astrology"}).status_code == 422


def test_closed_deals_keep_their_report_requisitions_and_triage(api):  # noqa: F811
    client, _, _ = api
    matter, analysis = analysed_matter(client)
    mid = matter["id"]
    client.post(f"/matters/{mid}/requisitions/generate")
    client.put(f"/findings/{analysis['finding_ids'][0]}/triage", json={"protection": "cp", "note": "n"})
    assert client.delete(f"/matters/{mid}").json()["status"] == "closed"
    listed = {m["id"]: m["status"] for m in client.get("/matters").json()}
    assert listed[mid] == "closed"
    report = client.get(f"/reports/{analysis['report_id']}").json()
    assert len(report["modules"]) == 6 and report["modules"][0]["triage"]["protection"] == "cp"
    assert client.get(f"/matters/{mid}/requisitions").json()
    assert precedents(client)  # the precedent outlives the deal's workspace
