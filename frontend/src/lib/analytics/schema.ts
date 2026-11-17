// The analytics allowlist: the only events and properties that may leave the browser.
// Properties are IDs, counts, enums and durations; never names, filenames, quotes, rationale,
// summary text or reviewer reasons. Pure (no posthog import) so the e2e tests can load it.
import type { AnalysisStatus, DataClass, DocScope, DocType, Protection, Rating, ReportFormat } from "../api/client";
import { DEAL_TYPES, FORMATS, JURISDICTIONS, PROTECTIONS } from "../labels";

type Spec = { readonly kind: "id" | "count" | "duration" } | { readonly kind: "enum"; readonly values: readonly string[] };
type Prop = Spec & { readonly optional?: true };

const id = { kind: "id" } as const;
const count = { kind: "count" } as const;
const duration = { kind: "duration" } as const;
const oneOf = <const T extends readonly string[]>(values: T) => ({ kind: "enum", values }) as const;
const optional = <const P extends Spec>(p: P) => ({ ...p, optional: true }) as const;
/** Every key of an API-typed record: a new enum value fails the build until it is listed. */
const keysOf = <T extends string>(record: Record<T, unknown>) => Object.keys(record) as T[];

const DOC_TYPES: Record<DocType, true> = {
  merger_agreement: true, share_purchase_agreement: true, asset_purchase_agreement: true, disclosure_schedule: true,
  financial_statements: true, shareholders_agreement: true, investor_rights_agreement: true,
  transition_services_agreement: true, post_closing_document: true, unknown: true,
};
const DATA_CLASSES: Record<DataClass, true> = { public: true, private: true };
const SCOPES: Record<DocScope, true> = { in_scope: true, out_of_scope: true };
const RATINGS: Record<Rating, true> = { Red: true, Amber: true, Green: true };
const FINISHED: Record<Extract<AnalysisStatus, "done" | "failed">, true> = { done: true, failed: true };

const format = oneOf(keysOf<ReportFormat>(FORMATS));
const protection = oneOf(keysOf<Protection>(PROTECTIONS));

export const EVENTS = {
  matter_created: {
    matter_id: id, jurisdiction: oneOf(keysOf(JURISDICTIONS)),
    deal_type: optional(oneOf(keysOf(DEAL_TYPES))), report_format: format,
  },
  document_uploaded: {
    matter_id: id, document_id: id, data_class: oneOf(keysOf(DATA_CLASSES)), doc_type: oneOf(keysOf(DOC_TYPES)),
    scope: oneOf(keysOf(SCOPES)), duration_ms: duration,
  },
  analysis_started: { matter_id: id, analysis_id: id, documents: count },
  analysis_finished: {
    matter_id: id, analysis_id: id, status: oneOf(keysOf(FINISHED)), dimensions_done: count, dimensions_total: count,
    duration_ms: optional(duration),
  },
  report_viewed: {
    matter_id: id, report_id: id, format, findings: count, red: count, amber: count, green: count, missing_documents: count,
  },
  finding_reviewed: {
    matter_id: id, finding_id: id, action: oneOf(["verify", "flag", "overrule", "triage"] as const),
    rating: oneOf(keysOf(RATINGS)), protection: optional(protection),
  },
  report_printed: { report_id: id, format },
  requisitions_generated: { matter_id: id, created: count, received: count, unchanged: count, total: count, duration_ms: duration },
  requisitions_exported: { matter_id: id, export_format: oneOf(["csv", "html"] as const), total: count },
} as const satisfies Record<string, Record<string, Prop>>;

type Value<P> = P extends { kind: "enum"; values: readonly (infer V)[] } ? V : P extends { kind: "id" } ? string : number;
type Props<S> = { -readonly [K in keyof S as S[K] extends { optional: true } ? never : K]: Value<S[K]> }
  & { -readonly [K in keyof S as S[K] extends { optional: true } ? K : never]?: Value<S[K]> };

export type EventName = keyof typeof EVENTS;
export type EventProps = { [E in EventName]: Props<(typeof EVENTS)[E]> };

