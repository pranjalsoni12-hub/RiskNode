"""Public API DTOs. They never carry trace IDs, provider names or observability links
(system.md: the UI never exposes Langfuse or MLflow); provenance is reduced to `certified`."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DataClassIn = Literal["public", "private"]
ReportFormat = Literal["full", "red_flag", "hybrid"]
Protection = Literal["cp", "cs", "specific_warranty", "specific_indemnity", "price_adjustment", "escrow",
                     "disclosure", "walk_away", "none"]
# The keys of ingestion.classify.DOC_TYPES (a test keeps them equal); typed so the frontend's
# analytics allowlist can enumerate them.
DocType = Literal["merger_agreement", "share_purchase_agreement", "asset_purchase_agreement", "disclosure_schedule",
                  "financial_statements", "shareholders_agreement", "investor_rights_agreement",
                  "transition_services_agreement", "post_closing_document", "unknown"]


class MatterProfile(BaseModel):
    """The deal profile the associate sets at intake (scoping, stage 1). Flags switch on the
    conditional checklist items; materiality and look-back frame the requisitions."""

    deal_type: Literal["share_purchase", "asset_transfer", "merger_scheme", "public_tender"] | None = None
    side: Literal["buy", "vendor"] = "buy"
    stake: Literal["minority", "majority"] | None = None
    process: Literal["bid", "exclusive"] | None = None
    report_format: ReportFormat = "full"
    materiality_amount: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    lookback_years: int = Field(default=3, ge=1, le=30)
    listed_target: bool = False
    foreign_investment: bool = False
    regulated_sector: bool = False
    manufacturing: bool = False
    government_business: bool = False
    export_unit: bool = False
    wi_insurance: bool = False


class MatterIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    jurisdiction: str = Field(default="US", pattern=r"^[A-Za-z]{2,10}$")
    org_region: str | None = Field(default=None, pattern=r"^[A-Za-z]{2,10}$", description="e.g. US, IN, EEA, UK, CH")
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    profile: MatterProfile = MatterProfile()


class MatterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    profile: MatterProfile | None = None


class DocumentOut(BaseModel):
    id: str
    filename: str
    data_class: DataClassIn
    doc_type: DocType
    doc_type_label: str
    scope: Literal["in_scope", "out_of_scope"]
    scope_reason: str | None
    analysed: bool = Field(description="Part of the transaction-agreement analysis; false for diligence-only documents")
    chunks: int


class MatterOut(BaseModel):
    id: str
    name: str
    jurisdiction: str
    org_region: str | None
    status: Literal["open", "closed"]
    created_at: float
    profile: MatterProfile
    documents: list[DocumentOut] = []


class LatestAnalysisOut(BaseModel):
    id: str
    status: Literal["queued", "running", "done", "failed"]
    report_id: str | None = None


class MatterListItemOut(BaseModel):
    id: str
    name: str
    jurisdiction: str
    status: Literal["open", "closed"]
    created_at: float
    documents: int
    in_scope_documents: int
    latest_analysis: LatestAnalysisOut | None = None


class AnalysisProgress(BaseModel):
    stage: Literal["queued", "extracting", "assessing", "summarizing", "done", "failed"]
    dimensions_done: int
    dimensions_total: int
    dimension: str | None = Field(default=None, description="Display name of the dimension in progress")


class AnalysisOut(BaseModel):
    id: str
    matter_id: str
    status: Literal["queued", "running", "done", "failed"]
    error: str | None = None
    executive_summary: str | None = None
    finding_ids: list[str] = []
    report_id: str | None = None
    progress: AnalysisProgress


class DocumentContextOut(BaseModel):
    document_id: str
    filename: str
    start: int
    end: int
    before: str
    quote: str
    after: str


class FactOut(BaseModel):
    id: str
    statement: str
    quote: str
    document_id: str
    start: int
    end: int
    section_ref: str


class AnswerOut(BaseModel):
    question_id: str
    question: str
    options: list[str]


class FindingOut(BaseModel):
    id: str
    dimension: str
    dimension_name: str
    rating: Literal["Red", "Amber", "Green"]
    rationale: str
    recommended_action: str
    clause_found: bool
    facts: list[FactOut]
    fact_ids: list[str]
    answers: list[AnswerOut]
    certified: bool


class FeedbackIn(BaseModel):
    action: Literal["verify", "overrule", "flag"]
    corrected_value: str | None = Field(default=None, max_length=5000)
    reason: str | None = Field(default=None, max_length=5000)
    reviewer: str | None = Field(default=None, max_length=200)
    training_eligible: bool = False


class FeedbackOut(BaseModel):
    id: str
    finding_id: str
    action: Literal["verify", "overrule", "flag"]
    training_eligible: bool


# --- Tier 1 report (architecture.md section 6) ---------------------------------------------

class SummarySentenceOut(BaseModel):
    text: str
    finding_ids: list[str]
    finding_numbers: list[int]
    generated: bool = Field(description="Written from the findings by code, to cover a Red finding")


class MatrixRowOut(BaseModel):
    finding_id: str
    number: int
    dimension_name: str
    rating: Literal["Red", "Amber", "Green"]
    issue: str
    action: str
    protection: Protection | None = None


class ReviewOut(BaseModel):
    status: Literal["verified", "overruled", "flagged"]
    corrected_value: str | None = None
    reason: str | None = None


class TriageIn(BaseModel):
    protection: Protection
    include_in_disclosure: bool = False
    note: str | None = Field(default=None, max_length=2000)


class TriageOut(TriageIn):
    finding_id: str


class ModuleOut(FindingOut):
    number: int
    review: ReviewOut | None = None
    triage: TriageOut | None = None


class GapOut(BaseModel):
    item: str
    kind: Literal["referenced_schedule", "checklist", "expired"]
    status: Literal["missing", "expired", "omitted_from_public_filing"]
    detail: str
    document: str | None = None
    references: list[str] = []
    outreach_eligible: bool
    category: str
    category_name: str
    workstream: str


class ProtectionGroupOut(BaseModel):
    protection: Protection
    label: str
    finding_ids: list[str]


class ReportOut(BaseModel):
    id: str
    matter_id: str
    analysis_id: str
    created_at: float
    matter_name: str
    jurisdiction: str
    format: ReportFormat
    documents_reviewed: list[DocumentOut]
    documents_excluded: list[DocumentOut]
    executive_summary: list[SummarySentenceOut]
    summary_sentences_removed: int
    matrix: list[MatrixRowOut]
    recommendations: list[ProtectionGroupOut]
    modules: list[ModuleOut]
    missing_documents: list[GapOut]
    assumptions: list[str]


# --- Data-room coverage and requisitions (journey steps 3 and 9) -------------------------------

class ChecklistItemOut(BaseModel):
    id: str
    name: str
    status: Literal["received", "missing", "expired", "manual", "not_applicable"]
    documents: list[str] = Field(default=[], description="Filenames that satisfy the item")
    detail: str | None = None
    lookback: str | None = None
    stage: Literal["diligence", "pre_signing", "pre_closing"] = "diligence"


class ChecklistCategoryOut(BaseModel):
    id: str
    name: str
    workstream: str
    items: list[ChecklistItemOut]


RequisitionStatus = Literal["open", "sent", "answered", "received", "not_provided", "closed"]


class RequisitionOut(BaseModel):
    id: str
    number: int
    category: str
    category_name: str
    workstream: str
    priority: Literal["high", "normal", "low"]
    text: str
    reference: str | None
    source: Literal["checklist", "schedule", "expired", "finding", "manual"]
    finding_id: str | None
    status: RequisitionStatus
    note: str | None
    updated_at: float


class RequisitionIn(BaseModel):
    text: str = Field(min_length=3, max_length=2000)
    category: str | None = Field(default=None, description="Checklist domain id; defaults to the finding's domain or 'other'")
    priority: Literal["high", "normal", "low"] | None = None
    finding_id: str | None = None


class RequisitionPatch(BaseModel):
    status: RequisitionStatus | None = None
    note: str | None = Field(default=None, max_length=2000)
    text: str | None = Field(default=None, min_length=3, max_length=2000)


class GenerateOut(BaseModel):
    created: int
    received: int
    unchanged: int
    requisitions: list[RequisitionOut]


# --- deal memory ---------------------------------------------------------------------------

PrecedentKind = Literal["verified", "overruled", "triaged"]


class PrecedentOut(BaseModel):
    id: str
    matter_id: str
    deal_name: str
    jurisdiction: str
    deal_type: str | None
    side: Literal["buy", "vendor"]
    dimension: str
    dimension_name: str
    kind: PrecedentKind
    rating: Literal["Red", "Amber", "Green"]
    reviewer_rating: Literal["Red", "Amber", "Green"] | None
    protection: Protection | None
    position: str = Field(description="The recommended action the reviewer acted on")
    counsel_note: str | None
    updated_at: float


# --- outreach (requests to the target) -----------------------------------------------------

OutreachChannel = Literal["email", "message", "call"]


class OutreachIn(BaseModel):
    requisition_ids: list[str] = Field(min_length=1, max_length=300)
    channel: OutreachChannel


class OutreachItemOut(BaseModel):
    requisition_id: str
    number: int
    category_name: str
    priority: Literal["high", "normal", "low"]
    text: str
    reference: str | None


class OutreachDraftOut(BaseModel):
    channel: OutreachChannel
    subject: str | None
    body: str
    items: list[OutreachItemOut]


class OutreachSendIn(BaseModel):
    requisition_ids: list[str] = Field(min_length=1, max_length=300)
    recipient: str = Field(min_length=3, max_length=254)
    subject: str = Field(min_length=3, max_length=200)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")


class OutreachSendOut(BaseModel):
    status: Literal["sent"]
    sent: int = Field(description="Requests marked sent")


class OutreachConfigOut(BaseModel):
    mode: Literal["sandbox", "live"]
