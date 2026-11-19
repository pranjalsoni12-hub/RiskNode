"""Outreach to the target: code-written email, message and call checklist; guarded; sandbox by default."""

import json
import re

import pytest

import outreach
from tests.test_api import analysed_matter, api  # noqa: F401  (fixture)

NOTE = "internal: push hard on this one"


def matter_with_requests(client):
    matter, analysis = analysed_matter(client)
    mid = matter["id"]
    rows = client.post(f"/matters/{mid}/requisitions/generate").json()["requisitions"]
    client.patch(f"/requisitions/{rows[0]['id']}", json={"note": NOTE})
    manual = client.post(f"/matters/{mid}/requisitions", json={"text": "Please provide the board minutes approving the "
                                                                      "data-centre lease.", "priority": "high"}).json()
    return mid, analysis, [rows[0]["id"], rows[1]["id"], manual["id"]]


@pytest.mark.parametrize("channel", ["email", "message", "call"])
def test_drafts_carry_only_the_requests(api, channel):  # noqa: F811
    client, _, _ = api
    mid, analysis, ids = matter_with_requests(client)
    draft = client.post(f"/matters/{mid}/outreach/compose", json={"requisition_ids": ids, "channel": channel}).json()
    assert [i["requisition_id"] for i in draft["items"]] == sorted(ids, key=lambda i: next(
        x["number"] for x in draft["items"] if x["requisition_id"] == i))
    body = draft["body"]
    assert "board minutes approving the data-centre lease" in body
    assert NOTE not in body
    finding = next(f for f in client.get(f"/matters/{mid}/findings").json() if f["id"] == analysis["finding_ids"][0])
    assert not re.search(r"\b(?:Red|Amber|Green)\b", body)
    for text in (finding["rationale"], finding["recommended_action"], *(f["quote"] for f in finding["facts"])):
        assert len(text) < 4 or text not in body  # the offline fake writes one-letter rationales
    assert (draft["subject"] or "").startswith("Due diligence requests: ") == (channel == "email")


def test_a_request_from_another_deal_is_refused(api):  # noqa: F811
    client, _, _ = api
    mid, _, ids = matter_with_requests(client)
    other = client.post("/matters", json={"name": "Other", "jurisdiction": "US"}).json()
    response = client.post(f"/matters/{other['id']}/outreach/compose", json={"requisition_ids": ids, "channel": "email"})
    assert response.status_code == 422


def test_sending_is_off_in_sandbox_mode(api, monkeypatch):  # noqa: F811
    client, _, _ = api
    monkeypatch.delenv("OUTREACH_MODE", raising=False)
    assert client.get("/outreach/config").json() == {"mode": "sandbox"}
    mid, _, ids = matter_with_requests(client)
    monkeypatch.setattr(outreach, "postmark_send", lambda *a, **k: pytest.fail("sandbox must never send"))
    response = client.post(f"/matters/{mid}/outreach/send", json={
        "requisition_ids": ids, "recipient": "counsel@target.example", "subject": "Due diligence requests",
        "idempotency_key": "key-00000001"})
    assert response.status_code == 409


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("OUTREACH_MODE", " live ")
    monkeypatch.setenv("POSTMARK_SERVER_TOKEN", "server-token\n")
    monkeypatch.setenv("OUTREACH_FROM_ADDRESS", "deals@firm.example")
    sent = []

    def fake_send(config, *, to, subject, body):
        sent.append({"token": config.token, "from": config.sender, "to": to, "subject": subject, "body": body})
        return f"msg-{len(sent)}"

    monkeypatch.setattr(outreach, "postmark_send", fake_send)
    return sent


def test_live_send_logs_marks_sent_and_is_idempotent(api, live):  # noqa: F811
    client, services, _ = api
    assert client.get("/outreach/config").json() == {"mode": "live"}
    mid, _, ids = matter_with_requests(client)
    payload = {"requisition_ids": ids, "recipient": " counsel@target.example ", "subject": "Due diligence requests",
               "idempotency_key": "key-00000002"}
    first = client.post(f"/matters/{mid}/outreach/send", json=payload)
    assert first.status_code == 200 and first.json() == {"status": "sent", "sent": 3}
    again = client.post(f"/matters/{mid}/outreach/send", json=payload)
    assert again.status_code == 200 and len(live) == 1  # same key: never sent twice
    assert live[0]["token"] == "server-token" and live[0]["to"] == "counsel@target.example" and NOTE not in live[0]["body"]
    statuses = {r["id"]: r["status"] for r in client.get(f"/matters/{mid}/requisitions").json()}
    assert all(statuses[i] == "sent" for i in ids)
    from db import connect
    conn = connect(services.db_path)
    log = conn.execute("SELECT * FROM outreach_log").fetchall()
    conn.close()
    assert len(log) == 1 and log[0]["status"] == "sent" and log[0]["message_ref"] == "msg-1"
    assert json.loads(log[0]["requisition_ids_json"]) and log[0]["recipient"] == "counsel@target.example"


def test_live_send_refuses_bad_recipients_guarded_subjects_and_records_failures(api, live, monkeypatch):  # noqa: F811
    client, services, _ = api
    mid, _, ids = matter_with_requests(client)
    base = {"requisition_ids": ids, "subject": "Due diligence requests", "idempotency_key": "key-00000003"}
    assert client.post(f"/matters/{mid}/outreach/send", json={**base, "recipient": "a@b.example, c@d.example"}).status_code == 422
    assert client.post(f"/matters/{mid}/outreach/send", json={**base, "recipient": "a@b.example",
                                                              "subject": "Red flags: escrow needed"}).status_code == 422

    def refuse(*a, **k):
        raise outreach.SendError("the mail service refused the message (HTTP 422): bad sender")

    monkeypatch.setattr(outreach, "postmark_send", refuse)
    failed = client.post(f"/matters/{mid}/outreach/send", json={**base, "recipient": "a@b.example"})
    assert failed.status_code == 502
    assert {r["status"] for r in client.get(f"/matters/{mid}/requisitions").json() if r["id"] in ids} == {"open"}
    assert not live


def test_closed_deals_cannot_send(api, live):  # noqa: F811
    client, _, _ = api
    mid, _, ids = matter_with_requests(client)
    client.delete(f"/matters/{mid}")
    response = client.post(f"/matters/{mid}/outreach/send", json={
        "requisition_ids": ids, "recipient": "a@b.example", "subject": "Due diligence requests",
        "idempotency_key": "key-00000004"})
    assert response.status_code == 409 and not live
