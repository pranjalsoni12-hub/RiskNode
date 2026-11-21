"use client";

import { useEffect, useState } from "react";
import { Breakdown } from "@/components/evals/Breakdown";
import { CaseExplorer } from "@/components/evals/CaseExplorer";
import { VersionComparison } from "@/components/evals/VersionComparison";
import { VersionKpis, VersionSwitcher } from "@/components/evals/VersionKpis";
import { ErrorNote, SectionTitle, Spinner } from "@/components/ui";
import { type Dashboard, DASHBOARD_URL } from "@/lib/evals";

export default function EvalsPage() {
  const [data, setData] = useState<Dashboard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [current, setCurrent] = useState<string | null>(null);
  const [strict, setStrict] = useState(false);

  useEffect(() => {
    let live = true;
    fetch(DASHBOARD_URL)
      .then((res) => {
        if (!res.ok) throw new Error(`The evaluation snapshot could not be loaded (HTTP ${res.status}).`);
        return res.json() as Promise<Dashboard>;
      })
      .then((d) => {
        if (!live) return;
        setData(d);
        setCurrent(d.versions.at(-1)?.id ?? null);
      })
      .catch((err: unknown) => live && setError(err instanceof Error ? err.message : "The evaluation snapshot could not be loaded."));
    return () => { live = false; };
  }, []);

  const version = data?.versions.find((v) => v.id === current);
  return (
    <div className="grid gap-12">
      <section className="grid gap-3">
        <p className="eyebrow">Evaluations</p>
        <h1 className="font-serif text-3xl font-semibold tracking-tight sm:text-4xl">How accurate is the review?</h1>
        <p className="max-w-3xl text-muted">
          Each run puts the real retrieval and analysis pipeline through 24 golden questions on a fictional data room,
          across all six deal dimensions, for buy-side and vendor-side clients. An LLM judge scores relevancy,
          faithfulness to the retrieved passages and legal correctness against counsel&apos;s expected answer, and four
          checks need no judge at all. The runs change retrieval only.
        </p>
      </section>

      {error && <ErrorNote message={error} />}
      {!data && !error && <Spinner label="Loading the evaluation snapshot" />}

      {data && version && (
        <>
          <section aria-labelledby="kpis" className="grid gap-4">
            <SectionTitle description="Mean score and pass rate at the threshold, for the selected run.">
              <span id="kpis">Headline metrics</span>
            </SectionTitle>
            <VersionSwitcher data={data} current={version.id} onChange={setCurrent} />
            <VersionKpis data={data} version={version} strict={strict} />
          </section>

          <section aria-labelledby="compare">
            <SectionTitle description="Every run side by side. Deltas are against the previous run; higher is better throughout.">
              <span id="compare">Run comparison</span>
            </SectionTitle>
            <VersionComparison data={data} strict={strict} />
          </section>

          <section aria-labelledby="breakdown">
            <SectionTitle description={`Share of cases passing in ${version.id}, by deal dimension and by client side.`}>
              <span id="breakdown">Dimension and side breakdown</span>
            </SectionTitle>
            <Breakdown data={data} version={version} strict={strict} />
          </section>

          <section aria-labelledby="cases">
            <SectionTitle description={`The ${version.cases.length} test cases of ${version.id}. Open a case for the input, both outputs and every score with the judge's reason.`}>
              <span id="cases">Test cases</span>
            </SectionTitle>
            <CaseExplorer data={data} version={version} strict={strict} onStrict={setStrict} />
          </section>

          <p className="border-t border-line pt-4 text-xs text-muted">
            {data.dataset.name} · snapshot of {data.snapshot.slice(0, 10)} · one run per version. A case passes when{" "}
            {strict ? "all four metrics" : data.rule.gated.join(", ")} reach {data.threshold} and the rating matches.{" "}
            {strict ? "" : `${data.rule.advisory.join(", ")} is advisory because whole sections are packed into the context. `}
            The judge comes from the same model family as the pipeline, so it grades its own family&apos;s output; Legal
            Correctness is scored against counsel&apos;s expected answer to offset that.
          </p>
        </>
      )}
    </div>
  );
}
