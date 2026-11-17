"""Missing Documents Schedule and data-room coverage: code-first gap detection (architecture.md
section 7, "Detect").

Three kinds of gap, all found without an LLM:
* schedules the agreements reference but the matter doesn't contain;
* checklist items (`checklists/standard_dd.yaml`, v2) that apply to the matter but are absent;
* documents of an expiring class whose stated expiry date has passed.

Which checklist items apply depends on the deal jurisdiction, the deal type and the flags in the
matter profile. `detect: manual` items are never reported missing: their status is the
associate's (through requisitions), though an upload that matches them still counts.

Agreements filed on SEC EDGAR routinely omit their schedules (Reg S-K Item 601(a)(5)). A
reference from a public document, or from one that states the omission, is reported as
`omitted_from_public_filing` and is never eligible for outreach or requisition.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

CHECKLIST_PATH = Path(__file__).resolve().parents[1] / "checklists" / "standard_dd.yaml"
AGREEMENT_TYPES = {"merger_agreement", "share_purchase_agreement", "asset_purchase_agreement"}
AGREEMENT_DEAL_TYPE = {"merger_agreement": "merger_scheme", "share_purchase_agreement": "share_purchase",
                       "asset_purchase_agreement": "asset_transfer"}
JURISDICTIONS = {"IN": "IN", "INDIA": "IN", "US": "US", "USA": "US"}
CONDITIONS = {"listed_target", "foreign_investment", "regulated_sector", "manufacturing", "government_business",
              "export_unit"}
DEAL_TYPES = {"share_purchase", "asset_transfer", "merger_scheme", "public_tender"}
STAGES = {"diligence", "pre_signing", "pre_closing"}
ITEM_KEYS = {"id", "name", "doc_types", "patterns", "jurisdictions", "deal_types", "condition", "lookback", "detect",
             "expires", "rep", "stage", "sources"}
TITLE_CHARS = 1_500
MAX_LISTED = 25
SCHEDULE_CATEGORY = "deal_documents"

_SEC = r"(\d+(?:\.\d+)+(?:\s?\([a-z0-9]{1,4}\))*)"
_PARTY = r"(?:(Company|Seller|Sellers|Parent|Buyer|Purchaser|Target|Vendor)['’]?s?\s+)?"
_KIND = r"Disclosure\s+(Letter|Schedules?)"
_DISCLOSURE_REFS = (
    re.compile(rf"\bSection\s+{_SEC}\s+of\s+the\s+{_PARTY}{_KIND}", re.I),           # Section 3.4(a) of the Company Disclosure Letter
    re.compile(rf"\b{_PARTY}{_KIND}\s+(?:Section|§)\s?{_SEC}", re.I),                 # Company Disclosure Schedule Section 3.4
)
_NUMBERED_SCHEDULE = re.compile(rf"\bSchedule\s+{_SEC}", re.I)                          # Schedule 3.4 (SPA style)
# Schedule C (Information Security Standards), Annexure II, Appendix B, Exhibit A: attachments named by a
# capital letter or a roman numeral, usually attached to the same agreement.
_ATTACHMENT_KIND = r"(?i:schedule|annex(?:ure)?|appendix|exhibit)"
_LETTERED = re.compile(rf"\b({_ATTACHMENT_KIND})\s+([IVX]{{1,6}}|[A-Z]{{1,2}})(?!\w|[.-]\d)"
                       r"(?:\s*\(((?:[^()]|\([^()]{1,40}\)){3,120})\))?")  # one nested level: (… (Form CHG-1))
_OMISSION = re.compile(r"Item\s+601\s?\(a\)\s?\(5\)|(?:schedules|exhibits)\b[^.]{0,120}\bomitted\b", re.I)

_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")
_M = "(" + "|".join(_MONTHS) + ")"
_DATE_FORMS = (
    (re.compile(rf"{_M}\s+(\d{{1,2}}),?\s+(\d{{4}})", re.I), lambda g: (int(g[2]), _MONTHS.index(g[0].lower()) + 1, int(g[1]))),
    (re.compile(rf"(\d{{1,2}})\s+{_M},?\s+(\d{{4}})", re.I), lambda g: (int(g[2]), _MONTHS.index(g[1].lower()) + 1, int(g[0]))),
    (re.compile(r"(\d{4})-(\d{2})-(\d{2})"), lambda g: (int(g[0]), int(g[1]), int(g[2]))),
    (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"), lambda g: (int(g[2]), int(g[0]), int(g[1]))),
)
_EXPIRY = re.compile(r"\b(?:expir(?:es|y|ation)(?:\s+date)?|valid\s+(?:until|through|thru)|in\s+force\s+until)\b", re.I)
EXPIRY_WINDOW = 50  # characters after the keyword searched for the date


@dataclass
class Gap:
    key: str
    item: str
    kind: str                  # referenced_schedule | checklist | expired
    status: str                # missing | expired | omitted_from_public_filing
    detail: str
    document: str | None = None
    references: list[str] = field(default_factory=list)
    category: str = SCHEDULE_CATEGORY
    category_name: str = ""
    workstream: str = "legal"
    item_id: str | None = None
    request: str | None = None  # requisition wording, when the default "for sections …" doesn't fit

    @property
    def outreach(self) -> bool:
        return self.status != "omitted_from_public_filing"

    def as_dict(self) -> dict:
        return {"key": self.key, "item": self.item, "kind": self.kind, "status": self.status, "detail": self.detail,
                "document": self.document, "references": self.references, "outreach": self.outreach,
                "category": self.category, "category_name": self.category_name, "workstream": self.workstream,
                "item_id": self.item_id}


@dataclass
class ItemStatus:
    item: dict
    status: str                # received | missing | expired | manual | not_applicable
    documents: list[str] = field(default_factory=list)
    expired_on: date | None = None


@dataclass
class Checklist:
    sources: dict[str, str]
    categories: list[dict]

    @property
    def items(self) -> list[dict]:
        return [item for c in self.categories for item in c["items"]]

    def category(self, category_id: str) -> dict | None:
        return next((c for c in self.categories if c["id"] == category_id), None)


@lru_cache(maxsize=4)
def load_checklist(path: Path = CHECKLIST_PATH) -> Checklist:
    """Load and validate the checklist; every item gets its category, workstream and compiled patterns."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    sources, seen = data["sources"], set()
    for category in data["categories"]:
        for item in category["items"]:
            where = f"{category['id']}.{item.get('id')}"
            unknown = set(item) - ITEM_KEYS
            if unknown:
                raise ValueError(f"{where}: unknown fields {sorted(unknown)}")
            if item["id"] in seen:
                raise ValueError(f"{where}: duplicate id")
            seen.add(item["id"])
            if not item.get("sources") or set(item["sources"]) - set(sources):
                raise ValueError(f"{where}: sources must be keys of the header")
            if item.get("condition") not in (None, *CONDITIONS):
                raise ValueError(f"{where}: unknown condition {item['condition']!r}")
            if set(item.get("deal_types", [])) - DEAL_TYPES or set(item.get("jurisdictions", ["IN", "US"])) - {"IN", "US"}:
                raise ValueError(f"{where}: unknown deal type or jurisdiction")
            if item.get("detect", "title") not in ("title", "manual") or item.get("stage", "diligence") not in STAGES:
                raise ValueError(f"{where}: bad detect or stage")
            if item.get("detect", "title") == "title" and not (item.get("doc_types") or item.get("patterns")):
                raise ValueError(f"{where}: a title-detected item needs doc_types or patterns")
            item["_patterns"] = [re.compile(p, re.I) for p in item.get("patterns", [])]
            item["_category"], item["_category_name"] = category["id"], category["name"]
            item["_workstream"] = category["workstream"]
    return Checklist(sources=sources, categories=data["categories"])


