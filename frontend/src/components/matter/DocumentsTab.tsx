"use client";

import { type FormEvent, useRef, useState } from "react";
import { Badge, Empty, ErrorNote } from "@/components/ui";
import { since, track } from "@/lib/analytics";
import { errorText, type Matter, uploadDocument } from "@/lib/api/client";

const MAX_BYTES = 25 * 1024 * 1024;
const ACCEPTED = [".txt", ".md", ".pdf"];

type UploadState = { name: string; status: "waiting" | "uploading" | "done" | "error"; message?: string };

export function DocumentsTab({ matter, onChange }: { matter: Matter; onChange: () => void }) {
  const [dataClass, setDataClass] = useState<"public" | "private" | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [uploads, setUploads] = useState<UploadState[]>([]);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const open = matter.status === "open";
  const classes = new Set(matter.documents.filter((d) => d.analysed).map((d) => d.data_class));

  function choose(list: FileList | null) {
    setFiles(Array.from(list ?? []));
    setUploads([]);
  }

  function precheck(file: File): string | null {
    if (!ACCEPTED.some((ext) => file.name.toLowerCase().endsWith(ext))) return "Upload a .txt, .md or .pdf file";
    if (file.size > MAX_BYTES) return "File exceeds 25 MB";
    return null;
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!dataClass || files.length === 0) return;
    setBusy(true);
    const states: UploadState[] = files.map((f) => ({ name: f.name, status: "waiting" }));
    setUploads([...states]);
    for (const [i, file] of files.entries()) {  // one at a time: each upload is indexed before the next
      const problem = precheck(file);
      if (problem) {
        states[i] = { name: file.name, status: "error", message: problem };
      } else {
        states[i] = { name: file.name, status: "uploading" };
        setUploads([...states]);
        try {
          const started = performance.now();
          const d = await uploadDocument(matter.id, file, dataClass);
          track("document_uploaded", {
            matter_id: matter.id, document_id: d.id, data_class: d.data_class, doc_type: d.doc_type, scope: d.scope, duration_ms: since(started),
          });
          states[i] = { name: file.name, status: "done" };
        } catch (err) {
          states[i] = { name: file.name, status: "error", message: errorText(err) };
        }
      }
      setUploads([...states]);
    }
    setBusy(false);
    setFiles([]);
    if (input.current) input.current.value = "";
    onChange();
  }

  return (
    <div className="grid gap-6">
      {open ? (
        <form onSubmit={submit} className="card" aria-labelledby="upload-title">
          <div className="card-header">
            <div>
              <h3 id="upload-title" className="font-serif text-lg font-semibold tracking-tight">Add documents to the data room</h3>
              <p className="text-sm text-muted">Each file is classified, then indexed for review or counted toward the checklist.</p>
            </div>
          </div>
          <div className="grid gap-5 p-5">
          <div
            onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => { e.preventDefault(); setDragging(false); choose(e.dataTransfer.files); }}
            className={`grid place-items-center gap-3 rounded-lg border border-dashed px-4 py-10 text-center transition-colors ${
              dragging ? "border-accent bg-accent/5" : "border-line-strong bg-raised/60 hover:border-line-hover"}`}
          >
            <span aria-hidden className="grid size-11 place-items-center rounded-full border border-line bg-surface text-accent">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" className="size-5">
                <path d="M12 16V4m0 0-4.5 4.5M12 4l4.5 4.5M4 16.5V18a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-1.5" />
              </svg>
            </span>
            <p className="text-sm text-muted">Drag files here, or</p>
            <label className="btn-secondary cursor-pointer">
              Choose files
              <input ref={input} type="file" multiple accept={ACCEPTED.join(",")} className="sr-only"
                     onChange={(e) => choose(e.target.files)} />
            </label>
            <p className="text-xs text-muted">.txt, .md or .pdf with a text layer, up to 25 MB each</p>
            {files.length > 0 && <p className="rounded-md bg-surface px-3 py-1 text-sm font-medium">{files.length === 1 ? files[0].name : `${files.length} files selected`}</p>}
          </div>
          <fieldset>
            <legend className="label">Source of these documents (required)</legend>
            <div className="grid gap-2 sm:grid-cols-2">
              {([
                ["public", "Public", "Filed or published, e.g. SEC EDGAR or stock-exchange filings"],
                ["private", "Private data room", "Processed only by providers with verified no-training terms"],
              ] as const).map(([value, title, hint]) => (
                <label key={value} className={`flex cursor-pointer gap-3 rounded-lg border px-4 py-3 transition-colors ${
                  dataClass === value ? "border-accent bg-accent/10" : "border-line-strong bg-raised hover:border-line-hover"}`}>
                  <input type="radio" name="data_class" value={value} className="mt-1 accent-accent" required
                         checked={dataClass === value} onChange={() => setDataClass(value)} />
                  <span><span className="block text-sm font-medium">{title}</span><span className="text-xs text-muted">{hint}</span></span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="flex flex-wrap items-center justify-end gap-3 border-t border-line pt-4">
            {!dataClass && files.length > 0 && <span className="text-sm text-muted">Choose public or private first.</span>}
            <button type="submit" className="btn-primary" disabled={busy || !dataClass || files.length === 0}>
              {busy ? "Uploading…" : "Upload"}
            </button>
          </div>
          {uploads.length > 0 && (
            <ul className="panel grid divide-y divide-line text-sm" aria-live="polite">
              {uploads.map((u, i) => (
                <li key={`${u.name}-${i}`} className="flex flex-wrap items-center gap-2 px-4 py-2">
                  <span className="font-medium">{u.name}</span>
                  {u.status === "waiting" && <Badge>Waiting</Badge>}
                  {u.status === "uploading" && <Badge tone="accent">Uploading and indexing</Badge>}
                  {u.status === "done" && <Badge tone="good">Added</Badge>}
                  {u.status === "error" && <><Badge tone="bad">Not added</Badge><span className="text-red">{u.message}</span></>}
                </li>
              ))}
            </ul>
          )}
          </div>
        </form>
      ) : (
        <ErrorNote message="This matter is closed: its vectors are deleted and no more documents can be added." />
      )}

      {classes.size > 1 && (
        <p className="rounded-lg border border-line bg-surface px-4 py-3 text-sm text-muted">
          This matter mixes public and private documents, so the analysis runs on the private-data provider chain.
        </p>
      )}

      {matter.documents.length === 0 ? <Empty>No documents yet.</Empty> : (
        <div className="card overflow-x-auto">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Documents in this matter</caption>
            <thead className="border-b border-line">
              <tr><th className="th">Document</th><th className="th">Type</th><th className="th">Source</th><th className="th">Review</th></tr>
            </thead>
            <tbody className="divide-y divide-line">
              {matter.documents.map((d) => (
                <tr key={d.id} className="align-top transition-colors hover:bg-raised/50">
                  <td className="px-4 py-3 min-w-48 font-medium [overflow-wrap:anywhere]">{d.filename}</td>
                  <td className="px-4 py-3">{d.doc_type_label}</td>
                  <td className="px-4 py-3">{d.data_class === "public" ? "Public" : "Private"}</td>
                  <td className="px-4 py-3">
                    {d.scope === "out_of_scope" ? (
                      <div className="grid justify-items-start gap-1"><Badge tone="warn">Excluded</Badge><span className="text-xs text-muted">{d.scope_reason}</span></div>
                    ) : d.analysed ? <Badge tone="accent">Agreement analysis</Badge>
                      : <Badge title="Counts toward the checklist; not part of the agreement analysis">Diligence document</Badge>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
