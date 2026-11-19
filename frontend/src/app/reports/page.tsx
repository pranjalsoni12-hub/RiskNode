"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { ModuleCard } from "@/components/report/ModuleCard";
import { Badge, Chevron, Empty, ErrorNote, RatingChip, Spinner } from "@/components/ui";
import { track } from "@/lib/analytics";
import { api, ApiError, apiUrl, type Matter, type Rating, type Report, type ReportFormat, unwrap } from "@/lib/api/client";
import { usePrintExpanded, useResource } from "@/lib/hooks";
import { FORMATS, formatDate, PROTECTIONS } from "@/lib/labels";
import { matterHref, reportHref } from "@/lib/routes";

const SECTIONS = [
  ["scope", "Scope & Documents Reviewed"],
  ["summary", "Executive Summary"],
  ["matrix", "Priority Issues Matrix"],
  ["modules", "Module Breakdowns"],
  ["missing-documents", "Missing Documents Schedule"],
  ["assumptions", "Assumptions & Limitations"],
] as const;

const GAP_STATUS = { missing: "Missing", expired: "Expired", omitted_from_public_filing: "Omitted from public filing" } as const;

function Section({ id, n, children }: { id: string; n: number; children: React.ReactNode }) {
  const title = SECTIONS.find(([key]) => key === id)![1];
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-24 grid gap-5">
      <h2 id={`${id}-title`} className="flex items-baseline gap-3 border-b border-line pb-3 font-serif text-[1.75rem] font-semibold tracking-tight">
        <span className="font-sans text-sm font-semibold text-accent tabular-nums">{String(n).padStart(2, "0")}</span>{title}
      </h2>
      {children}
    </section>
  );
}

function Cite({ id, n, report }: { id: string; n: number; report: Report }) {
  const target = report.modules.some((m) => m.id === id) ? `finding-${id}` : report.matrix.some((r) => r.finding_id === id) ? `matrix-${id}` : null;
  const cls = "mx-0.5 rounded-md border border-line-strong bg-raised px-1.5 py-0.5 align-[2px] font-sans text-xs font-semibold not-italic transition-colors";
  return target ? <a href={`#${target}`} className={`${cls} text-accent hover:border-accent`}>F{n}</a> : <span className={`${cls} text-muted`}>F{n}</span>;
}

