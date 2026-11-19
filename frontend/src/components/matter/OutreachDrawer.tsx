"use client";

import { useEffect, useMemo, useState } from "react";
import { Dialog } from "@/components/Dialog";
import { Drawer } from "@/components/Drawer";
import { Badge, ErrorNote, Spinner } from "@/components/ui";
import { api, errorText, type Matter, type OutreachChannel, type OutreachDraft, type Requisition, unwrap } from "@/lib/api/client";

const CHANNELS: Record<OutreachChannel, string> = { email: "Email", message: "Message", call: "Call checklist" };
const OPEN = new Set(["open", "sent"]);
const MAILTO_LIMIT = 1800; // mail apps truncate long mailto: links; past this, copy instead

function storageKey(matterId: string) {
  return `risknode:call:${matterId}`;
}

function readTicks(matterId: string): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(storageKey(matterId)) ?? "[]") as string[]);
  } catch {
    return new Set();
  }
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setDone(true);
      setTimeout(() => setDone(false), 2000);
    } catch {
      setDone(false);
    }
  }
  return <button type="button" className="btn-secondary" onClick={copy}>{done ? "Copied" : label}</button>;
}

/** "Request from Target": pick open requests and turn them into an email, a short message or a call
 *  checklist. The text is written by code from the requests alone: no notes, findings or ratings. */