def normalize_jurisdiction(jurisdiction: str | None) -> str | None:
    """IN or US; anything else (UK, EEA ...) applies both sets of items."""
    return JURISDICTIONS.get((jurisdiction or "").upper())


def deal_type_of(documents: Sequence[Mapping], profile: Mapping | None) -> str | None:
    if profile and profile.get("deal_type"):
        return profile["deal_type"]
    for doc in documents:
        if doc["scope"] == "in_scope" and doc["doc_type"] in AGREEMENT_DEAL_TYPE:
            return AGREEMENT_DEAL_TYPE[doc["doc_type"]]
    return None


def applies(item: Mapping, jurisdiction: str | None, deal_type: str | None, profile: Mapping | None) -> bool:
    if jurisdiction and jurisdiction not in item.get("jurisdictions", ["IN", "US"]):
        return False
    if deal_type and item.get("deal_types") and deal_type not in item["deal_types"]:
        return False
    condition = item.get("condition")
    return condition is None or bool(profile and profile.get(condition))


def lookback_text(item: Mapping, profile: Mapping | None) -> str | None:
    lookback = item.get("lookback")
    if lookback == "inception":
        return "since incorporation"
    if isinstance(lookback, int):
        years = max(lookback, int((profile or {}).get("lookback_years") or 0))
        return f"last {years} years"
    return None


