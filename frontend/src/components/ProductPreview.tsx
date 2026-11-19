"use client";

import Image from "next/image";
import { useState } from "react";

/** Screens from a real sample run (NexaPay, a fictional Indian payments target), in /public/previews. */
const SCREENS = [
  {
    key: "index", label: "Data-room index", src: "/previews/data-room-index.jpg", width: 710, height: 746,
    caption: "Coverage against an 18-domain Indian diligence checklist: what is received, missing or to track by requisition.",
  },
  {
    key: "analysis", label: "Analysis", src: "/previews/analysis.jpg", width: 1312, height: 907,
    caption: "The transaction agreement reviewed across six dimensions, with every quote checked against the uploaded text.",
  },
  {
    key: "report", label: "Report", src: "/previews/report.jpg", width: 634, height: 1025,
    caption: "A Tier 1 report: scope, an executive summary that cites its findings, and a priority issues matrix.",
  },
  {
    key: "requisitions", label: "Requisitions", src: "/previews/requisitions.jpg", width: 616, height: 927,
    caption: "The supplemental requisition list, built in code from the checklist and missing schedules, ready to send.",
  },
] as const;

type Key = (typeof SCREENS)[number]["key"];

export function ProductPreview() {
  const [active, setActive] = useState<Key>("index");
  const keys = SCREENS.map((s) => s.key);
  const screen = SCREENS.find((s) => s.key === active)!;

  function onKeyDown(e: React.KeyboardEvent) {
    const i = keys.indexOf(active);
    const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: keys.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    const key = keys[(next + keys.length) % keys.length];
    setActive(key);
    document.getElementById(`preview-tab-${key}`)?.focus();
  }

  return (
    <section aria-labelledby="preview-title" className="grid gap-5">
      <div className="grid gap-1">
        <p className="eyebrow">Product preview</p>
        <h2 id="preview-title" className="font-serif text-2xl font-semibold tracking-tight">See a real workspace before you open a deal</h2>
        <p className="max-w-2xl text-sm text-muted">Screens from a sample run on a fictional Indian payments company and its five-document data room.</p>
      </div>
      <div className="card overflow-hidden">
        <div role="tablist" aria-label="Product preview" onKeyDown={onKeyDown}
             className="flex gap-1 overflow-x-auto border-b border-line bg-raised/40 px-3">
          {SCREENS.map((s) => (
            <button key={s.key} id={`preview-tab-${s.key}`} type="button" role="tab" aria-selected={active === s.key}
                    aria-controls="preview-panel" tabIndex={active === s.key ? 0 : -1} onClick={() => setActive(s.key)}
                    className={`-mb-px shrink-0 border-b-2 px-4 py-3 text-sm font-medium transition-colors ${active === s.key
                      ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"}`}>
              {s.label}
            </button>
          ))}
        </div>
        <div id="preview-panel" role="tabpanel" aria-labelledby={`preview-tab-${screen.key}`} className="grid gap-4 p-4 sm:p-6">
          <p className="text-sm text-muted">{screen.caption}</p>
          <div className="flex justify-center overflow-hidden rounded-lg border border-line bg-canvas">
            <Image key={screen.key} src={screen.src} width={screen.width} height={screen.height}
                   alt={`RiskNode ${screen.label} screen from the sample run`}
                   className="h-auto max-h-[34rem] w-auto max-w-full object-contain object-top" />
          </div>
        </div>
      </div>
    </section>
  );
}