function ReportBody({ report, matter, onChanged }: { report: Report; matter: Matter | undefined; onChanged: () => void }) {
  const documents = Object.fromEntries(report.documents_reviewed.map((d) => [d.id, d.filename]));
  const numbers = Object.fromEntries(report.matrix.map((r) => [r.finding_id, r.number]));
  const gapGroups = report.missing_documents.reduce<[string, typeof report.missing_documents][]>((acc, g) => {
    const last = acc[acc.length - 1];
    if (last && last[0] === g.category_name) last[1].push(g);
    else acc.push([g.category_name, [g]]);
    return acc;
  }, []);
  const counts = { Red: 0, Amber: 0, Green: 0 };
  report.matrix.forEach((r) => (counts[r.rating] += 1));
  usePrintExpanded();

  return (
    <div className="grid gap-12">
      <Section id="scope" n={1}>
        <dl className="card grid gap-px overflow-hidden bg-line sm:grid-cols-[1fr_1fr_2fr]">
          <div className="bg-surface px-5 py-4"><dt className="label">Date</dt><dd>{formatDate(report.created_at)}</dd></div>
          <div className="bg-surface px-5 py-4"><dt className="label">Jurisdiction</dt><dd>{report.jurisdiction}</dd></div>
          <div className="bg-surface px-5 py-4"><dt className="label">Findings</dt><dd className="flex flex-wrap gap-3">{(["Red", "Amber", "Green"] as const).map((r) => <span key={r} className="inline-flex items-center gap-1.5 tabular-nums">{counts[r]} <RatingChip rating={r} /></span>)}</dd></div>
        </dl>
        <div className="card overflow-x-auto">
          <table className="w-full text-left text-sm">
            <caption className="sr-only">Documents reviewed</caption>
            <thead className="border-b border-line"><tr><th className="th">Document</th><th className="th">Type</th><th className="th">Source</th></tr></thead>
            <tbody className="divide-y divide-line">
              {report.documents_reviewed.map((d) => (
                <tr key={d.id}><td className="px-4 py-2.5 min-w-48 font-medium [overflow-wrap:anywhere]">{d.filename}</td>
                  <td className="px-4 py-2.5">{d.doc_type_label}{!d.analysed && <span className="block text-xs text-muted">Diligence document; not part of the agreement analysis</span>}</td>
                  <td className="px-4 py-2.5">{d.data_class === "public" ? "Public" : "Private data room"}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
        {report.documents_excluded.length > 0 && (
          <div className="panel grid gap-2 px-5 py-4">
            <h3 className="label mb-0">Excluded from review</h3>
            <ul className="grid gap-1 text-sm">{report.documents_excluded.map((d) => <li key={d.id}><span className="font-medium">{d.filename}</span> <span className="text-muted">— {d.scope_reason}</span></li>)}</ul>
          </div>
        )}
      </Section>

      <Section id="summary" n={2}>
        {report.executive_summary.length === 0 ? <Empty>No summary was produced.</Empty> : (
          <div className="card max-w-[75ch] px-7 py-6 font-serif text-[1.15rem] leading-[1.75]">
            {report.executive_summary.map((s, i) => (
              <span key={i} className={s.generated ? "italic" : undefined}>
                {s.text}{s.finding_ids.map((fid, j) => <Cite key={fid} id={fid} n={s.finding_numbers[j]} report={report} />)}{" "}
              </span>
            ))}
          </div>
        )}
        {report.summary_sentences_removed > 0 && <p className="text-xs text-muted">{report.summary_sentences_removed} draft sentence(s) were removed for lacking a supporting finding or figure.</p>}
      </Section>

      <Section id="matrix" n={3}>
        <div className="card overflow-x-auto print:overflow-visible">
          <table className="w-full min-w-[44rem] text-left text-sm print:min-w-0 print:table-fixed print:text-xs [&_td]:[overflow-wrap:anywhere]">
            <caption className="sr-only">Priority issues, sorted by rating and dimension</caption>
            <thead className="border-b border-line">
              <tr><th className="th print:w-10">#</th><th className="th print:w-28">Dimension</th><th className="th print:w-24">Rating</th>
                <th className="th">Issue</th><th className="th">Recommended action</th><th className="th print:w-28">Protection</th></tr>
            </thead>
            <tbody className="divide-y divide-line">
              {report.matrix.map((r) => (
                <tr key={r.finding_id} id={`matrix-${r.finding_id}`} className="scroll-mt-24 align-top transition-colors break-inside-avoid hover:bg-raised/50">
                  <td className="px-4 py-3">{report.modules.some((m) => m.id === r.finding_id) ? <a href={`#finding-${r.finding_id}`} className="text-accent">F{r.number}</a> : `F${r.number}`}</td>
                  <td className="px-4 py-3 font-medium">{r.dimension_name}</td>
                  <td className="px-4 py-3"><RatingChip rating={r.rating} /></td>
                  <td className="px-4 py-3">{r.issue}</td>
                  <td className="px-4 py-3">{r.action}</td>
                  <td className="px-4 py-3">{r.protection ? PROTECTIONS[r.protection] : <span className="text-muted">Not triaged</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {report.recommendations.length > 0 && (
          <div className="card grid gap-3 px-5 py-4">
            <h3 className="font-serif text-lg font-semibold tracking-tight">Recommendations by protection</h3>
            <dl className="grid gap-1.5 text-sm sm:grid-cols-[max-content_1fr] sm:gap-x-6">
              {report.recommendations.map((g) => (
                <div key={g.protection} className="contents">
                  <dt className="font-medium">{g.label}</dt>
                  <dd className="flex flex-wrap gap-1">{g.finding_ids.map((fid) => <Cite key={fid} id={fid} n={numbers[fid]} report={report} />)}</dd>
                </div>
              ))}
            </dl>
          </div>
        )}
      </Section>

      <Section id="modules" n={4}>
        {report.modules.length === 0 ? <Empty>No findings meet this report format.</Empty> : report.modules.map((m) => (
          <ModuleCard key={`${m.id}:${m.review?.status}:${m.triage?.protection}:${m.triage?.note}:${m.triage?.include_in_disclosure}`}
                      module={m} documents={documents} matterId={report.matter_id} editable={matter?.status === "open"} onChanged={onChanged} />
        ))}
      </Section>

      <Section id="missing-documents" n={5}>
        {gapGroups.length === 0 ? <Empty>No missing documents were detected.</Empty> : gapGroups.map(([domain, gaps]) => (
          <details key={domain} className="card group" open={gaps.some((g) => g.kind !== "checklist")}>
            <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 rounded-xl px-5 py-3 hover:bg-raised/50">
              <h3 className="flex items-center gap-2 text-sm font-semibold"><Chevron className="text-muted transition-transform group-open:rotate-90" />{domain}</h3>
              <span className="text-xs text-muted">{gaps.length} {gaps.length === 1 ? "item" : "items"}</span>
            </summary>
            <ul className="divide-y divide-line border-t border-line">
              {gaps.map((g, i) => (
                <li key={`${g.item}-${i}`} className="grid gap-1 px-5 py-3 break-inside-avoid sm:grid-cols-[1fr_auto]">
                  <div><p className="text-sm font-medium">{g.item}</p><p className="text-xs text-muted">{g.detail}</p></div>
                  <div className="flex flex-wrap gap-2 sm:justify-end">
                    <Badge tone={g.status === "omitted_from_public_filing" ? "neutral" : g.status === "expired" ? "warn" : "bad"}>{GAP_STATUS[g.status]}</Badge>
                    {g.outreach_eligible ? <Badge tone="accent">Can be requested</Badge> : <Badge>Not requestable</Badge>}
                  </div>
                </li>
              ))}
            </ul>
          </details>
        ))}
        <p className="text-xs text-muted">This schedule is a snapshot from the analysis. The data-room index on the deal shows current coverage.</p>
      </Section>

      <Section id="assumptions" n={6}>
        <ol className="card grid max-w-[80ch] list-decimal gap-2.5 py-5 pr-6 pl-11 text-sm leading-relaxed marker:text-muted">{report.assumptions.map((a, i) => <li key={i}>{a}</li>)}</ol>
      </Section>
    </div>
  );
}

function ReportView() {
  const search = useSearchParams();
  const id = search.get("id") ?? "";
  const router = useRouter();
  const requested = search.get("format") as ReportFormat | null;
  const format = requested && requested in FORMATS ? requested : undefined;
  const report = useResource(async () => {
    if (!id) throw new ApiError("No report selected.", 404);
    return unwrap(api.GET("/reports/{report_id}", { params: { path: { report_id: id }, query: format ? { format } : {} } }));
  }, `${id}:${format ?? "default"}`);
  const matterId = report.data?.matter_id;
  const matter = useResource(async () => (matterId ? unwrap(api.GET("/matters/{matter_id}", { params: { path: { matter_id: matterId } } })) : undefined),
    matterId ?? "none");

  const r = report.data;
  const viewed = useRef<string | null>(null);
  useEffect(() => {
    if (!r || viewed.current === `${r.id}:${r.format}`) return;
    viewed.current = `${r.id}:${r.format}`;
    const counts = { red: 0, amber: 0, green: 0 };
    r.matrix.forEach((row) => (counts[row.rating.toLowerCase() as Lowercase<Rating>] += 1));
    track("report_viewed", {
      matter_id: r.matter_id, report_id: r.id, format: r.format, findings: r.matrix.length, ...counts,
      missing_documents: r.missing_documents.length,
    });
  }, [r]);
  const active = useActiveSection(Boolean(r));

  if (report.loading && !r) return <Spinner label="Loading the report" />;
  if (!r) return <div className="grid gap-4"><ErrorNote message={report.error} /><Link href="/" className="text-accent">Back to deals</Link></div>;
  const printHref = apiUrl(`/reports/${r.id}/html?format=${r.format}`);

  return (
    <div className="grid gap-10 lg:grid-cols-[14rem_minmax(0,1fr)] print:block">
      <aside className="lg:sticky lg:top-24 lg:self-start print:hidden">
        <nav aria-label="Report sections" className="card grid gap-0.5 p-2 text-sm">
          <p className="label px-2.5 pt-1.5">Contents</p>
          {SECTIONS.map(([key, title], i) => (
            <a key={key} href={`#${key}`} aria-current={active === key ? "location" : undefined}
               className={`flex gap-2 rounded-md border-l-2 px-2.5 py-1.5 transition-colors ${active === key
                 ? "border-accent bg-raised text-ink" : "border-transparent text-muted hover:bg-raised hover:text-ink"}`}>
              <span className="tabular-nums text-muted">{i + 1}.</span>{title}
            </a>
          ))}
        </nav>
      </aside>
      <div className="grid min-w-0 gap-12">
        <header className="grid gap-5">
          <nav aria-label="Breadcrumb" className="text-sm text-muted print:hidden">
            <Link href="/" className="hover:text-ink">Deals</Link> <span aria-hidden>/</span>{" "}
            <Link href={matterHref(r.matter_id)} className="hover:text-ink">{r.matter_name}</Link> <span aria-hidden>/</span> Report
          </nav>
          <div className="grid gap-2">
            <p className="eyebrow">Tier 1 Due Diligence Report</p>
            <h1 className="font-serif text-4xl font-semibold tracking-tight print:text-3xl">{r.matter_name}</h1>
          </div>
          <div className="card flex flex-wrap items-center justify-between gap-3 px-4 py-3 print:hidden">
            <div role="radiogroup" aria-label="Report format" className="inline-flex rounded-lg border border-line-strong bg-canvas p-1">
              {(Object.entries(FORMATS) as [ReportFormat, string][]).map(([key, label]) => (
                <button key={key} type="button" role="radio" aria-checked={r.format === key}
                        onClick={() => router.replace(reportHref(r.id, key), { scroll: false })}
                        className={`rounded-md px-3.5 py-1.5 text-sm font-medium transition-colors ${r.format === key
                          ? "bg-accent text-on-accent shadow-sm" : "text-muted hover:bg-raised hover:text-ink"}`}>
                  {label}
                </button>
              ))}
            </div>
            <a href={printHref} target="_blank" rel="noreferrer" className="btn-secondary"
               onClick={() => track("report_printed", { report_id: r.id, format: r.format })}>Print / PDF</a>
          </div>
          <ErrorNote message={report.error} />
        </header>
        <ReportBody report={r} matter={matter.data} onChanged={() => void report.reload()} />
      </div>
    </div>
  );
}

/** The last section whose heading has passed under the sticky header, for the contents highlight. */
function useActiveSection(ready: boolean): string {
  const [active, setActive] = useState<string>(SECTIONS[0][0]);
  useEffect(() => {
    if (!ready) return;
    let frame = 0;
    const update = () => {
      frame = 0;
      const atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
      const passed = SECTIONS.filter(([key]) => (document.getElementById(key)?.getBoundingClientRect().top ?? Infinity) <= 120);
      setActive(atBottom ? SECTIONS[SECTIONS.length - 1][0] : (passed.at(-1)?.[0] ?? SECTIONS[0][0]));
    };
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(update); };
    update();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => { window.removeEventListener("scroll", onScroll); cancelAnimationFrame(frame); };
  }, [ready]);
  return active;
}

export default function ReportPage() {
  return <Suspense fallback={<Spinner label="Loading the report" />}><ReportView /></Suspense>;
}
