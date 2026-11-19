"use client";

import { useState } from "react";
import { Badge, Chevron, ErrorNote, Spinner } from "@/components/ui";
import { api, type ChecklistCategory, unwrap } from "@/lib/api/client";
import { usePrintExpanded, useResource } from "@/lib/hooks";

type Status = ChecklistCategory["items"][number]["status"];

const STATUS: Record<Status, { label: string; tone: "good" | "bad" | "warn" | "neutral" | "accent" }> = {
  received: { label: "Received", tone: "good" },
  missing: { label: "Missing", tone: "bad" },
  expired: { label: "Expired", tone: "warn" },
  manual: { label: "Track as requisition", tone: "neutral" },
  not_applicable: { label: "Not applicable", tone: "neutral" },
};

/** Data-room index: coverage of the diligence checklist by domain (journey step 3). */
export function ChecklistTab({ matterId, version }: { matterId: string; version: number }) {
  const checklist = useResource(
    () => unwrap(api.GET("/matters/{matter_id}/checklist", { params: { path: { matter_id: matterId } } })),
    `${matterId}:${version}`,
  );
  const [showAll, setShowAll] = useState(false);
  usePrintExpanded();
  if (checklist.loading && !checklist.data) return <Spinner label="Loading the data-room index" />;
  if (!checklist.data) return <ErrorNote message={checklist.error} />;

  const items = checklist.data.flatMap((c) => c.items);
  const applicable = items.filter((i) => i.status !== "not_applicable");
  const received = applicable.filter((i) => i.status === "received").length;

  return (
    <div className="grid gap-4">
      <div className="card flex flex-wrap items-center justify-between gap-4 px-5 py-4">
        <dl className="flex flex-wrap gap-x-8 gap-y-2">
          {([["Received", received, "text-green"], ["Missing", applicable.filter((i) => i.status === "missing").length, "text-red"],
             ["To track by requisition", applicable.filter((i) => i.status === "manual").length, "text-ink"]] as const).map(([label, n, tone]) => (
            <div key={label} className="grid">
              <dt className="label mb-0">{label}</dt>
              <dd className={`font-serif text-2xl font-semibold tabular-nums ${tone}`}>{n}</dd>
            </div>
          ))}
          <div className="grid">
            <dt className="label mb-0">Coverage</dt>
            <dd className="pt-1.5 text-sm text-muted">{received} of {applicable.length} applicable items received</dd>
          </div>
        </dl>
        <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-muted hover:text-ink">
          <input type="checkbox" className="size-4 accent-accent" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />
          Show items that don&apos;t apply
        </label>
      </div>
      <ErrorNote message={checklist.error} />
      {checklist.data.map((category) => {
        const rows = category.items.filter((i) => showAll || i.status !== "not_applicable");
        if (rows.length === 0) return null;
        const got = rows.filter((i) => i.status === "received").length;
        return (
          <details key={category.id} className="card group" open={rows.some((i) => i.status === "missing" || i.status === "expired")}>
            <summary className="grid cursor-pointer items-center gap-x-4 gap-y-2 rounded-xl px-5 py-3.5 hover:bg-raised/50 sm:grid-cols-[1fr_10rem_auto]">
              <span className="flex items-center gap-2 font-medium">
                <Chevron className="text-muted transition-transform group-open:rotate-90" />{category.name}
              </span>
              <span className="flex items-center gap-2" aria-hidden>
                <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-raised">
                  <span className="block h-full rounded-full bg-green" style={{ width: `${rows.length ? (got / rows.length) * 100 : 0}%` }} />
                </span>
              </span>
              <span className="flex items-center gap-2 text-xs text-muted"><Badge>{category.workstream}</Badge><span className="tabular-nums">{got}/{rows.length} received</span></span>
            </summary>
            <ul className="divide-y divide-line border-t border-line">
              {rows.map((item) => (
                <li key={item.id} className="grid gap-1 px-5 py-3 sm:grid-cols-[1fr_auto] sm:items-start">
                  <div>
                    <p className="text-sm">{item.name}</p>
                    <p className="text-xs text-muted">
                      {[item.lookback && `Look-back: ${item.lookback}`, item.stage !== "diligence" && (item.stage === "pre_signing" ? "Pre-signing" : "Pre-closing"),
                        item.documents.length > 0 && `Provided: ${item.documents.join(", ")}`, item.detail].filter(Boolean).join(" · ")}
                    </p>
                  </div>
                  <Badge tone={STATUS[item.status].tone}>{STATUS[item.status].label}</Badge>
                </li>
              ))}
            </ul>
          </details>
        );
      })}
    </div>
  );
}
