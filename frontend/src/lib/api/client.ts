import createClient from "openapi-fetch";
import type { components, paths } from "./schema";

/** The API origin, fixed at build time. The static site calls it cross-origin (CORS: FRONTEND_URL). */
export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/+$/, "");

/** An absolute API URL, for links the browser opens itself (printable pages, CSV). */
export function apiUrl(path: string): string {
  return `${API_URL}${path}`;
}

/** Typed client for the RiskNode API. */
export const api = createClient<paths>({ baseUrl: API_URL });

const UNREACHABLE = "Can't reach the RiskNode API. Check that it is running and try again.";

export type Schemas = components["schemas"];
export type Matter = Schemas["MatterOut"];
export type MatterListItem = Schemas["MatterListItemOut"];
export type MatterProfile = Schemas["MatterProfile"];
export type Document = Schemas["DocumentOut"];
export type Analysis = Schemas["AnalysisOut"];
export type Report = Schemas["ReportOut"];
export type Module = Schemas["ModuleOut"];
export type Fact = Schemas["FactOut"];
export type Requisition = Schemas["RequisitionOut"];
export type ChecklistCategory = Schemas["ChecklistCategoryOut"];
export type DocumentContext = Schemas["DocumentContextOut"];
export type Protection = Schemas["TriageIn"]["protection"];
export type ReportFormat = Schemas["MatterProfile"]["report_format"];
export type RequisitionStatus = Schemas["RequisitionOut"]["status"];
export type DocType = Schemas["DocumentOut"]["doc_type"];
export type DataClass = Schemas["DocumentOut"]["data_class"];
export type DocScope = Schemas["DocumentOut"]["scope"];
export type Rating = Schemas["ModuleOut"]["rating"];
export type AnalysisStatus = Schemas["AnalysisOut"]["status"];
export type Precedent = Schemas["PrecedentOut"];
export type OutreachDraft = Schemas["OutreachDraftOut"];
export type OutreachChannel = Schemas["OutreachIn"]["channel"];

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

/** A readable message from a FastAPI error body ({detail: string} or {detail: [{msg}]}). */
export function detailMessage(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown } | undefined)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d: { msg?: string; loc?: unknown[] }) => {
      const field = Array.isArray(d.loc) ? d.loc.filter((p) => p !== "body").join(".") : "";
      return field ? `${field}: ${d.msg}` : (d.msg ?? "Invalid input");
    }).join("; ");
  }
  if (status === 502 || status === 503 || status === 504 || status === 500) {
    return UNREACHABLE;
  }
  return `Request failed (${status})`;
}

/** Throws ApiError unless the call succeeded. */
export async function unwrap<T>(call: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  let result: { data?: T; error?: unknown; response: Response };
  try {
    result = await call;
  } catch {
    throw new ApiError(UNREACHABLE, 0);
  }
  if (!result.response.ok || result.data === undefined) {
    throw new ApiError(detailMessage(result.error, result.response.status), result.response.status);
  }
  return result.data;
}

/** Multipart upload; openapi-fetch's JSON body serializer doesn't fit form data. */
export async function uploadDocument(matterId: string, file: File, dataClass: "public" | "private"): Promise<Document> {
  const form = new FormData();
  form.append("file", file);
  form.append("data_class", dataClass);
  let response: Response;
  try {
    response = await fetch(apiUrl(`/matters/${encodeURIComponent(matterId)}/documents`), { method: "POST", body: form });
  } catch {
    throw new ApiError(UNREACHABLE, 0);
  }
  const body = await response.json().catch(() => undefined);
  if (!response.ok) throw new ApiError(detailMessage(body, response.status), response.status);
  return body as Document;
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}
