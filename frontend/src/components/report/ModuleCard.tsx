"use client";

import { type FormEvent, useState } from "react";
import { Dialog } from "@/components/Dialog";
import { Badge, ErrorNote, RATING_RULE, RatingChip, Spinner } from "@/components/ui";
import { track } from "@/lib/analytics";
import { api, type DocumentContext, errorText, type Fact, type Module, type Protection, unwrap } from "@/lib/api/client";
import { PROTECTIONS } from "@/lib/labels";

const REVIEW: Record<string, { label: string; tone: "good" | "warn" }> = {
  verified: { label: "Verified by reviewer", tone: "good" },
  overruled: { label: "Overruled by reviewer", tone: "warn" },
  flagged: { label: "Flagged for expert review", tone: "warn" },
};

function SourcePanel({ fact, filename, onClose }: { fact: Fact | null; filename: string; onClose: () => void }) {
  const [context, setContext] = useState<DocumentContext | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedFor, setLoadedFor] = useState<string | null>(null);
  const key = fact ? `${fact.document_id}:${fact.start}` : null;
  if (fact && key !== loadedFor) {
    setLoadedFor(key);
    setContext(null);
    setError(null);
    unwrap(api.GET("/documents/{document_id}/context", {
      params: { path: { document_id: fact.document_id }, query: { start: fact.start, end: fact.end } },
    })).then(setContext).catch((e) => setError(errorText(e)));
  }
  return (
    <Dialog open={fact !== null} onClose={onClose} title={`In the source: ${filename}${fact?.section_ref ? ` · ${fact.section_ref}` : ""}`}>
      <ErrorNote message={error} />
      {!context && !error && <Spinner label="Loading the passage" />}
      {context && (
        <div className="max-h-[60vh] overflow-y-auto rounded-lg border border-line bg-canvas p-5 font-serif text-[0.95rem] leading-relaxed whitespace-pre-wrap">
          {context.before && <span className="text-muted">…{context.before}</span>}
          <mark className="rounded bg-[#2c4a75] px-0.5 text-ink">{context.quote}</mark>
          {context.after && <span className="text-muted">{context.after}…</span>}
        </div>
      )}
      <p className="text-xs text-muted">Characters {fact?.start}–{fact?.end} of the uploaded text. The highlighted quote is verbatim.</p>
      <div className="flex justify-end"><button type="button" className="btn-secondary" onClick={onClose}>Close</button></div>
    </Dialog>
  );
}

