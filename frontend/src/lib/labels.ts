import type { Protection, ReportFormat, RequisitionStatus } from "./api/client";

// Typed against the API enums: a new enum value fails the build until it has a label.
export const PROTECTIONS: Record<Protection, string> = {
  walk_away: "Walk-away (deal breaker)",
  cp: "Condition precedent",
  cs: "Condition subsequent",
  specific_warranty: "Specific representation and warranty",
  specific_indemnity: "Specific indemnity",
  price_adjustment: "Purchase price adjustment",
  escrow: "Escrow or holdback",
  disclosure: "Disclosure against the warranties",
  none: "No protection needed",
};

export const FORMATS: Record<ReportFormat, string> = {
  full: "Full report",
  red_flag: "Red-flag report",
  hybrid: "Hybrid report",
};

export const REQUISITION_STATUS: Record<RequisitionStatus, string> = {
  open: "Open",
  sent: "Sent",
  answered: "Answered",
  received: "Received",
  not_provided: "Not provided",
  closed: "Closed",
};

export const JURISDICTIONS = { IN: "India", US: "United States", UK: "United Kingdom", EEA: "EEA" } as const;

export const DEAL_TYPES = {
  share_purchase: "Share purchase",
  asset_transfer: "Asset or business transfer",
  merger_scheme: "Merger or scheme",
  public_tender: "Public tender offer",
} as const;

export const PROFILE_FLAGS = {
  listed_target: "Listed target",
  foreign_investment: "Foreign investment (FDI/FEMA)",
  regulated_sector: "Regulated sector",
  manufacturing: "Manufacturing sites",
  government_business: "Government contracts",
  export_unit: "SEZ / STPI export unit",
  wi_insurance: "W&I insurance",
} as const;

/** The six review dimensions, in the order the pipeline runs them (backend ingestion.tag.DIMENSIONS). */
export const DIMENSIONS = [
  "Material Adverse Change", "Indemnification & Baskets", "Representations & Warranties",
  "Conditions Precedent", "Interim Covenants", "Deal Protection",
] as const;

/** Dimension keys (backend ingestion.tag.DIMENSIONS) to their names, for filters. */
export const DIMENSION_NAMES = {
  material_adverse_change: "Material Adverse Change",
  indemnification_and_baskets: "Indemnification & Baskets",
  representations_and_warranties: "Representations & Warranties",
  conditions_precedent: "Conditions Precedent",
  interim_covenants: "Interim Covenants",
  deal_protection: "Deal Protection",
} as const;

export const STAGES: Record<string, string> = {
  queued: "Queued",
  extracting: "Extracting key terms",
  assessing: "Assessing risk",
  summarizing: "Writing the executive summary",
  done: "Done",
  failed: "Failed",
};

export function formatDate(seconds: number): string {
  return new Date(seconds * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}