export function OutreachDrawer({ matter, requisitions, open, onClose, onSent }: {
  matter: Matter; requisitions: Requisition[]; open: boolean; onClose: () => void; onSent: () => void;
}) {
  const candidates = useMemo(() => requisitions.filter((r) => OPEN.has(r.status)), [requisitions]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [channel, setChannel] = useState<OutreachChannel>("email");
  const [draft, setDraft] = useState<OutreachDraft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [mode, setMode] = useState<"sandbox" | "live">("sandbox");
  const [recipient, setRecipient] = useState("");
  const [subject, setSubject] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [sendKey, setSendKey] = useState("");
  const [sentNote, setSentNote] = useState<string | null>(null);
  const [ticks, setTicks] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (!open) return;
    setSelected(new Set(candidates.filter((r) => r.priority === "high").map((r) => r.id)));
    setTicks(readTicks(matter.id));
    setSentNote(null);
    unwrap(api.GET("/outreach/config")).then((c) => setMode(c.mode)).catch(() => setMode("sandbox"));
  }, [open, candidates, matter.id]);

  const ids = useMemo(() => candidates.filter((r) => selected.has(r.id)).map((r) => r.id), [candidates, selected]);
  const idsKey = ids.join(",");

  useEffect(() => {
    if (!open || ids.length === 0) {
      setDraft(null);
      return;
    }
    let live = true;
    setLoading(true);
    setError(null);
    unwrap(api.POST("/matters/{matter_id}/outreach/compose", {
      params: { path: { matter_id: matter.id } }, body: { requisition_ids: ids, channel },
    })).then((d) => {
      if (!live) return;
      setDraft(d);
      if (d.subject) setSubject((s) => s || d.subject!);
    }).catch((e) => live && setError(errorText(e))).finally(() => live && setLoading(false));
    return () => { live = false; };
    // idsKey stands for ids
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, idsKey, channel, matter.id]);

  function toggle(id: string) {
    setSelected((s) => { const next = new Set(s); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  }

  function tick(id: string) {
    setTicks((t) => {
      const next = new Set(t);
      if (next.has(id)) next.delete(id); else next.add(id);
      try { localStorage.setItem(storageKey(matter.id), JSON.stringify([...next])); } catch { /* per-browser convenience only */ }
      return next;
    });
  }

  async function send() {
    setError(null);
    try {
      const out = await unwrap(api.POST("/matters/{matter_id}/outreach/send", {
        params: { path: { matter_id: matter.id } },
        body: { requisition_ids: ids, recipient: recipient.trim(), subject: subject.trim(), idempotency_key: sendKey },
      }));
      setConfirming(false);
      setSentNote(`Sent to ${recipient.trim()}. ${out.sent} request${out.sent === 1 ? "" : "s"} marked sent.`);
      onSent();
    } catch (e) {
      setConfirming(false);
      setError(errorText(e));
    }
  }

  const emailSubject = subject.trim() || draft?.subject || "";
  const mailto = draft && channel === "email"
    ? `mailto:${encodeURIComponent(recipient.trim())}?subject=${encodeURIComponent(emailSubject)}&body=${encodeURIComponent(draft.body)}`
    : "";
  const emailText = draft ? `Subject: ${emailSubject}\n\n${draft.body}` : "";
  const groups = (draft?.items ?? []).reduce<[string, OutreachDraft["items"]][]>((acc, item) => {
    const last = acc[acc.length - 1];
    if (last && last[0] === item.category_name) last[1].push(item);
    else acc.push([item.category_name, [item]]);
    return acc;
  }, []);
  const editable = matter.status === "open";

  return (
    <Drawer open={open} onClose={onClose} title="Request from Target"
            description="Built from the selected requests only. Internal notes, findings, ratings and protections never appear.">
      <section aria-labelledby="outreach-pick" className="grid gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="outreach-pick" className="label mb-0">Requests ({ids.length} of {candidates.length} selected)</h3>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary h-8 px-3"
                    onClick={() => setSelected(new Set(candidates.filter((r) => r.priority === "high").map((r) => r.id)))}>High priority</button>
            <button type="button" className="btn-secondary h-8 px-3" onClick={() => setSelected(new Set(candidates.map((r) => r.id)))}>All open</button>
            <button type="button" className="btn-secondary h-8 px-3" onClick={() => setSelected(new Set())}>None</button>
          </div>
        </div>
        {candidates.length === 0 ? <p className="text-sm text-muted">No open requests. Generate requisitions first.</p> : (
          <ul className="panel max-h-56 divide-y divide-line overflow-y-auto">
            {candidates.map((r) => (
              <li key={r.id}>
                <label className="flex cursor-pointer items-start gap-3 px-3 py-2 text-sm hover:bg-raised-hover">
                  <input type="checkbox" className="mt-1 size-4 accent-accent" checked={selected.has(r.id)} onChange={() => toggle(r.id)}
                         aria-label={`Include request ${r.number}`} />
                  <span className="w-7 shrink-0 text-muted tabular-nums">{r.number}</span>
                  <span className="flex-1">{r.text}</span>
                  {r.priority === "high" && <Badge tone="bad">High</Badge>}
                </label>
              </li>
            ))}
          </ul>
        )}
      </section>

      <div role="tablist" aria-label="Channel" className="flex gap-1 border-b border-line">
        {(Object.entries(CHANNELS) as [OutreachChannel, string][]).map(([key, label]) => (
          <button key={key} type="button" role="tab" aria-selected={channel === key} onClick={() => setChannel(key)}
                  className={`-mb-px border-b-2 px-4 py-2 text-sm font-medium transition-colors ${channel === key
                    ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"}`}>
            {label}
          </button>
        ))}
      </div>

      <section role="tabpanel" aria-label={CHANNELS[channel]} className="grid gap-4">
        <ErrorNote message={error} />
        {sentNote && <p role="status" className="rounded-md border border-green/50 bg-green-bg px-3 py-2 text-sm text-green">{sentNote}</p>}
        {ids.length === 0 ? <p className="text-sm text-muted">Select at least one request.</p> : loading && !draft ? <Spinner label="Preparing" /> : draft && (
          <>
            {channel === "email" && (
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="outreach-to" className="label">To</label>
                  <input id="outreach-to" type="email" className="field" placeholder="counsel@target.example" value={recipient}
                         onChange={(e) => setRecipient(e.target.value)} />
                </div>
                <div>
                  <label htmlFor="outreach-subject" className="label">Subject</label>
                  <input id="outreach-subject" className="field" maxLength={200} value={subject} onChange={(e) => setSubject(e.target.value)} />
                </div>
              </div>
            )}
            {channel === "call" ? (
              <div className="grid gap-3">
                {groups.map(([domain, items]) => (
                  <fieldset key={domain} className="panel grid gap-1 p-3">
                    <legend className="px-1 text-sm font-semibold">{domain}</legend>
                    {items.map((item) => (
                      <label key={item.requisition_id} className="flex cursor-pointer items-start gap-3 rounded px-1 py-1 text-sm hover:bg-raised-hover">
                        <input type="checkbox" className="mt-1 size-4 accent-accent" checked={ticks.has(item.requisition_id)}
                               onChange={() => tick(item.requisition_id)} aria-label={`Discussed request ${item.number}`} />
                        <span className={ticks.has(item.requisition_id) ? "text-muted line-through" : undefined}>
                          <span className="mr-2 text-muted tabular-nums">#{item.number}</span>{item.text}
                        </span>
                      </label>
                    ))}
                  </fieldset>
                ))}
                <p className="text-xs text-muted">Ticks are kept in this browser only. For each item, confirm whether it exists, who will provide it and by when.</p>
              </div>
            ) : (
              <pre aria-label={`${CHANNELS[channel]} preview`}
                   className="max-h-[45vh] overflow-y-auto rounded-lg border border-line bg-canvas p-4 font-sans text-sm leading-relaxed whitespace-pre-wrap">
                {channel === "email" ? emailText : draft.body}
              </pre>
            )}
            <div className="flex flex-wrap items-center justify-end gap-2">
              {channel === "email" && (
                <>
                  <CopyButton text={emailText} label="Copy email" />
                  {mailto.length <= MAILTO_LIMIT
                    ? <a className="btn-secondary" href={mailto}>Open in mail app</a>
                    : <span className="text-xs text-muted">Too long for a mail link: copy it instead.</span>}
                  {mode === "live" ? (
                    <button type="button" className="btn-primary" disabled={!editable || !recipient.trim() || !emailSubject}
                            onClick={() => { setSendKey(crypto.randomUUID().replaceAll("-", "")); setConfirming(true); }}>Send via Postmark</button>
                  ) : <Badge title="OUTREACH_MODE is sandbox: nothing is sent from RiskNode">Sandbox: copy or open in your mail app</Badge>}
                </>
              )}
              {channel === "message" && <CopyButton text={draft.body} label="Copy message" />}
              {channel === "call" && <CopyButton text={draft.body} label="Copy checklist" />}
            </div>
          </>
        )}
      </section>

      <Dialog open={confirming} onClose={() => setConfirming(false)} title="Send this email?">
        <p className="text-sm text-muted">
          {ids.length} request{ids.length === 1 ? "" : "s"} will be emailed to <span className="font-medium text-ink">{recipient.trim()}</span> and
          marked sent. The send is logged.
        </p>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-secondary" onClick={() => setConfirming(false)}>Cancel</button>
          <button type="button" className="btn-primary" onClick={send}>Send</button>
        </div>
      </Dialog>
    </Drawer>
  );
}