/** PostHog's own properties that carry no matter data. Everything else it adds is removed. */
export const SYSTEM_PROPS = new Set([
  "token", "distinct_id", "$device_id", "$session_id", "$window_id", "$pageview_id", "$insert_id", "$time",
  "$lib", "$lib_version", "$browser", "$browser_version", "$os", "$os_version", "$device_type",
  "$screen_height", "$screen_width", "$viewport_height", "$viewport_width", "$timezone", "$timezone_offset",
  "$browser_language", "$is_identified", "$process_person_profile", "$configured_session_timeout_ms",
  "$host", "$current_url", "$pathname", "$prev_pageview_pathname", "$prev_pageview_duration",
]);
const URL_PROPS = new Set(["$current_url"]);
const PATH_PROPS = new Set(["$pathname", "$prev_pageview_pathname"]);
export const SYSTEM_EVENTS = new Set(["$pageview"]);

const ID = /^[0-9a-f]{32}$/;
const MAX_DURATION_MS = 24 * 60 * 60 * 1000;
const MAX_SYSTEM_STRING = 256;
const ROUTES = [/^\/$/, /^\/(?:matters|reports)$/, /^\/matters\/[0-9a-f]{32}$/, /^\/reports\/[0-9a-f]{32}$/];
// Pages that take their ID as ?id= (the static export has one page per screen).
const ID_PAGES = new Set(["/matters", "/reports"]);

function valid(p: Prop, v: unknown): boolean {
  switch (p.kind) {
    case "id": return typeof v === "string" && ID.test(v);
    case "count": return Number.isSafeInteger(v) && (v as number) >= 0;
    case "duration": return Number.isSafeInteger(v) && (v as number) >= 0 && (v as number) <= MAX_DURATION_MS;
    case "enum": return typeof v === "string" && p.values.includes(v);
  }
}

/** The path when it is a known route (IDs only, never a name); otherwise "/other". */
export function sanitizePath(path: string): string {
  const trimmed = path.length > 1 ? path.replace(/\/+$/, "") : path;
  return ROUTES.some((r) => r.test(trimmed)) ? trimmed : "/other";
}

/** Origin plus a known route, with a page's ?id= folded into the path (/matters/<id>) when it is
 *  an ID. No query string or fragment ever leaves. */
export function sanitizeUrl(url: string): string | null {
  try {
    const u = new URL(url);
    const path = sanitizePath(u.pathname);
    const id = u.searchParams.get("id");
    return `${u.origin}${ID_PAGES.has(path) && id && ID.test(id) ? `${path}/${id}` : path}`;
  } catch {
    return null;
  }
}

/** The allowlisted, valid subset of an event's properties, with the rejected keys. */
export function allowedProps(event: string, props: Record<string, unknown>): { kept: Record<string, unknown>; rejected: string[] } {
  const spec = (EVENTS as Record<string, Record<string, Prop>>)[event] ?? {};
  const kept: Record<string, unknown> = {};
  const rejected: string[] = [];
  for (const [key, value] of Object.entries(props)) {
    if (spec[key] && valid(spec[key], value)) kept[key] = value;
    else rejected.push(key);
  }
  return { kept, rejected };
}

function systemValue(key: string, value: unknown): unknown {
  if (URL_PROPS.has(key)) return typeof value === "string" ? sanitizeUrl(value) : null;
  if (PATH_PROPS.has(key)) return typeof value === "string" ? sanitizePath(value) : null;
  if (typeof value === "number" || typeof value === "boolean") return value;
  if (typeof value === "string" && value.length <= MAX_SYSTEM_STRING) return value;
  return null;
}

type Captured = { event: string; properties: Record<string, unknown>; $set?: unknown; $set_once?: unknown; $unset?: unknown };

/** PostHog `before_send`: the last gate. Unknown events are dropped; properties are rebuilt from
 *  the allowlist alone; URLs are reduced to ID routes; person properties ($set, $set_once, which
 *  carry the initial URL and referrer) are removed. */
export function beforeSend<T extends Captured>(captured: T | null): T | null {
  if (!captured) return null;
  const custom = captured.event in EVENTS;
  if (!custom && !SYSTEM_EVENTS.has(captured.event)) return null;
  const properties: Record<string, unknown> = custom ? allowedProps(captured.event, captured.properties ?? {}).kept : {};
  for (const [key, value] of Object.entries(captured.properties ?? {})) {
    if (!SYSTEM_PROPS.has(key)) continue;
    const clean = systemValue(key, value);
    if (clean !== null && clean !== undefined) properties[key] = clean;
  }
  const out = { ...captured, properties };
  delete out.$set;
  delete out.$set_once;
  delete out.$unset;
  return out;
}
