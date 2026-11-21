import { casePassed, type Dashboard, type EvalCase, type EvalVersion, pct, rate, SIDE_LABELS } from "@/lib/evals";
import { DIMENSION_NAMES } from "@/lib/labels";

type Group = { key: string; label: string; cases: EvalCase[] };

function Cell({ data, group, strict }: { data: Dashboard; group: Group; strict: boolean }) {
  const passing = rate(group.cases, (c) => casePassed(data, c, strict));
  const legal = rate(group.cases, (c) => c.metrics["Legal Correctness"].passed);
  const rating = rate(group.cases, (c) => c.checks.rating_match);
  return (
    <div className="panel grid content-start gap-2 p-4" data-testid={`breakdown-${group.key}`}>
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold">{group.label}</h3>
        <span className="text-xs text-muted">{group.cases.length} cases</span>
      </div>
      <div className="flex items-baseline gap-2">
        <span className="font-serif text-2xl font-semibold tabular-nums">{pct(passing.value)}</span>
        <span className="text-xs text-muted">pass ({passing.hits}/{passing.n})</span>
      </div>
      <div aria-hidden className="h-1.5 overflow-hidden rounded-full bg-canvas">
        <div className="h-full rounded-full bg-accent" style={{ width: `${(passing.value ?? 0) * 100}%` }} />
      </div>
      <dl className="grid grid-cols-2 gap-x-3 text-xs">
        <dt className="text-muted">Legal Correctness</dt><dd className="text-right tabular-nums">{pct(legal.value)}</dd>
        <dt className="text-muted">Rating match</dt><dd className="text-right tabular-nums">{pct(rating.value)}</dd>
      </dl>
    </div>
  );
}

export function Breakdown({ data, version, strict }: { data: Dashboard; version: EvalVersion; strict: boolean }) {
  const dimensions: Group[] = Object.entries(DIMENSION_NAMES)
    .map(([key, label]) => ({ key, label, cases: version.cases.filter((c) => c.dimension === key) }))
    .filter((g) => g.cases.length);
  const sides: Group[] = (["buy", "vendor"] as const)
    .map((side) => ({ key: side, label: SIDE_LABELS[side], cases: version.cases.filter((c) => c.side === side) }));
  return (
    <div className="grid gap-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {dimensions.map((g) => <Cell key={g.key} data={data} group={g} strict={strict} />)}
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {sides.map((g) => <Cell key={g.key} data={data} group={g} strict={strict} />)}
      </div>
    </div>
  );
}
