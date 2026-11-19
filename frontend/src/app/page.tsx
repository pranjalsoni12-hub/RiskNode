"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type FormEvent, useState } from "react";
import { ProductPreview } from "@/components/ProductPreview";
import { DEFAULT_PROFILE, ProfileFields } from "@/components/ProfileFields";
import { Badge, Chevron, Empty, ErrorNote, SectionTitle, Spinner } from "@/components/ui";
import { track } from "@/lib/analytics";
import { api, errorText, type MatterListItem, type MatterProfile, unwrap } from "@/lib/api/client";
import { useResource } from "@/lib/hooks";
import { formatDate, JURISDICTIONS } from "@/lib/labels";
import { matterHref } from "@/lib/routes";

const TAGLINE = "The only self-improving due diligence associate you actually need.";

function NewMatter() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [jurisdiction, setJurisdiction] = useState<keyof typeof JURISDICTIONS>("IN");
  const [orgRegion, setOrgRegion] = useState("");
  const [profile, setProfile] = useState<MatterProfile>(DEFAULT_PROFILE);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const matter = await unwrap(api.POST("/matters", {
        body: { name: name.trim(), jurisdiction, org_region: orgRegion.trim() || null, profile },
      }));
      track("matter_created", {
        matter_id: matter.id, jurisdiction, deal_type: profile.deal_type ?? undefined, report_format: profile.report_format ?? "full",
      });
      router.push(matterHref(matter.id));
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="card" aria-labelledby="new-matter">
      <div className="card-header">
        <div>
          <h2 id="new-matter" className="font-serif text-xl font-semibold tracking-tight">New deal</h2>
          <p className="text-sm text-muted">One deal per target company. The jurisdiction decides which checklist applies.</p>
        </div>
      </div>
      <div className="grid gap-5 p-5">
        <div className="grid gap-4 sm:grid-cols-[2fr_1fr_1fr]">
          <div>
            <label htmlFor="matter-name" className="label">Deal name</label>
            <input id="matter-name" className="field" required maxLength={200} placeholder="Project Falcon: acquisition of Target Ltd"
                   value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <label htmlFor="matter-jurisdiction" className="label">Deal jurisdiction</label>
            <select id="matter-jurisdiction" className="field" value={jurisdiction}
                    onChange={(e) => setJurisdiction(e.target.value as keyof typeof JURISDICTIONS)}>
              {Object.entries(JURISDICTIONS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <div>
            <label htmlFor="matter-region" className="label">Your organisation&apos;s region</label>
            <input id="matter-region" className="field uppercase" maxLength={10} pattern="[A-Za-z]{2,10}" placeholder="IN"
                   value={orgRegion} onChange={(e) => setOrgRegion(e.target.value)} />
          </div>
        </div>
        <details className="panel group">
          <summary className="flex cursor-pointer items-center gap-2 rounded-lg px-4 py-3 text-sm font-medium text-ink hover:bg-raised-hover">
            <Chevron className="text-muted transition-transform group-open:rotate-90" />
            Deal profile <span className="font-normal text-muted">(scoping: decides which checklist items apply)</span>
          </summary>
          <div className="border-t border-line px-4 pt-4 pb-5"><ProfileFields value={profile} onChange={setProfile} idPrefix="new" /></div>
        </details>
        <ErrorNote message={error} />
        <div className="flex items-center justify-end gap-3 border-t border-line pt-4">
          <button type="submit" className="btn-primary" disabled={busy || !name.trim()}>{busy ? "Creating…" : "Create deal"}</button>
        </div>
      </div>
    </form>
  );
}

