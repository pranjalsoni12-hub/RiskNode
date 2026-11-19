"use client";

import { type FormEvent, useState } from "react";
import { OutreachDrawer } from "@/components/matter/OutreachDrawer";
import { Badge, Empty, ErrorNote, Spinner } from "@/components/ui";
import { api, apiUrl, errorText, type Matter, type Requisition, type RequisitionStatus, unwrap } from "@/lib/api/client";
import { since, track } from "@/lib/analytics";
import { useResource } from "@/lib/hooks";
import { REQUISITION_STATUS } from "@/lib/labels";

const PRIORITY_TONE = { high: "bad", normal: "neutral", low: "neutral" } as const;

function Row({ r, onSaved, editable }: { r: Requisition; onSaved: (r: Requisition) => void; editable: boolean }) {
  const [note, setNote] = useState(r.note ?? "");
  const [error, setError] = useState<string | null>(null);

  async function patch(body: { status?: RequisitionStatus; note?: string }) {
    setError(null);
    try {
      onSaved(await unwrap(api.PATCH("/requisitions/{requisition_id}", { params: { path: { requisition_id: r.id } }, body })));
    } catch (e) {
      setError(errorText(e));
    }
  }

  return (
    <li className="grid gap-2 px-5 py-4 transition-colors hover:bg-raised/40 md:grid-cols-[2.5rem_1fr_11rem] md:items-start">
      <span className="pt-0.5 text-sm font-medium text-muted tabular-nums">{r.number}</span>
      <div className="grid gap-1.5">
        <p className="text-sm leading-relaxed">{r.text}</p>
        <div className="flex flex-wrap gap-2 text-xs text-muted">
          <Badge tone={PRIORITY_TONE[r.priority]}>{r.priority === "high" ? "High priority" : r.priority === "low" ? "Low priority" : "Normal"}</Badge>
          <Badge>{r.workstream}</Badge>
          {r.reference && <span>Ref: {r.reference}</span>}
          {r.source === "finding" && <span>Raised from a finding</span>}
        </div>
        <label className="sr-only" htmlFor={`note-${r.id}`}>Internal note</label>
        <input id={`note-${r.id}`} className="field mt-1 max-w-xl text-xs" placeholder="Internal note (not exported)" value={note}
               disabled={!editable} onChange={(e) => setNote(e.target.value)}
               onBlur={() => note !== (r.note ?? "") && patch({ note })} />
        <ErrorNote message={error} />
      </div>
      <div>
        <label className="sr-only" htmlFor={`status-${r.id}`}>Status of request {r.number}</label>
        <select id={`status-${r.id}`} className="field" value={r.status} disabled={!editable}
                onChange={(e) => patch({ status: e.target.value as RequisitionStatus })}>
          {Object.entries(REQUISITION_STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
    </li>
  );
}

/** The supplemental requisition list: the final RFI/DDQ, built in code from the checklist,
 *  referenced schedules and the associate's own questions (journey step 9). */
export function RequisitionsTab({ matter, version }: { matter: Matter; version: number }) {
  const list = useResource(
    () => unwrap(api.GET("/matters/{matter_id}/requisitions", { params: { path: { matter_id: matter.id } } })),
    `${matter.id}:${version}`,
  );
  const categories = useResource(
    () => unwrap(api.GET("/matters/{matter_id}/checklist", { params: { path: { matter_id: matter.id } } })),
    matter.id,
  );
  const [items, setItems] = useState<Requisition[] | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState("");
  const [category, setCategory] = useState("other");
  const [priority, setPriority] = useState<"high" | "normal" | "low">("normal");
  const [outreach, setOutreach] = useState(false);
  const editable = matter.status === "open";
  const rows = items ?? list.data ?? [];

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      const started = performance.now();
      const out = await unwrap(api.POST("/matters/{matter_id}/requisitions/generate", { params: { path: { matter_id: matter.id } } }));
      track("requisitions_generated", {
        matter_id: matter.id, created: out.created, received: out.received, unchanged: out.unchanged,
        total: out.requisitions.length, duration_ms: since(started),
      });
      setItems(out.requisitions);
      setSummary(`${out.created} new · ${out.received} marked received · ${out.unchanged} unchanged`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await unwrap(api.POST("/matters/{matter_id}/requisitions", {
        params: { path: { matter_id: matter.id } }, body: { text: text.trim(), category, priority },
      }));
      setText("");
      setItems(null);
      await list.reload();
    } catch (err) {
      setError(errorText(err));
    }
  }

  function exported(exportFormat: "csv" | "html") {
    track("requisitions_exported", { matter_id: matter.id, export_format: exportFormat, total: rows.length });
  }

  function saved(r: Requisition) {
    setItems(rows.map((x) => (x.id === r.id ? r : x)));
  }

  const groups = rows.reduce<[string, Requisition[]][]>((acc, r) => {
    const last = acc[acc.length - 1];
    if (last && last[0] === r.category_name) last[1].push(r);
    else acc.push([r.category_name, [r]]);
    return acc;
  }, []);
  const open = rows.filter((r) => r.status === "open" || r.status === "sent").length;

  return (
    <div className="grid gap-5">
      <div className="card">
        <div className="card-header">
          <div>
            <h3 className="font-serif text-lg font-semibold tracking-tight">Supplemental requisitions</h3>
            <p className="text-sm text-muted">Built from the checklist, referenced schedules and your own questions. No AI writes or sends them.</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-primary" onClick={generate} disabled={busy || !editable}>
              {busy ? "Generating…" : "Generate from checklist"}
            </button>
            <a className="btn-secondary" href={apiUrl(`/matters/${matter.id}/requisitions.csv`)} download
               onClick={() => exported("csv")}>Export CSV</a>
            <a className="btn-secondary" href={apiUrl(`/matters/${matter.id}/requisitions/html`)} target="_blank" rel="noreferrer"
               onClick={() => exported("html")}>Printable list</a>
            {editable && (
              <button type="button" className="btn-secondary" disabled={open === 0} onClick={() => setOutreach(true)}>
                Request from Target
              </button>
            )}
          </div>
        </div>
        {(summary || error || list.error) && (
          <div className="grid gap-3 px-5 py-3.5">
            {summary && <p className="text-sm text-muted" role="status">{summary}</p>}
            <ErrorNote message={error ?? list.error} />
          </div>
        )}
      </div>

      {editable && (
        <form onSubmit={add} className="card grid gap-3 p-5" aria-labelledby="add-req">
          <div>
            <h3 id="add-req" className="font-serif text-lg font-semibold tracking-tight">Add a request</h3>
            <p className="text-sm text-muted">It goes to the other side, so it can&apos;t mention ratings, protections, valuation, or copy a finding or clause.</p>
          </div>
          <label htmlFor="req-text" className="sr-only">Request</label>
          <textarea id="req-text" className="field min-h-20" required minLength={3} maxLength={2000} value={text}
                    placeholder="Please provide the board resolution approving …" onChange={(e) => setText(e.target.value)} />
          <div className="flex flex-wrap items-end gap-3 [&>div]:min-w-44">
            <div>
              <label htmlFor="req-category" className="label">Domain</label>
              <select id="req-category" className="field" value={category} onChange={(e) => setCategory(e.target.value)}>
                <option value="other">Other</option>
                {(categories.data ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </div>
            <div>
              <label htmlFor="req-priority" className="label">Priority</label>
              <select id="req-priority" className="field" value={priority} onChange={(e) => setPriority(e.target.value as typeof priority)}>
                <option value="high">High</option><option value="normal">Normal</option><option value="low">Low</option>
              </select>
            </div>
            <button type="submit" className="btn-secondary" disabled={text.trim().length < 3}>Add request</button>
          </div>
        </form>
      )}

      {list.loading && !list.data ? <Spinner label="Loading requisitions" /> : rows.length === 0 ? (
        <Empty>No requisitions yet. Generate them from the checklist.</Empty>
      ) : (
        <>
          <p className="text-sm text-muted"><span className="font-medium text-ink">{rows.length}</span> requests · <span className="font-medium text-ink">{open}</span> open or sent</p>
          {groups.map(([name, reqs]) => (
            <section key={name} className="card" aria-label={name}>
              <h3 className="card-header py-3 text-sm font-semibold">{name}<span className="text-xs font-normal text-muted">{reqs.length} {reqs.length === 1 ? "request" : "requests"}</span></h3>
              <ul className="divide-y divide-line">
                {reqs.map((r) => <Row key={`${r.id}:${r.updated_at}`} r={r} onSaved={saved} editable={editable} />)}
              </ul>
            </section>
          ))}
        </>
      )}

      {outreach && (
        <OutreachDrawer matter={matter} requisitions={rows} open onClose={() => setOutreach(false)}
                        onSent={() => { setItems(null); void list.reload(); }} />
      )}
    </div>
  );
}
