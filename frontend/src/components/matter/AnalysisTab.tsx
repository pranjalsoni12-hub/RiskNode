"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Badge, ErrorNote, Spinner } from "@/components/ui";
import { since, track } from "@/lib/analytics";
import { type Analysis, ApiError, api, apiUrl, errorText, type Matter, unwrap } from "@/lib/api/client";
import { usePolling } from "@/lib/hooks";
import { DIMENSIONS, STAGES } from "@/lib/labels";
import { reportHref } from "@/lib/routes";

const POLL_MS = 2000;

type Step = "done" | "current" | "pending";
const STEP_LABEL: Record<Step, string> = { done: "Complete", current: "In progress", pending: "Waiting" };

function Stepper({ analysis }: { analysis: Analysis }) {
  const p = analysis.progress;
  const running = analysis.status === "queued" || analysis.status === "running";
  const step = (i: number): Step =>
    analysis.status === "done" || i < p.dimensions_done ? "done" : running && i === p.dimensions_done ? "current" : "pending";
  return (
    <ol className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
      {DIMENSIONS.slice(0, p.dimensions_total).map((name, i) => {
        const s = step(i);
        return (
          <li key={name} className={`flex items-center gap-3 rounded-lg border px-3 py-2.5 text-sm ${
            s === "current" ? "border-accent/60 bg-accent/10" : "border-line bg-raised/60"}`}>
            <span aria-hidden className={`grid size-6 shrink-0 place-items-center rounded-full border text-xs font-semibold ${
              s === "done" ? "border-green/60 bg-green-bg text-green" : s === "current" ? "border-accent text-accent" : "border-line-strong text-muted"}`}>
              {s === "done" ? "✓" : i + 1}
            </span>
            <span className="grid">
              <span className={s === "pending" ? "text-muted" : "text-ink"}>{name}</span>
              <span className="text-xs text-muted">{STEP_LABEL[s]}</span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

export function AnalysisTab({ matter, onDone }: { matter: Matter; onDone: () => void }) {
  const [analysis, setAnalysis] = useState<Analysis | null>();
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const startedAt = useRef<{ id: string; at: number } | null>(null);  // runs started in this session, for duration
  const running = analysis?.status === "queued" || analysis?.status === "running";
  const analysable = matter.documents.some((d) => d.analysed);

  useEffect(() => {  // resume from the latest analysis, e.g. after a reload
    unwrap(api.GET("/matters/{matter_id}/analyses/latest", { params: { path: { matter_id: matter.id } } }))
      .then(setAnalysis)
      .catch((e) => (e instanceof ApiError && e.status === 404 ? setAnalysis(null) : setError(errorText(e))));
  }, [matter.id]);

  usePolling(async () => {
    if (!analysis) return;
    try {
      const next = await unwrap(api.GET("/analyses/{job_id}", { params: { path: { job_id: analysis.id } } }));
      setAnalysis(next);
      if (next.status === "done" || next.status === "failed") {
        const own = startedAt.current?.id === next.id ? startedAt.current : null;
        track("analysis_finished", {
          matter_id: matter.id, analysis_id: next.id, status: next.status, dimensions_done: next.progress.dimensions_done,
          dimensions_total: next.progress.dimensions_total, duration_ms: own ? since(own.at) : undefined,
        });
        onDone();
      }
    } catch (e) {
      setError(errorText(e));
    }
  }, POLL_MS, running);

  async function start() {
    setStarting(true);
    setError(null);
    try {
      const at = performance.now();
      const job = await unwrap(api.POST("/matters/{matter_id}/analyses", { params: { path: { matter_id: matter.id } } }));
      startedAt.current = { id: job.id, at };
      track("analysis_started", {
        matter_id: matter.id, analysis_id: job.id, documents: matter.documents.filter((d) => d.analysed).length,
      });
      setAnalysis(job);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setStarting(false);
    }
  }

  if (analysis === undefined && !error) return <Spinner label="Loading the latest analysis" />;
  const p = analysis?.progress;
  const percent = p ? Math.round(((p.dimensions_done + (p.stage === "summarizing" || p.stage === "done" ? 0 : 0.5)) / (p.dimensions_total + 1)) * 100) : 0;

  return (
    <div className="grid gap-6">
      <div className="card">
        <div className="card-header">
          <div>
            <h3 className="font-serif text-lg font-semibold tracking-tight">Transaction-agreement review</h3>
            <p className="max-w-3xl text-sm text-muted">
              Six dimensions: Material Adverse Change, Indemnification &amp; Baskets, Representations &amp; Warranties,
              Conditions Precedent, Interim Covenants and Deal Protection. Every quote is checked against the uploaded text.
            </p>
          </div>
          <button type="button" className="btn-primary" onClick={start}
                  disabled={starting || running || matter.status !== "open" || !analysable}>
            {analysis ? "Run again" : "Run analysis"}
          </button>
        </div>
        {(!analysable || error) && (
          <div className="grid gap-3 px-5 py-4">
            {!analysable && <p className="text-sm text-muted">Upload a transaction agreement first.</p>}
            <ErrorNote message={error} />
          </div>
        )}
      </div>

      {analysis && p && (
        <div className="card grid gap-5 p-5" aria-live="polite">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-medium">
              {STAGES[p.stage]}{p.dimension && running ? `: ${p.dimension}` : ""}
            </p>
            {analysis.status === "done" && <Badge tone="good">Done</Badge>}
            {analysis.status === "failed" && <Badge tone="bad">Failed</Badge>}
            {running && <Badge tone="accent">Running</Badge>}
          </div>
          <div className="grid gap-2">
            <div className="h-2 overflow-hidden rounded-full bg-raised" role="progressbar" aria-valuemin={0} aria-valuemax={100}
                 aria-valuenow={analysis.status === "done" ? 100 : percent} aria-label="Analysis progress">
              <div className={`h-full rounded-full ${analysis.status === "failed" ? "bg-red" : "bg-accent"} transition-all duration-500`}
                   style={{ width: `${analysis.status === "done" ? 100 : percent}%` }} />
            </div>
            <p className="text-sm text-muted">{p.dimensions_done} of {p.dimensions_total} dimensions complete</p>
          </div>
          <Stepper analysis={analysis} />
          {analysis.error && <ErrorNote message={analysis.error} />}
          {analysis.report_id && (
            <div className="flex flex-wrap justify-end gap-3 border-t border-line pt-4">
              <a href={apiUrl(`/reports/${analysis.report_id}/html`)} target="_blank" rel="noreferrer" className="btn-secondary"
                 onClick={() => track("report_printed", { report_id: analysis.report_id!, format: matter.profile?.report_format ?? "full" })}>
                Printable report
              </a>
              <Link href={reportHref(analysis.report_id)} className="btn-primary">Open the report</Link>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
