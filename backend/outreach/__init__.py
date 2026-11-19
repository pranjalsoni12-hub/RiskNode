"""Requests to the target: an email, a short message and a call checklist built from requisitions.

Everything is written by code from the requisition text, domain, reference and priority. Internal
notes, findings, ratings, protections and triage never reach it, and requests counsel typed are
checked against the requisition guard again. Sending is off by default (OUTREACH_MODE=sandbox):
counsel copies the text or opens it in their own mail app. With OUTREACH_MODE=live and a Postmark
server token and from-address, an email goes out only when a person types the recipient and
confirms it, and every send is logged in outreach_log (architecture.md section 7).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass

from app.schemas import OutreachDraftOut, OutreachItemOut, RequisitionOut

POSTMARK_URL = "https://api.postmarkapp.com/email"
TIMEOUT_S = 20
EMAIL = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[A-Za-z]{2,}$")
_PREFIX = re.compile(r"^Please provide:?\s*", re.I)
GUARDED_SOURCES = ("manual", "finding")  # typed by counsel; generated requests are code-written


@dataclass(frozen=True)
class LiveConfig:
    token: str
    sender: str


def live_config() -> LiveConfig | None:
    """The Postmark settings when live sending is switched on and complete; None means sandbox."""
    if os.environ.get("OUTREACH_MODE", "sandbox").strip().lower() != "live":
        return None
    token = os.environ.get("POSTMARK_SERVER_TOKEN", "").strip()
    sender = os.environ.get("OUTREACH_FROM_ADDRESS", "").strip()
    return LiveConfig(token, sender) if token and sender else None


def items_for(requisitions: Sequence[RequisitionOut]) -> list[OutreachItemOut]:
    return [OutreachItemOut(requisition_id=r.id, number=r.number, category_name=r.category_name, priority=r.priority,
                            text=r.text, reference=r.reference) for r in requisitions]


def _ask(text: str) -> str:
    """'Please provide: Tax audit reports.' -> 'Tax audit reports.' for a numbered list."""
    stripped = _PREFIX.sub("", text.strip())
    return stripped[:1].upper() + stripped[1:] if stripped else text


def _by_domain(items: Sequence[OutreachItemOut]) -> dict[str, list[OutreachItemOut]]:
    groups: dict[str, list[OutreachItemOut]] = {}
    for item in items:
        groups.setdefault(item.category_name, []).append(item)
    return groups


def subject_for(deal_name: str) -> str:
    return f"Due diligence requests: {deal_name}"[:200]


def email_body(items: Sequence[OutreachItemOut]) -> str:
    lines = ["Dear Counsel,", "",
             "In connection with the proposed transaction, please provide the documents and information listed below. "
             "If an item is not available or does not apply, please say so against its number.", ""]
    for domain, group in _by_domain(items).items():
        lines.append(domain)
        for item in group:
            ref = f" (ref. {item.reference})" if item.reference else ""
            flag = " [priority]" if item.priority == "high" else ""
            lines.append(f"  {item.number}. {_ask(item.text)}{ref}{flag}")
        lines.append("")
    lines += ["Please upload the documents to the data room, or reply to this email, quoting the request numbers.",
              "", "Kind regards,"]
    return "\n".join(lines)


def message_body(items: Sequence[OutreachItemOut]) -> str:
    high = [i for i in items if i.priority == "high"]
    rest = [i for i in items if i.priority != "high"]
    lines = [f"Diligence follow-up: {len(items)} open request{'s' if len(items) != 1 else ''}", ""]
    for title, group in (("Priority", high), ("Other requests", rest)):
        if group:
            lines.append(f"*{title}*")
            lines += [f"• #{i.number} {_ask(i.text)}" for i in group]
            lines.append("")
    lines.append("Please share these through the data room. Thank you.")
    return "\n".join(lines)


def call_body(items: Sequence[OutreachItemOut]) -> str:
    lines = ["Diligence call with target counsel: talking points", ""]
    for domain, group in _by_domain(items).items():
        lines.append(domain)
        lines += [f"  [ ] #{i.number} {_ask(i.text)}" for i in group]
        lines.append("")
    lines.append("For each item: confirm whether it exists, who will provide it, and by when.")
    return "\n".join(lines).rstrip()


def compose(channel: str, deal_name: str, requisitions: Sequence[RequisitionOut]) -> OutreachDraftOut:
    items = items_for(requisitions)
    if channel == "email":
        return OutreachDraftOut(channel="email", subject=subject_for(deal_name), body=email_body(items), items=items)
    body = message_body(items) if channel == "message" else call_body(items)
    return OutreachDraftOut(channel=channel, subject=None, body=body, items=items)


class SendError(RuntimeError):
    pass


def postmark_send(config: LiveConfig, *, to: str, subject: str, body: str) -> str:
    """Send one plain-text email; returns Postmark's message id. Raises SendError on any failure."""
    payload = json.dumps({"From": config.sender, "To": to, "Subject": subject, "TextBody": body,
                          "MessageStream": "outbound"}).encode()
    request = urllib.request.Request(POSTMARK_URL, data=payload, method="POST", headers={
        "Accept": "application/json", "Content-Type": "application/json", "X-Postmark-Server-Token": config.token,
        "User-Agent": "risknode-outreach/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            reply = json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise SendError(f"the mail service refused the message (HTTP {exc.code}): {detail}") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise SendError(f"the mail service could not be reached: {type(exc).__name__}") from None
    if reply.get("ErrorCode", 0) != 0:
        raise SendError(f"the mail service refused the message: {str(reply.get('Message', ''))[:300]}")
    return str(reply.get("MessageID", ""))