function MatterRow({ m }: { m: MatterListItem }) {
  const latest = m.latest_analysis;
  return (
    <li>
      <Link href={matterHref(m.id)}
            className="group grid gap-2 px-5 py-4 transition-colors hover:bg-raised sm:grid-cols-[minmax(0,1fr)_9rem_8rem_minmax(10rem,auto)_1rem] sm:items-center sm:gap-4">
        <div className="min-w-0">
          <p className="truncate font-medium">{m.name}</p>
          <p className="text-xs text-muted">{m.jurisdiction}</p>
        </div>
        <p className="text-sm text-muted"><span className="text-ink">{m.in_scope_documents}</span> of {m.documents} in scope</p>
        <p className="text-sm text-muted">{formatDate(m.created_at)}</p>
        <div className="flex flex-wrap gap-2">
          {m.status === "closed" && <Badge>Closed</Badge>}
          {!latest && <Badge>Not analysed</Badge>}
          {latest?.status === "running" || latest?.status === "queued" ? <Badge tone="accent">Analysing</Badge> : null}
          {latest?.status === "failed" && <Badge tone="bad">Analysis failed</Badge>}
          {latest?.report_id && <Badge tone="good">Report ready</Badge>}
        </div>
        <Chevron className="hidden text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-ink sm:block" />
      </Link>
    </li>
  );
}

const VIEWS = { open: "Active", closed: "Past / closed", all: "All" } as const;
type View = keyof typeof VIEWS;

export default function Home() {
  const matters = useResource(() => unwrap(api.GET("/matters")), "matters");
  const [view, setView] = useState<View>("open");
  const all = matters.data ?? [];
  const count: Record<View, number> = { open: all.filter((m) => m.status === "open").length,
    closed: all.filter((m) => m.status === "closed").length, all: all.length };
  const shown = all.filter((m) => view === "all" || m.status === view);
  const empty = { open: all.length ? "No active deals. Past deals stay under “Past / closed”." : "No deals yet. Create one above.",
    closed: "No closed deals yet. A closed deal keeps its report, requisitions and triage here.", all: "No deals yet. Create one above." }[view];

  return (
    <div className="grid gap-12">
      <section className="grid justify-items-start gap-5 pt-4">
        <p className="eyebrow">M&amp;A due diligence</p>
        <h1 className="max-w-3xl font-serif text-4xl leading-[1.12] font-semibold tracking-tight sm:text-[3.25rem]">{TAGLINE}</h1>
        <p className="max-w-2xl text-base leading-relaxed text-muted">
          Open a deal, load the data room, and RiskNode reviews the transaction agreement with verified quotes, tracks
          data-room coverage against the diligence checklist, and builds the requisition list.
        </p>
      </section>

      <ProductPreview />

      <NewMatter />

      <section aria-labelledby="matters">
        <SectionTitle aside={
          <div role="radiogroup" aria-label="Which deals" className="inline-flex rounded-lg border border-line-strong bg-canvas p-1">
            {(Object.entries(VIEWS) as [View, string][]).map(([key, label]) => (
              <button key={key} type="button" role="radio" aria-checked={view === key} onClick={() => setView(key)}
                      className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${view === key
                        ? "bg-accent text-on-accent shadow-sm" : "text-muted hover:bg-raised hover:text-ink"}`}>
                {label}<span className="tabular-nums opacity-80">{count[key]}</span>
              </button>
            ))}
          </div>
        }>
          <span id="matters">Deals</span>
        </SectionTitle>
        <ErrorNote message={matters.error} />
        {matters.loading && !matters.data ? <Spinner label="Loading deals" /> : shown.length === 0 ? (
          !matters.error && <Empty>{empty}</Empty>
        ) : (
          <div className="card overflow-hidden">
            <div aria-hidden className="th hidden border-b border-line sm:grid sm:grid-cols-[minmax(0,1fr)_9rem_8rem_minmax(10rem,auto)_1rem] sm:gap-4 sm:px-5">
              <span>Deal</span><span>Documents</span><span>Opened</span><span>Status</span><span />
            </div>
            <ul className="divide-y divide-line">{shown.map((m) => <MatterRow key={m.id} m={m} />)}</ul>
          </div>
        )}
      </section>
    </div>
  );
}
