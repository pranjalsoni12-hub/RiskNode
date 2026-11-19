"use client";

import Link from "next/link";
import { useState } from "react";
import { Badge, ErrorNote, RatingChip, Spinner } from "@/components/ui";
import { api, type Matter, type Precedent, unwrap } from "@/lib/api/client";
import { useResource } from "@/lib/hooks";
import { DIMENSION_NAMES, formatDate, PROTECTIONS } from "@/lib/labels";
import { matterHref } from "@/lib/routes";

const KIND = { verified: "Verified", overruled: "Overruled", triaged: "Triaged" } as const;
const SIDE = { buy: "Buy-side", vendor: "Vendor DD" } as const;

function PrecedentCard({ p }: { p: Precedent }) {
  return (
    <li className="card grid gap-3 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-0.5">
          <Link href={matterHref(p.matter_id)} className="font-medium hover:text-accent">{p.deal_name}</Link>
          <p className="text-xs text-muted">{p.jurisdiction} · {SIDE[p.side]} · {formatDate(p.updated_at)}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="accent">{p.dimension_name}</Badge>
          <Badge>{KIND[p.kind]}</Badge>
        </div>
      </div>
      <dl className="grid gap-3 text-sm sm:grid-cols-[max-content_1fr] sm:gap-x-6">
        <dt className="label mb-0 self-center">Rating</dt>
        <dd className="flex flex-wrap items-center gap-2">
          <RatingChip rating={p.rating} />
          {p.reviewer_rating && p.reviewer_rating !== p.rating && (<><span aria-hidden className="text-muted">→</span>
            <RatingChip rating={p.reviewer_rating} /><span className="text-xs text-muted">reviewer&apos;s rating</span></>)}
        </dd>
        {p.protection && (<><dt className="label mb-0 self-center">Protection</dt><dd>{PROTECTIONS[p.protection]}</dd></>)}
        <dt className="label mb-0">Position</dt><dd className="leading-relaxed">{p.position}</dd>
        {p.counsel_note && (<><dt className="label mb-0">Counsel&apos;s note</dt>
          <dd className="rounded-md border-l-2 border-accent bg-raised px-3 py-2 leading-relaxed">{p.counsel_note}</dd></>)}
      </dl>
    </li>
  );
}

/** Deal memory: how reviewers rated, overruled and protected the same points on other deals. */
export function MemoryTab({ matter }: { matter: Matter }) {
  const [query, setQuery] = useState("");
  const [submitted, setSubmitted] = useState("");
  const [dimension, setDimension] = useState("");
  const precedents = useResource(
    () => unwrap(api.GET("/precedents", { params: { query: {
      exclude_matter: matter.id, q: submitted || undefined, dimension: dimension ? [dimension] : undefined, limit: 100,
    } } })),
    `${matter.id}:${submitted}:${dimension}`,
  );
  const rows = precedents.data ?? [];
  const filtered = Boolean(submitted || dimension);

  return (
    <div className="grid gap-5">
      <div className="card">
        <div className="card-header">
          <div>
            <h3 className="font-serif text-lg font-semibold tracking-tight">Deal memory</h3>
            <p className="text-sm text-muted">
              Precedents from your other deals: verified and overruled findings, and the protections counsel chose. Only
              ratings, positions and counsel&apos;s own notes are kept, never another deal&apos;s documents.
            </p>
          </div>
        </div>
        <form className="flex flex-wrap items-end gap-3 p-5" onSubmit={(e) => { e.preventDefault(); setSubmitted(query.trim()); }}>
          <div className="min-w-56 flex-1">
            <label htmlFor="memory-q" className="label">Search</label>
            <input id="memory-q" type="search" className="field" maxLength={200} placeholder="e.g. escrow, lender consent, knowledge"
                   value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
          <div className="min-w-56">
            <label htmlFor="memory-dimension" className="label">Dimension</label>
            <select id="memory-dimension" className="field" value={dimension} onChange={(e) => setDimension(e.target.value)}>
              <option value="">All dimensions</option>
              {Object.entries(DIMENSION_NAMES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <button type="submit" className="btn-secondary">Search</button>
        </form>
      </div>

      <ErrorNote message={precedents.error} />
      {precedents.loading && !precedents.data ? <Spinner label="Loading precedents" /> : rows.length === 0 ? (
        filtered ? (
          <p className="rounded-xl border border-dashed border-line-strong/70 bg-surface/50 px-4 py-10 text-center text-sm text-muted">
            No precedents match. Try another word or all dimensions.
          </p>
        ) : (
          <div className="rounded-xl border border-dashed border-line-strong/70 bg-surface/50 px-6 py-10 text-center">
            <p className="font-serif text-lg font-semibold tracking-tight">No precedents from other deals yet</p>
            <p className="mx-auto mt-2 max-w-[60ch] text-sm leading-relaxed text-muted">
              Deal memory fills up as you review. On any deal&apos;s report, <span className="text-ink">Verify</span> or
              <span className="text-ink"> Overrule</span> a finding, or save a triage with a protection or note, and it becomes a
              precedent here for every other deal, open or closed.
            </p>
            <p className="mx-auto mt-2 max-w-[60ch] text-xs text-muted">This deal&apos;s own decisions appear on your other deals, not here.</p>
          </div>
        )
      ) : (
        <>
          <p className="text-sm text-muted"><span className="font-medium text-ink">{rows.length}</span> precedent{rows.length === 1 ? "" : "s"}</p>
          <ul className="grid gap-3">{rows.map((p) => <PrecedentCard key={p.id} p={p} />)}</ul>
        </>
      )}
    </div>
  );
}
