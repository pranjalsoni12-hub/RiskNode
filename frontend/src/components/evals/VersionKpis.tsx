import { Badge } from "@/components/ui";
import { casePassed, type Dashboard, type EvalVersion, isAdvisory, METRICS, pct, score } from "@/lib/evals";

export function VersionSwitcher({ data, current, onChange }: { data: Dashboard; current: string; onChange: (id: string) => void }) {
  return (
    <div role="group" aria-label="Evaluation run" className="inline-flex flex-wrap gap-1 rounded-lg border border-line bg-surface p-1">
      {data.versions.map((v) => {
        const active = v.id === current;
        return (
          <button key={v.id} type="button" aria-pressed={active} onClick={() => onChange(v.id)}
                  className={`rounded-md px-3 py-1.5 text-sm font-medium transition-colors duration-150 ${active
                    ? "bg-accent text-on-accent" : "text-muted hover:bg-raised-hover hover:text-ink"}`}>
            <span className="font-semibold">{v.id}</span> · {v.label}
          </button>
        );
      })}
    </div>
  );
}

function Tile({ label, value, detail, tag }: { label: string; value: string; detail: string; tag?: string }) {
  return (
    <div className="panel grid content-start gap-1 p-4">
      <div className="flex items-start justify-between gap-2">
        <span className="text-[0.7rem] font-semibold tracking-[0.08em] text-muted uppercase">{label}</span>
        {tag && <Badge tone="warn" title="Scored and shown, but it does not decide whether a case passes">{tag}</Badge>}
      </div>
      <span className="font-serif text-3xl font-semibold tracking-tight tabular-nums">{value}</span>
      <span className="text-xs text-muted">{detail}</span>
    </div>
  );
}

export function VersionKpis({ data, version, strict }: { data: Dashboard; version: EvalVersion; strict: boolean }) {
  const passing = version.cases.filter((c) => casePassed(data, c, strict)).length;
  const checks = version.checks;
  return (
    <div className="grid gap-4">
      <p className="text-sm text-muted" data-testid="cases-passing">
        <span className="font-semibold text-ink tabular-nums">{passing}/{version.cases.length}</span> cases pass
        {" "}({strict ? "all four metrics" : data.rule.gated.join(", ")} at {data.threshold}, and the rating matches)
      </p>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {METRICS.map((m) => {
          const s = version.metrics[m];
          return (
            <Tile key={m} label={m} value={score(s.mean)} tag={isAdvisory(data, m) && !strict ? "Advisory" : undefined}
                  detail={`${pct(s.pass_rate)} pass (${s.passed}/${s.passed + s.failed})${s.errors ? `, ${s.errors} errors` : ""}`} />
          );
        })}
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <Tile label="SPA scope" value={pct(checks.agreement_scope.mean)}
              detail={`Share of retrieved passages from the SPA (n=${checks.agreement_scope.cases})`} />
        <Tile label="Bleed-free" value={pct(checks.trap_clean.mean)}
              detail={`No ancillary term presented as an SPA term (n=${checks.trap_clean.cases})`} />
        <Tile label="Rating match" value={pct(checks.rating_match.mean)}
              detail={`Rating equals counsel's expected rating (n=${checks.rating_match.cases})`} />
      </div>
    </div>
  );
}
