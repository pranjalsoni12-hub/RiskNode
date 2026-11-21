import { Badge } from "@/components/ui";
import { CHECK_LABELS, CHECKS, type Dashboard, delta, type EvalVersion, isAdvisory, METRICS, pct, score } from "@/lib/evals";

// Versions keep their colour in every chart: identity follows the run, never its rank.
const SERIES = ["bg-series-1", "bg-series-2", "bg-series-3"];
const series = (i: number) => SERIES[i % SERIES.length];

type Row = { label: string; values: (number | null)[]; asPct: boolean; advisory?: boolean };

function rows(data: Dashboard, strict: boolean): { metrics: Row[]; checks: Row[] } {
  return {
    metrics: METRICS.map((m) => ({
      label: m, values: data.versions.map((v) => v.metrics[m].mean), asPct: false, advisory: isAdvisory(data, m) && !strict,
    })),
    checks: CHECKS.map((c) => ({ label: CHECK_LABELS[c], values: data.versions.map((v) => v.checks[c].mean), asPct: true })),
  };
}

function Legend({ versions }: { versions: EvalVersion[] }) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted" aria-label="Runs">
      {versions.map((v, i) => (
        <li key={v.id} className="inline-flex items-center gap-1.5">
          <span aria-hidden className={`size-2.5 rounded-sm ${series(i)}`} />
          <span className="font-semibold text-ink">{v.id}</span> {v.label}
        </li>
      ))}
    </ul>
  );
}

function Bars({ title, items, versions, threshold }: { title: string; items: Row[]; versions: EvalVersion[]; threshold?: number }) {
  return (
    <figure className="grid gap-4">
      <figcaption className="text-[0.7rem] font-semibold tracking-[0.08em] text-muted uppercase">{title}</figcaption>
      {items.map((row) => (
        <div key={row.label} className="grid gap-1.5">
          <span className="text-sm font-medium">
            {row.label}{row.advisory && <span className="ml-2 text-xs font-normal text-amber">advisory</span>}
          </span>
          <div className="relative grid gap-0.5">
            {row.values.map((value, i) => (
              <div key={versions[i].id} className="grid grid-cols-[2rem_1fr_3.25rem] items-center gap-2"
                   title={`${versions[i].id} (${versions[i].label}) · ${row.label}: ${row.asPct ? pct(value) : score(value)}`}>
                <span className="text-xs font-semibold text-muted">{versions[i].id}</span>
                <span className="relative h-3 rounded-r-[4px] bg-raised">
                  <span className={`absolute inset-y-0 left-0 rounded-r-[4px] ${series(i)}`} style={{ width: `${(value ?? 0) * 100}%` }} />
                </span>
                <span className="text-right text-xs tabular-nums">{row.asPct ? pct(value) : score(value)}</span>
              </div>
            ))}
            {threshold !== undefined && (
              // The track starts after the 2rem label and a 0.5rem gap, and is 6.25rem narrower than the row.
              <span aria-hidden className="pointer-events-none absolute inset-y-[-3px] border-l border-dashed border-line-hover"
                    style={{ left: `calc(2.5rem + (100% - 6.25rem) * ${threshold})` }} />
            )}
          </div>
        </div>
      ))}
      {threshold !== undefined && <p className="text-xs text-muted">Dashed line: pass threshold {threshold}.</p>}
    </figure>
  );
}

function DeltaCell({ value }: { value: { text: string; sign: number } }) {
  const tone = value.sign > 0 ? "text-green" : value.sign < 0 ? "text-red" : "text-muted";
  return <td className={`px-4 py-2.5 text-right tabular-nums ${tone}`}>{value.text}</td>;
}

export function VersionComparison({ data, strict }: { data: Dashboard; strict: boolean }) {
  const { metrics, checks } = rows(data, strict);
  const vs = data.versions;
  const pairs = vs.slice(1).map((v, i) => [i, i + 1] as const);
  return (
    <div className="grid gap-6">
      <div className="card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[40rem] text-sm">
            <caption className="sr-only">Mean score per metric and share of cases per check, for each run, with the change between runs</caption>
            <thead>
              <tr className="border-b border-line">
                <th scope="col" className="th">Measure</th>
                {vs.map((v) => <th key={v.id} scope="col" className="th text-right">{v.id} · {v.label}</th>)}
                {pairs.map(([a, b]) => <th key={b} scope="col" className="th text-right">Δ {vs[b].id}−{vs[a].id}</th>)}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {[...metrics, ...checks].map((row) => (
                <tr key={row.label}>
                  <th scope="row" className="px-4 py-2.5 text-left font-medium">
                    {row.label}{row.advisory && <span className="ml-2"><Badge tone="warn">Advisory</Badge></span>}
                  </th>
                  {row.values.map((v, i) => (
                    <td key={vs[i].id} className="px-4 py-2.5 text-right tabular-nums">{row.asPct ? pct(v) : score(v)}</td>
                  ))}
                  {pairs.map(([a, b]) => <DeltaCell key={b} value={delta(row.values[b], row.values[a], row.asPct)} />)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="card grid gap-6 p-5">
        <Legend versions={vs} />
        <div className="grid gap-8 lg:grid-cols-2">
          <Bars title="Mean metric score" items={metrics} versions={vs} threshold={data.threshold} />
          <Bars title="Deterministic checks (share of cases)" items={checks} versions={vs} />
        </div>
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        {data.findings.map((f) => (
          <article key={f.title} className="panel grid gap-1.5 p-4">
            <h3 className="font-serif text-lg font-semibold tracking-tight">{f.title}</h3>
            <p className="text-sm text-muted">{f.detail}</p>
          </article>
        ))}
      </div>
    </div>
  );
}
