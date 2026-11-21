import { useState } from "react";
import { Chevron, Empty, RatingChip } from "@/components/ui";
import {
  casePassed, CHECK_LABELS, CHECKS, checkRow, type Dashboard, type EvalCase, type EvalVersion, failures, gatedMetrics,
  METRICS, metricStatus, score, SIDE_LABELS, type Status,
} from "@/lib/evals";
import { DIMENSION_NAMES } from "@/lib/labels";

const STATUS: Record<Status, { icon: string; word: string; tone: string }> = {
  pass: { icon: "✓", word: "Pass", tone: "text-green" },
  fail: { icon: "✗", word: "Fail", tone: "text-red" },
  advisory: { icon: "⚠", word: "Advisory", tone: "text-amber" },
  error: { icon: "!", word: "Error", tone: "text-amber" },
  partial: { icon: "~", word: "Partial", tone: "text-amber" },
  "n/a": { icon: "–", word: "n/a", tone: "text-muted" },
};

function StatusLabel({ status }: { status: Status }) {
  const s = STATUS[status];
  return (
    <span className={`inline-flex items-center gap-1.5 font-semibold whitespace-nowrap ${s.tone}`}>
      <span aria-hidden>{s.icon}</span>{s.word}
    </span>
  );
}

type Filter = "all" | "failed" | "passed";
const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" }, { id: "failed", label: "Failed only" }, { id: "passed", label: "Passed only" },
];

const dimensionName = (key: string) => DIMENSION_NAMES[key as keyof typeof DIMENSION_NAMES] ?? key;

function TextBlock({ label, text }: { label: string; text: string }) {
  return (
    <div className="grid gap-1">
      <h4 className="label mb-0">{label}</h4>
      <p className="rounded-md border border-line bg-canvas/60 px-3 py-2 text-sm whitespace-pre-wrap">{text}</p>
    </div>
  );
}

/** Phones: one block per metric and check, with the reason under its score instead of a wide table. */
function MetricList({ data, c, strict }: { data: Dashboard; c: EvalCase; strict: boolean }) {
  const items = [
    ...METRICS.map((m) => ({
      key: m, name: m, status: metricStatus(data, m, c.metrics[m], strict),
      value: `${score(c.metrics[m].score)} / ${data.threshold}`, reason: c.metrics[m].error ?? c.metrics[m].reason ?? "",
    })),
    ...CHECKS.map((name) => {
      const row = checkRow(c, name);
      return { key: name, name, status: row.status, value: "", reason: `${CHECK_LABELS[name]}: ${row.text}` };
    }),
  ];
  return (
    <ul className="divide-y divide-line rounded-lg border border-line sm:hidden">
      {items.map((it) => (
        <li key={it.key} className="grid gap-1 px-3 py-2.5 text-sm">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <StatusLabel status={it.status} />
            <span className="font-medium">{it.name}</span>
            {it.value && <span className="ml-auto text-xs text-muted tabular-nums">{it.value}</span>}
          </div>
          {it.reason && <p className="text-muted">{it.reason}</p>}
        </li>
      ))}
    </ul>
  );
}