export function ModuleCard({ module: m, documents, matterId, editable, onChanged }: {
  module: Module; documents: Record<string, string>; matterId: string; editable: boolean; onChanged: () => void;
}) {
  const [source, setSource] = useState<Fact | null>(null);
  const [dialog, setDialog] = useState<"overrule" | "flag" | "requisition" | null>(null);
  const [corrected, setCorrected] = useState("");
  const [reason, setReason] = useState("");
  const [question, setQuestion] = useState("");
  const [protection, setProtection] = useState<Protection | "">(m.triage?.protection ?? "");
  const [disclose, setDisclose] = useState(m.triage?.include_in_disclosure ?? false);
  const [note, setNote] = useState(m.triage?.note ?? "");
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  type Reviewed = { action: "verify" | "flag" | "overrule" | "triage"; protection?: Protection };

  async function act(run: () => Promise<unknown>, done: string, reviewed?: Reviewed) {
    setBusy(true);
    setError(null);
    try {
      await run();
      if (reviewed) track("finding_reviewed", { matter_id: matterId, finding_id: m.id, rating: m.rating, ...reviewed });
      setStatus(done);
      setDialog(null);
      onChanged();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  // The browser never marks feedback training-eligible: that needs the admin token, which stays server-side.
  const feedback = (body: { action: "verify" | "flag" | "overrule"; corrected_value?: string; reason?: string }) =>
    unwrap(api.POST("/findings/{finding_id}/feedback", {
      params: { path: { finding_id: m.id } }, body: { ...body, training_eligible: false },
    }));

  function submitOverrule(e: FormEvent) {
    e.preventDefault();
    void act(() => feedback({ action: "overrule", corrected_value: corrected.trim(), reason: reason.trim() }), "Overrule recorded", { action: "overrule" });
  }

  function submitRequisition(e: FormEvent) {
    e.preventDefault();
    void act(() => unwrap(api.POST("/matters/{matter_id}/requisitions", {
      params: { path: { matter_id: matterId } }, body: { text: question.trim(), finding_id: m.id },
    })).then(() => setQuestion("")), "Requisition added to the list");
  }

  const review = m.review ? REVIEW[m.review.status] : null;
  const triageChanged = protection !== (m.triage?.protection ?? "") || disclose !== (m.triage?.include_in_disclosure ?? false)
    || note !== (m.triage?.note ?? "");

  return (
    <article id={`finding-${m.id}`} aria-labelledby={`title-${m.id}`}
             className={`card relative scroll-mt-24 grid gap-5 overflow-hidden p-6 pl-7 before:absolute before:inset-y-0 before:left-0 before:w-1 ${RATING_RULE[m.rating]}`}>
      <header className="flex flex-wrap items-start justify-between gap-3">
        <h3 id={`title-${m.id}`} className="font-serif text-2xl font-semibold tracking-tight break-after-avoid">
          <span className="mr-2.5 align-middle font-sans text-sm font-semibold text-muted tabular-nums">F{m.number}</span>{m.dimension_name}
        </h3>
        <div className="flex flex-wrap gap-2">
          <RatingChip rating={m.rating} />
          {review && <Badge tone={review.tone}>{review.label}</Badge>}
          {m.triage && <Badge tone="accent">{PROTECTIONS[m.triage.protection]}</Badge>}
          {m.triage?.include_in_disclosure && <Badge>For the disclosure letter</Badge>}
          {!m.certified && <Badge tone="warn" title="Produced while the primary review model was unavailable">Outside quality gate</Badge>}
        </div>
      </header>

      {m.review?.status === "overruled" && (
        <p className="rounded-md border-l-2 border-amber bg-amber-bg px-3 py-2 text-sm">
          <strong>Reviewer correction:</strong> {m.review.corrected_value}{m.review.reason ? ` — ${m.review.reason}` : ""}
        </p>
      )}
      {m.review?.status === "flagged" && m.review.reason && (
        <p className="rounded-md border-l-2 border-amber bg-amber-bg px-3 py-2 text-sm"><strong>Flagged:</strong> {m.review.reason}</p>
      )}
      {!m.clause_found && <p className="text-sm text-muted italic">No clause addressing this dimension was found in the documents reviewed.</p>}

      <div className="grid gap-2">
        <h4 className="label">Assessment</h4>
        <p className="max-w-[72ch] leading-relaxed">{m.rationale}</p>
        <p className="rounded-md border-l-2 border-accent bg-raised px-4 py-2.5 text-sm"><strong>Recommended action:</strong> {m.recommended_action}</p>
      </div>

      {m.facts.length > 0 && (
        <div className="grid gap-2">
          <h4 className="label">Key terms</h4>
          <ol className="grid gap-3">
            {m.facts.map((f) => (
              <li key={f.id} className="grid gap-2 rounded-lg border border-line bg-raised/40 p-4 break-inside-avoid">
                <p className="text-sm font-medium">
                  <span className="mr-2 text-xs text-muted">{f.id}</span>{f.statement}
                  {m.fact_ids.includes(f.id) && <span className="ml-2"><Badge tone="accent">Relied on</Badge></span>}
                </p>
                <blockquote className="border-l-2 border-line-strong pl-4 font-serif text-[0.95rem] leading-relaxed text-ink/90">“{f.quote}”</blockquote>
                <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
                  <span>{documents[f.document_id] ?? "Document"}{f.section_ref ? ` · ${f.section_ref}` : ""}</span>
                  <button type="button" className="btn-ghost text-xs print:hidden" onClick={() => setSource(f)}>
                    View in source
                  </button>
                </div>
              </li>
            ))}
          </ol>
        </div>
      )}

      {m.answers.length > 0 && (
        <div className="grid gap-2">
          <h4 className="label">Deal points</h4>
          <div className="overflow-x-auto rounded-lg border border-line print:overflow-visible">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-line"><tr><th className="th">Question</th><th className="th">Answer</th></tr></thead>
              <tbody className="divide-y divide-line">
                {m.answers.map((a) => (
                  <tr key={a.question_id} className="align-top break-inside-avoid">
                    <td className="px-4 py-2.5">{a.question || a.question_id}</td>
                    <td className="px-4 py-2.5">{a.options.length ? a.options.join("; ") : <span className="text-muted">Not addressed</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div className="panel grid gap-4 p-4 print:hidden" aria-label={`Reviewer actions for F${m.number}`}>
        <div className="flex flex-wrap items-center gap-2">
          <span className="label mb-0 mr-1">Review</span>
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => act(() => feedback({ action: "verify" }), "Verified", { action: "verify" })}>Verify</button>
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setReason(""); setDialog("flag"); }}>Flag</button>
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setCorrected(""); setReason(""); setDialog("overrule"); }}>Overrule</button>
          {editable && <button type="button" className="btn-secondary" onClick={() => setDialog("requisition")}>Raise requisition</button>}
        </div>
        <div className="grid gap-3 sm:grid-cols-[minmax(0,16rem)_1fr] sm:items-end">
          <div>
            <label htmlFor={`protection-${m.id}`} className="label">Protection</label>
            <select id={`protection-${m.id}`} className="field" value={protection} onChange={(e) => setProtection(e.target.value as Protection)}>
              <option value="" disabled>Not triaged</option>
              {(Object.entries(PROTECTIONS) as [Protection, string][]).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <div>
            <label htmlFor={`note-${m.id}`} className="label">Triage note (internal)</label>
            <input id={`note-${m.id}`} className="field" maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-4 border-t border-line pt-4">
          <label className="inline-flex cursor-pointer items-center gap-2 text-sm">
            <input type="checkbox" className="size-4 accent-accent" checked={disclose} onChange={(e) => setDisclose(e.target.checked)} />
            Include in the disclosure letter
          </label>
          <button type="button" className="btn-primary" disabled={busy || !protection || !triageChanged}
                  onClick={() => act(() => unwrap(api.PUT("/findings/{finding_id}/triage", {
                    params: { path: { finding_id: m.id } },
                    body: { protection: protection as Protection, include_in_disclosure: disclose, note: note.trim() || null },
                  })), "Triage saved", { action: "triage", protection: protection as Protection })}>
            Save triage
          </button>
          {status && <span role="status" className="text-sm text-muted">{status}</span>}
        </div>
        <ErrorNote message={dialog ? null : error} />
      </div>

      <Dialog open={dialog === "overrule"} onClose={() => setDialog(null)} title={`Overrule F${m.number}: ${m.dimension_name}`}>
        <form onSubmit={submitOverrule} className="grid gap-3">
          <div>
            <label htmlFor={`corrected-${m.id}`} className="label">Corrected value (required)</label>
            <input id={`corrected-${m.id}`} className="field" required maxLength={5000} placeholder="e.g. Amber, or the correct term"
                   value={corrected} onChange={(e) => setCorrected(e.target.value)} />
          </div>
          <div>
            <label htmlFor={`reason-${m.id}`} className="label">Reason (required)</label>
            <textarea id={`reason-${m.id}`} className="field min-h-24" required maxLength={5000} value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          <ErrorNote message={error} />
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={() => setDialog(null)}>Cancel</button>
            <button type="submit" className="btn-primary" disabled={busy || !corrected.trim() || !reason.trim()}>Record overrule</button>
          </div>
        </form>
      </Dialog>

      <Dialog open={dialog === "flag"} onClose={() => setDialog(null)} title={`Flag F${m.number} for expert review`}>
        <form onSubmit={(e) => { e.preventDefault(); void act(() => feedback({ action: "flag", reason: reason.trim() || undefined }), "Flagged", { action: "flag" }); }} className="grid gap-3">
          <div>
            <label htmlFor={`flag-${m.id}`} className="label">What should the expert look at? (optional)</label>
            <textarea id={`flag-${m.id}`} className="field min-h-20" maxLength={5000} value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          <ErrorNote message={error} />
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={() => setDialog(null)}>Cancel</button>
            <button type="submit" className="btn-primary" disabled={busy}>Flag</button>
          </div>
        </form>
      </Dialog>

      <Dialog open={dialog === "requisition"} onClose={() => setDialog(null)} title={`Raise a requisition from F${m.number}`}>
        <form onSubmit={submitRequisition} className="grid gap-3">
          <p className="text-xs text-muted">
            This goes to the other side: ask for documents or facts. Don&apos;t mention ratings, protections or valuation, and don&apos;t copy the finding or a quoted clause.
          </p>
          <label htmlFor={`question-${m.id}`} className="sr-only">Request</label>
          <textarea id={`question-${m.id}`} className="field min-h-24" required minLength={3} maxLength={2000} value={question}
                    placeholder="Please provide …" onChange={(e) => setQuestion(e.target.value)} />
          <ErrorNote message={error} />
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={() => setDialog(null)}>Cancel</button>
            <button type="submit" className="btn-primary" disabled={busy || question.trim().length < 3}>Add to requisitions</button>
          </div>
        </form>
      </Dialog>

      <SourcePanel fact={source} filename={source ? (documents[source.document_id] ?? "Document") : ""} onClose={() => setSource(null)} />
    </article>
  );
}