def _section_sort(section: str) -> list:
    return [int(p) if p.isdigit() else p for p in re.findall(r"\d+|[a-z]+", section)]


def _listed(sections: Sequence[str]) -> str:
    shown = ", ".join(sections[:MAX_LISTED])
    return shown + (f" and {len(sections) - MAX_LISTED} more" if len(sections) > MAX_LISTED else "")


def referenced_schedules(text: str) -> dict[str, set[str]]:
    """{"Company Disclosure Letter": {"3.4(a)", ...}, "Schedules": {...}} referenced in a text."""
    refs: dict[str, set[str]] = {}
    for pattern in _DISCLOSURE_REFS:
        for m in pattern.finditer(text):
            groups = m.groups()
            section = groups[0] if pattern is _DISCLOSURE_REFS[0] else groups[2]
            party, kind = (groups[1], groups[2]) if pattern is _DISCLOSURE_REFS[0] else (groups[0], groups[1])
            name = " ".join(x for x in ((party or "").title(), "Disclosure", "Letter" if kind.lower() == "letter" else "Schedule") if x)
            refs.setdefault(name, set()).add(re.sub(r"\s+", "", section))
    for m in _NUMBERED_SCHEDULE.finditer(text):
        refs.setdefault("Schedules", set()).add(re.sub(r"\s+", "", m.group(1)))
    return refs


def referenced_attachments(text: str) -> dict[str, str | None]:
    """{"Schedule C": "Information Security & Audit Standards", "Annexure II": None, ...}: lettered and
    roman-numeral attachments a text references, with the first parenthesised title given for each."""
    refs: dict[str, str | None] = {}
    for m in _LETTERED.finditer(text):
        label = f"{m.group(1).title()} {m.group(2)}"
        title = re.sub(r"\s+", " ", m.group(3)).strip() if m.group(3) else None
        if refs.get(label) is None:
            refs[label] = title
    return refs


def _has_attachment(text: str, label: str) -> bool:
    """A heading line for the attachment: the label alone, or followed by a dash, colon or full stop. A
    reference wrapped onto the start of a line ("Schedule C (Information …") doesn't count."""
    kind, ident = label.split(" ", 1)
    kind = r"annex(?:ure)?" if kind.lower().startswith("annex") else re.escape(kind)
    gap = r"[^\S\r\n]"  # any space but a line break; PDF headings often extract with non-breaking spaces
    return re.search(rf"(?im)^{gap}*{kind}{gap}+{re.escape(ident)}{gap}*(?:$|[-–—:.])", text) is not None


def _has_heading(text: str, section: str, word: str = "Section") -> bool:
    base = re.match(r"\d+(?:\.\d+)+", section).group(0)
    return re.search(rf"(?m)^\s*(?:{word}\s+)?{re.escape(base)}(?!\d)", text, re.I) is not None


def expiry_dates(text: str) -> list[date]:
    out = []
    for m in _EXPIRY.finditer(text):
        window = re.split(r"[.;\n]", text[m.end() : m.end() + EXPIRY_WINDOW], maxsplit=1)[0]
        for pattern, parse in _DATE_FORMS:
            d = pattern.search(window)
            if d:
                try:
                    out.append(date(*parse(d.groups())))
                except ValueError:
                    pass
                break
    return out


def _satisfies(item: Mapping, doc: Mapping) -> bool:
    if doc["doc_type"] in item.get("doc_types", []):
        return True
    if doc["doc_type"] != "unknown":
        return False
    head = f"{doc['filename']}\n{doc['text'][:TITLE_CHARS]}"
    return any(p.search(head) for p in item["_patterns"])


def coverage(documents: Sequence[Mapping], today: date | None = None, *, jurisdiction: str | None = None,
             profile: Mapping | None = None) -> list[ItemStatus]:
    """The status of every checklist item for this matter, in checklist order."""
    today = today or date.today()
    docs = [d for d in documents if d["scope"] == "in_scope"]
    region, deal_type = normalize_jurisdiction(jurisdiction), deal_type_of(docs, profile)
    out = []
    for item in load_checklist().items:
        if not applies(item, region, deal_type, profile):
            out.append(ItemStatus(item, "not_applicable"))
            continue
        matches = [d for d in docs if _satisfies(item, d)]
        if not matches:
            out.append(ItemStatus(item, "manual" if item.get("detect") == "manual" else "missing"))
            continue
        past = [x for d in matches for x in expiry_dates(d["text"]) if x < today] if item.get("expires") else []
        current = [d for d in matches if not any(x < today for x in expiry_dates(d["text"]))] if past else matches
        if past and not current:
            out.append(ItemStatus(item, "expired", [d["filename"] for d in matches], max(past)))
        else:
            out.append(ItemStatus(item, "received", [d["filename"] for d in matches]))
    return out


