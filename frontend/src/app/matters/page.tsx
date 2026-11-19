"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Dialog } from "@/components/Dialog";
import { DEFAULT_PROFILE, ProfileFields } from "@/components/ProfileFields";
import { AnalysisTab } from "@/components/matter/AnalysisTab";
import { ChecklistTab } from "@/components/matter/ChecklistTab";
import { DocumentsTab } from "@/components/matter/DocumentsTab";
import { MemoryTab } from "@/components/matter/MemoryTab";
import { RequisitionsTab } from "@/components/matter/RequisitionsTab";
import { Badge, ErrorNote, Spinner } from "@/components/ui";
import { api, ApiError, errorText, type Matter, type MatterProfile, unwrap } from "@/lib/api/client";
import { useResource } from "@/lib/hooks";
import { formatDate } from "@/lib/labels";
import { matterHref } from "@/lib/routes";

const TABS = {
  documents: "Documents",
  index: "Data-room index",
  analysis: "Analysis",
  requisitions: "Requisitions",
  memory: "Memory",
  profile: "Deal profile",
} as const;
type Tab = keyof typeof TABS;

function ProfileTab({ matter, onSaved }: { matter: Matter; onSaved: () => void }) {
  const [profile, setProfile] = useState<MatterProfile>({ ...DEFAULT_PROFILE, ...matter.profile });
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function save() {
    setError(null);
    try {
      await unwrap(api.PATCH("/matters/{matter_id}", { params: { path: { matter_id: matter.id } }, body: { profile } }));
      setMessage("Saved. The data-room index and new requisitions use the updated profile.");
      onSaved();
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <div className="card">
      <div className="card-header">
        <div>
          <h3 className="font-serif text-lg font-semibold tracking-tight">Deal profile</h3>
          <p className="text-sm text-muted">Scoping decides which checklist items apply and frames the requisitions.</p>
        </div>
      </div>
      <div className="grid gap-5 p-5">
        <ProfileFields value={profile} onChange={(p) => { setProfile(p); setMessage(null); }} />
        <ErrorNote message={error} />
        <div className="flex flex-wrap items-center justify-end gap-3 border-t border-line pt-4">
          {message && <span role="status" className="text-sm text-muted">{message}</span>}
          <button type="button" className="btn-primary" onClick={save} disabled={matter.status !== "open"}>Save profile</button>
        </div>
      </div>
    </div>
  );
}

/** ARIA tabs: arrow keys, Home and End move between tabs (roving tabindex). */
function Tabs({ active, onSelect, counts }: { active: Tab; onSelect: (t: Tab) => void; counts: Partial<Record<Tab, number>> }) {
  const keys = Object.keys(TABS) as Tab[];
  function onKeyDown(e: React.KeyboardEvent) {
    const i = keys.indexOf(active);
    const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: keys.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    const tab = keys[(next + keys.length) % keys.length];
    onSelect(tab);
    document.getElementById(`tab-${tab}`)?.focus();
  }
  return (
    <div role="tablist" aria-label="Deal sections" onKeyDown={onKeyDown} className="flex gap-1 overflow-x-auto border-b border-line">
      {keys.map((key) => (
        <button key={key} role="tab" type="button" aria-selected={active === key} aria-controls={`panel-${key}`} id={`tab-${key}`}
                tabIndex={active === key ? 0 : -1} onClick={() => onSelect(key)}
                className={`-mb-px inline-flex shrink-0 items-center gap-2 rounded-t-md border-b-2 px-4 py-2.5 text-sm font-medium transition-colors ${
                  active === key ? "border-accent text-ink" : "border-transparent text-muted hover:bg-raised hover:text-ink"}`}>
          {TABS[key]}
          {counts[key] !== undefined && (
            <span className={`rounded-full px-1.5 py-px text-xs tabular-nums ${active === key ? "bg-accent/15 text-accent" : "bg-raised text-muted"}`}>
              {counts[key]}
            </span>
          )}
        </button>
      ))}
    </div>
  );
}

function MatterView() {
  const router = useRouter();
  const search = useSearchParams();
  const id = search.get("id") ?? "";
  const tab = (search.get("tab") as Tab) in TABS ? (search.get("tab") as Tab) : "documents";
  const [version, setVersion] = useState(0);
  const [confirming, setConfirming] = useState(false);
  const [closeError, setCloseError] = useState<string | null>(null);
  const matter = useResource(async () => {
    if (!id) throw new ApiError("No deal selected.", 404);
    return unwrap(api.GET("/matters/{matter_id}", { params: { path: { matter_id: id } } }));
  }, `${id}:${version}`);
  const refresh = () => setVersion((v) => v + 1);

  async function close() {
    try {
      await unwrap(api.DELETE("/matters/{matter_id}", { params: { path: { matter_id: id } } }));
      setConfirming(false);
      refresh();
    } catch (e) {
      setCloseError(errorText(e));
    }
  }

  if (matter.loading && !matter.data) return <Spinner label="Loading the deal" />;
  if (!matter.data) return <div className="grid gap-4"><ErrorNote message={matter.error} /><Link href="/" className="text-accent">Back to deals</Link></div>;
  const m = matter.data;

  return (
    <div className="grid gap-8">
      <header className="grid gap-3">
        <nav aria-label="Breadcrumb" className="text-sm text-muted"><Link href="/" className="hover:text-ink">Deals</Link> <span aria-hidden>/</span> {m.name}</nav>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="grid gap-2">
            <h1 className="font-serif text-3xl font-semibold tracking-tight sm:text-4xl">{m.name}</h1>
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted">
              <Badge tone={m.status === "open" ? "good" : "neutral"}>{m.status === "open" ? "Open" : "Closed"}</Badge>
              <span>{m.jurisdiction}</span><span aria-hidden>·</span>
              <span>Opened {formatDate(m.created_at)}</span><span aria-hidden>·</span>
              <span>{m.documents.length} documents</span>
            </p>
          </div>
          {m.status === "open" && <button type="button" className="btn-danger" onClick={() => setConfirming(true)}>Close deal</button>}
        </div>
      </header>

      <div className="grid gap-6">
        <Tabs active={tab} counts={{ documents: m.documents.length }}
              onSelect={(key) => router.replace(matterHref(id, key), { scroll: false })} />

        <section role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "documents" && <DocumentsTab matter={m} onChange={refresh} />}
        {tab === "index" && <ChecklistTab matterId={m.id} version={version} />}
        {tab === "analysis" && <AnalysisTab matter={m} onDone={refresh} />}
        {tab === "requisitions" && <RequisitionsTab matter={m} version={version} />}
        {tab === "memory" && <MemoryTab matter={m} />}
        {tab === "profile" && <ProfileTab key={version} matter={m} onSaved={refresh} />}
        </section>
      </div>

      <Dialog open={confirming} onClose={() => setConfirming(false)} title="Close this deal?">
        <p className="text-sm text-muted">
          Closing deletes the deal&apos;s search index (its vectors) and stops further uploads and analyses. The report and
          requisition list stay readable.
        </p>
        <ErrorNote message={closeError} />
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-secondary" onClick={() => setConfirming(false)}>Cancel</button>
          <button type="button" className="btn-danger" onClick={close}>Close deal</button>
        </div>
      </Dialog>
    </div>
  );
}

export default function MatterPage() {
  return <Suspense fallback={<Spinner label="Loading the deal" />}><MatterView /></Suspense>;
}