function MetricTable({ data, c, strict }: { data: Dashboard; c: EvalCase; strict: boolean }) {
  return (
    <div className="hidden overflow-x-auto rounded-lg border border-line sm:block">
      <table className="w-full min-w-[36rem] text-sm">
        <caption className="sr-only">Metric scores and deterministic checks for {c.id}</caption>
        <thead>
          <tr className="border-b border-line">
            <th scope="col" className="th">Status</th>
            <th scope="col" className="th">Metric</th>
            <th scope="col" className="th text-right">Score</th>
            <th scope="col" className="th text-right">Threshold</th>
            <th scope="col" className="th">Reason</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line align-top">
          {METRICS.map((m) => {
            const metric = c.metrics[m];
            return (
              <tr key={m}>
                <td className="px-4 py-2.5"><StatusLabel status={metricStatus(data, m, metric, strict)} /></td>
                <th scope="row" className="px-4 py-2.5 text-left font-medium whitespace-nowrap">{m}</th>
                <td className="px-4 py-2.5 text-right tabular-nums">{score(metric.score)}</td>
                <td className="px-4 py-2.5 text-right tabular-nums">{data.threshold}</td>
                <td className="px-4 py-2.5 text-muted">{metric.error ?? metric.reason ?? ""}</td>
              </tr>
            );
          })}
          {CHECKS.map((name) => {
            const row = checkRow(c, name);
            return (
              <tr key={name}>
                <td className="px-4 py-2.5"><StatusLabel status={row.status} /></td>
                <th scope="row" className="px-4 py-2.5 text-left font-medium whitespace-nowrap"><code className="text-xs">{name}</code></th>
                <td className="px-4 py-2.5 text-right text-muted">—</td>
                <td className="px-4 py-2.5 text-right text-muted">—</td>
                <td className="px-4 py-2.5 text-muted">{CHECK_LABELS[name]}: {row.text}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function CaseCard({ data, c, strict }: { data: Dashboard; c: EvalCase; strict: boolean }) {
  const passed = casePassed(data, c, strict);
  const gated = gatedMetrics(data, strict);
  const scored = gated.filter((m) => c.metrics[m].passed !== null).length;
  const failed = failures(data, c, strict);
  return (
    <details data-testid={`case-${c.id}`} data-passed={passed}
             className={`group relative overflow-hidden rounded-xl border bg-surface shadow-card before:absolute before:inset-y-0 before:left-0 before:w-1 ${
               passed ? "border-green/40 before:bg-green" : "border-red/50 before:bg-red"}`}>
      <summary className="flex cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 py-3 pr-4 pl-5 hover:bg-raised-hover/50">
        <Chevron className="text-muted transition-transform duration-150 group-open:rotate-90" />
        <span className={`font-semibold ${passed ? "text-green" : "text-red"}`}>
          <span aria-hidden>{passed ? "✓" : "✗"}</span> {passed ? "Passed" : "Failed"}
        </span>
        <span className="font-mono text-sm">{c.id}</span>
        <span className="text-xs text-muted">{dimensionName(c.dimension)} · {SIDE_LABELS[c.side]} · {c.case_type.replaceAll("_", " ")}</span>
        <span className="ml-auto text-xs text-muted">
          {passed ? `Passed ${scored}/${gated.length} ${strict ? "metrics" : "gated metrics"}` : failed.join(" · ")}
        </span>
      </summary>
      <div className="grid gap-4 border-t border-line px-5 py-4">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
          Rating {c.actual_rating ? <RatingChip rating={c.actual_rating} /> : "none"}
          expected <RatingChip rating={c.expected_rating} />
          {c.sources.length > 0 && <span className="ml-2">Passages: {c.sources.map((s) => `${s.document} ×${s.passages}`).join(", ")}</span>}
        </div>
        <TextBlock label="Input" text={c.input} />
        <div className="grid gap-4 lg:grid-cols-2">
          <TextBlock label="Actual output" text={c.actual_output} />
          <TextBlock label="Expected output" text={c.expected_output} />
        </div>
        <MetricTable data={data} c={c} strict={strict} />
        <MetricList data={data} c={c} strict={strict} />
      </div>
    </details>
  );
}

export function CaseExplorer({ data, version, strict, onStrict }: {
  data: Dashboard; version: EvalVersion; strict: boolean; onStrict: (strict: boolean) => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const [dimension, setDimension] = useState("all");
  const cases = version.cases.filter((c) => (dimension === "all" || c.dimension === dimension)
    && (filter === "all" || (filter === "passed") === casePassed(data, c, strict)));
  const dimensions = [...new Set(version.cases.map((c) => c.dimension))];
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-end gap-4">
        <div role="group" aria-label="Show cases" className="inline-flex gap-1 rounded-lg border border-line bg-surface p-1">
          {FILTERS.map((f) => (
            <button key={f.id} type="button" aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}
                    className={`rounded-md px-3 py-1.5 text-sm font-medium transition-colors duration-150 ${filter === f.id
                      ? "bg-accent text-on-accent" : "text-muted hover:bg-raised-hover hover:text-ink"}`}>
              {f.label}
            </button>
          ))}
        </div>
        <div className="min-w-56">
          <label htmlFor="case-dimension" className="label">Dimension</label>
          <select id="case-dimension" className="field" value={dimension} onChange={(e) => setDimension(e.target.value)}>
            <option value="all">All dimensions</option>
            {dimensions.map((d) => <option key={d} value={d}>{dimensionName(d)}</option>)}
          </select>
        </div>
        <label className="inline-flex h-9 cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" className="size-4 accent-accent" checked={strict} onChange={(e) => onStrict(e.target.checked)} />
          Strict (4/4): count Contextual Relevancy
        </label>
        <span className="ml-auto text-sm text-muted" aria-live="polite">{cases.length} of {version.cases.length} cases</span>
      </div>
      {cases.length ? (
        <div className="grid gap-2">{cases.map((c) => <CaseCard key={c.id} data={data} c={c} strict={strict} />)}</div>
      ) : <Empty>No cases match these filters.</Empty>}
    </div>
  );
}
