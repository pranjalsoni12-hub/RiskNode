// The evaluation snapshot (public/evals-data/dashboard.json), written by
// backend/evals/deepeval_rag/export_dashboard_data.py from the scored runs. Static data: no API call.
import type { Rating } from "@/lib/api/client";

export const DASHBOARD_URL = "/evals-data/dashboard.json";

export const METRICS = ["Answer Relevancy", "Faithfulness", "Contextual Relevancy", "Legal Correctness"] as const;
export type MetricName = (typeof METRICS)[number];

export const CHECKS = ["rating_match", "agreement_scope", "trap_clean", "figures_present"] as const;
export type CheckName = (typeof CHECKS)[number];

export const CHECK_LABELS: Record<CheckName, string> = {
  rating_match: "Rating matches expected",
  agreement_scope: "Passages from the SPA",
  trap_clean: "No ancillary-contract bleed",
  figures_present: "Key figures present",
};

export type CaseMetric = { score: number | null; passed: boolean | null; reason: string | null; error: string | null };

export type EvalCase = {
  id: string;
  case_type: string;
  dimension: string;
  side: "buy" | "vendor";
  question: string;
  input: string;
  actual_output: string;
  expected_output: string;
  expected_rating: Rating;
  actual_rating: Rating | null;
  clause_found: boolean | null;
  sources: { document: string; passages: number }[];
  metrics: Record<MetricName, CaseMetric>;
  checks: { rating_match: boolean; agreement_scope: number | null; trap_clean: boolean | null; figures_present: number | null };
};

export type MetricStats = { mean: number | null; passed: number; failed: number; errors: number; pass_rate: number | null };

export type EvalVersion = {
  id: string;
  label: string;
  scope: string;
  top_k: number;
  timestamp: string;
  cases: EvalCase[];
  metrics: Record<MetricName, MetricStats>;
  checks: Record<CheckName, { mean: number | null; cases: number }>;
};

export type Dashboard = {
  schema: number;
  snapshot: string;
  threshold: number;
  rule: { gated: MetricName[]; advisory: MetricName[] };
  dataset: { name: string; cases: number };
  versions: EvalVersion[];
  findings: { title: string; detail: string }[];
};

export const SIDE_LABELS = { buy: "Buy-side", vendor: "Vendor-side" } as const;

export function isAdvisory(data: Dashboard, metric: MetricName): boolean {
  return data.rule.advisory.includes(metric);
}

/** The metrics that decide a case: the gated ones, or all four in strict mode. */
export function gatedMetrics(data: Dashboard, strict: boolean): readonly MetricName[] {
  return strict ? METRICS : data.rule.gated;
}

/** What fails a case: gated metrics below threshold and a rating mismatch. Errored metrics never count. */
export function failures(data: Dashboard, c: EvalCase, strict: boolean): string[] {
  const out = gatedMetrics(data, strict)
    .filter((m) => c.metrics[m].passed === false)
    .map((m) => `${m} ${score(c.metrics[m].score)}`);
  if (!c.checks.rating_match) out.push(`rating ${c.actual_rating ?? "none"}, expected ${c.expected_rating}`);
  return out;
}

export function casePassed(data: Dashboard, c: EvalCase, strict: boolean): boolean {
  return failures(data, c, strict).length === 0;
}

export type Status = "pass" | "fail" | "advisory" | "error" | "partial" | "n/a";

export function metricStatus(data: Dashboard, name: MetricName, m: CaseMetric, strict: boolean): Status {
  if (m.error !== null || m.passed === null) return "error";
  if (m.passed) return "pass";
  return strict || !isAdvisory(data, name) ? "fail" : "advisory";
}

export function checkRow(c: EvalCase, name: CheckName): { status: Status; text: string } {
  const value = c.checks[name];
  if (value === null) return { status: "n/a", text: "not applicable" };
  if (name === "rating_match") {
    return value ? { status: "pass", text: c.actual_rating ?? "none" }
      : { status: "fail", text: `${c.actual_rating ?? "none"}, expected ${c.expected_rating}` };
  }
  if (typeof value === "boolean") return value ? { status: "pass", text: "no ancillary terms" } : { status: "fail", text: "ancillary term cited" };
  return { status: value >= 1 ? "pass" : value > 0 ? "partial" : "fail", text: pct(value) };
}

export function score(x: number | null | undefined): string {
  return x === null || x === undefined ? "n/a" : x.toFixed(2);
}

/** Round half to even, as Python formats numbers, so the page agrees with the CLI and RESULTS.md (62.5% -> 62%). */
function roundEven(x: number): number {
  const r = Math.round(x);
  return Math.abs(x % 1) === 0.5 && r % 2 !== 0 ? r - 1 : r;
}

export function pct(x: number | null | undefined): string {
  return x === null || x === undefined ? "n/a" : `${roundEven(x * 100)}%`;
}

/** A signed difference: scores to three places, shares in percentage points. */
export function delta(next: number | null, prev: number | null, asPct: boolean): { text: string; sign: number } {
  if (next === null || prev === null) return { text: "n/a", sign: 0 };
  const d = next - prev;
  if (Math.abs(d) < 0.0005) return { text: "±0", sign: 0 };
  const text = asPct ? `${d > 0 ? "+" : "−"}${roundEven(Math.abs(d * 100))}pp` : `${d > 0 ? "+" : "−"}${Math.abs(d).toFixed(3)}`;
  return { text, sign: Math.sign(d) };
}

/** Share of the cases that satisfy `pred`, with the counts. */
export function rate(cases: EvalCase[], pred: (c: EvalCase) => boolean | null): { value: number | null; n: number; hits: number } {
  const known = cases.map(pred).filter((v): v is boolean => v !== null);
  const hits = known.filter(Boolean).length;
  return { value: known.length ? hits / known.length : null, n: known.length, hits };
}