def schedule_gaps(documents: Sequence[Mapping]) -> list[Gap]:
    docs = [d for d in documents if d["scope"] == "in_scope"]
    schedules = [d for d in docs if d["doc_type"] == "disclosure_schedule"]
    category = load_checklist().category(SCHEDULE_CATEGORY)
    gaps: list[Gap] = []
    for doc in (d for d in docs if d["doc_type"] in AGREEMENT_TYPES or d["doc_type"] == "unknown"):
        omitted = doc["data_class"] == "public" or bool(_OMISSION.search(doc["text"]))
        others = [d for d in docs if d is not doc]
        for name, sections in sorted(referenced_schedules(doc["text"]).items()):
            if name == "Schedules":
                missing = [s for s in sections if not any(_has_heading(d["text"], s, "Schedule") for d in others)]
            elif schedules:
                missing = [s for s in sections if not any(_has_heading(d["text"], s) for d in schedules)]
            else:
                missing = list(sections)
            if not missing:
                continue
            missing.sort(key=_section_sort)
            partial = name != "Schedules" and bool(schedules)
            status = "missing" if partial or not omitted else "omitted_from_public_filing"
            if status == "omitted_from_public_filing":
                detail = (f"Referenced for {len(missing)} sections but not part of the filed agreement; public filings "
                          "routinely omit schedules (Reg S-K Item 601(a)(5)).")
            elif partial:
                detail = f"The disclosure schedules provided have no heading for {len(missing)} referenced sections."
            else:
                detail = f"Referenced for {len(missing)} sections; not provided."
            gaps.append(Gap(f"schedule:{doc['filename']}:{name}", name, "referenced_schedule", status,
                            detail + f" Sections: {_listed(missing)}.", doc["filename"], missing,
                            category=category["id"], category_name=category["name"], workstream=category["workstream"]))
        attachments = {label: title for label, title in sorted(referenced_attachments(doc["text"]).items())
                       if not any(_has_attachment(d["text"], label) for d in docs)}  # including the referencing one
        common = dict(category=category["id"], category_name=category["name"], workstream=category["workstream"])
        if attachments and omitted:  # one row for a filing's exhibits, never requested
            gaps.append(Gap(f"attachment:{doc['filename']}", "Attachments", "referenced_schedule",
                            "omitted_from_public_filing",
                            f"Referenced but not part of the filed agreement; public filings routinely omit them. "
                            f"Attachments: {', '.join(attachments)}.", doc["filename"], list(attachments), **common))
        elif attachments:
            for label, title in attachments.items():
                item = f"{label} ({title})" if title else label
                gaps.append(Gap(f"attachment:{doc['filename']}:{label}", item, "referenced_schedule", "missing",
                                "Referenced in the agreement but not attached or provided.", doc["filename"], [label],
                                request=f"Please provide {item}, referenced in {doc['filename']}.", **common))
    return gaps


def detect_gaps(documents: Sequence[Mapping], today: date | None = None, *, jurisdiction: str | None = None,
                profile: Mapping | None = None) -> list[Gap]:
    """`documents`: the matter's documents as dicts with filename, doc_type, data_class, scope and text."""
    gaps = schedule_gaps(documents)
    disclosure_reported = any("Disclosure" in g.item for g in gaps)
    for st in coverage(documents, today, jurisdiction=jurisdiction, profile=profile):
        item = st.item
        common = dict(category=item["_category"], category_name=item["_category_name"], workstream=item["_workstream"],
                      item_id=item["id"])
        if st.status == "missing":
            if item["id"] == "disclosure_schedule" and disclosure_reported:
                continue  # already listed, with the sections, as a referenced schedule
            gaps.append(Gap(f"checklist:{item['id']}", item["name"], "checklist", "missing",
                            "No document of this class has been provided.", **common))
        elif st.status == "expired":
            gaps.append(Gap(f"expired:{item['id']}", item["name"], "expired", "expired",
                            f"Expired on {st.expired_on.isoformat()}; a current version is needed.",
                            ", ".join(st.documents), **common))
    return gaps
