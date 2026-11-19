import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { EVENTS } from "../src/lib/analytics/schema";
import { installPostHogSink, posthogLive, rescan } from "./posthog";

// The associate journey end to end: intake, data room, analysis, report, review and triage,
// requisitions, close. Offline against the fake API by default; LIVE=1 runs it on a real contract.
const live = Boolean(process.env.LIVE);
// The API the browser calls directly (NEXT_PUBLIC_API_URL in playwright.config.ts).
const API = live ? "http://localhost:8000" : "http://127.0.0.1:8001";
const SHOTS = process.env.SHOTS_DIR;
const FEE = "The Company shall pay Parent a termination fee of $10,000,000 if this Agreement is terminated";
const MERGER = "AGREEMENT AND PLAN OF MERGER\n\nby and among Parent, Merger Sub and the Company.\n\n"
  + `Section 7.5 Termination Fee. ${FEE} pursuant to Section 7.4(b).\n\n`
  + "Except as set forth in Section 3.4(a) of the Company Disclosure Letter, the Company has no liabilities.\n\n"
  + 'Section 1.1 "Company Material Adverse Effect" means any change that is materially adverse to the Company.\n\n'
  + "Section 6.1 Conduct of Business. The Company shall conduct its business in the ordinary course. ".repeat(20);
const SHA = "SHAREHOLDERS' AGREEMENT\n\nThe shareholders agree on board seats and transfer restrictions. ".repeat(5);
const POST_CLOSING = ("POST-CLOSING INTEGRATION UNDERTAKINGS\n\nAfter completion the buyer will integrate payroll, IT systems "
  + "and the finance function of the acquired business. ").repeat(4);
const LEAKS = ["trace_id", "langfuse", "mlflow", "served_by", "summary_raw", "zai-org", "glm-", "gemini", "groq", "cerebras", "mistral"];

const TAGLINE = "The only self-improving due diligence associate you actually need.";
const MATTER = live ? "Phase 5 live walkthrough (contract_55)" : "Project Falcon";
const OVERRULE_REASON = "Market terms for a public target";
const FLAG_TEXT = "Check the carve-outs against the disclosure schedule";
const TRIAGE_NOTE = "Raise with the client before the signing call";
const QUESTION = "Please provide the board minutes approving the termination fee terms.";
const BLOCKED = "We will want a specific indemnity for this.";
// Passive captures that must never appear: autocapture, replay, heatmaps, errors, surveys.
const PASSIVE = /^(\$autocapture|\$snapshot|\$exception|\$\$heatmap|\$heatmaps_data|\$rageclick|\$dead_click|\$copy_autocapture|\$web_vitals|survey )/;

async function shot(page: Page, name: string, fullPage = true) {
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `${live ? "live" : "fake"}-${name}.png`), fullPage });
}

function file(name: string, text: string) {
  return { name, mimeType: "text/plain", buffer: Buffer.from(text) };
}

test("associate journey: intake to requisitions", async ({ page }) => {
  const sink = await installPostHogSink(page, LEAKS);
  // posthog-js flushes its queue by sendBeacon on unload, which the sink can't intercept, so wait
  // for queued events to arrive before any full reload or navigation.
  const sent = (...names: string[]) => expect.poll(() => names.filter((n) => !sink.events.some((e) => e.event === n)),
    { timeout: 20_000 }).toEqual([]);
  for (const s of [MATTER, "merger.txt", "sha.txt", "post_closing.txt", "contract_55", FEE, OVERRULE_REASON, FLAG_TEXT, TRIAGE_NOTE,
                   QUESTION, BLOCKED, "SHAREHOLDERS' AGREEMENT", "POST-CLOSING INTEGRATION"]) sink.sentinels.add(s);

  // 1. Home: tagline, then a new deal with a deal profile.
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(TAGLINE);
  const preview = page.getByRole("tablist", { name: "Product preview" });
  await preview.getByRole("tab", { name: "Report" }).click();
  await expect(page.getByRole("img", { name: /Report screen from the sample run/ })).toBeVisible();
  await shot(page, "01-home");
  await page.getByLabel("Deal name").fill(MATTER);
  await page.getByLabel("Deal jurisdiction").selectOption(live ? "US" : "IN");
  await page.getByText("Deal profile", { exact: false }).first().click();
  if (!live) await page.getByLabel("Foreign investment (FDI/FEMA)").check();
  if (live) await page.getByLabel("Listed target").check();
  await page.getByRole("button", { name: "Create deal" }).click();
  await expect(page).toHaveURL(/\/matters\?id=[0-9a-f]{32}/);
  const matterId = new URL(page.url()).searchParams.get("id")!;

  // 2. Data room: three documents, one each of analysed, diligence-only and excluded.
  const agreement = live
    ? { name: "contract_55.txt", mimeType: "text/plain", buffer: readFileSync(process.env.LIVE_CONTRACT!) }
    : file("merger.txt", MERGER);
  await page.locator('input[type="file"]').setInputFiles([agreement, file("sha.txt", SHA), file("post_closing.txt", POST_CLOSING)]);
  await page.getByLabel(live ? /^Public/ : /^Private data room/).check();
  await page.getByRole("button", { name: "Upload" }).click();
  await expect(page.getByText("Added", { exact: true })).toHaveCount(3);
  const rows = page.getByRole("table", { name: "Documents in this deal" }).getByRole("row");
  await expect(rows.filter({ hasText: agreement.name })).toContainText("Agreement analysis");
  await expect(rows.filter({ hasText: "sha.txt" })).toContainText("Diligence document");
  await expect(rows.filter({ hasText: "post_closing.txt" })).toContainText("Excluded");
  await shot(page, "02-documents");

  // 3. Data-room index by domain.
  await page.getByRole("tab", { name: "Data-room index" }).click();
  const shaItem = page.locator("li").filter({ hasText: "Existing shareholders' agreements" });
  await expect(shaItem).toContainText("Received");
  if (!live) await expect(page.locator("li").filter({ hasText: "FC-GPR and FC-TRS filings" })).toContainText("Missing");
  await shot(page, "03-index");

  // 4. Analysis with progress, then the report.
  await page.getByRole("tab", { name: "Analysis" }).click();
  await page.getByRole("button", { name: "Run analysis" }).click();
  await expect(page.getByRole("progressbar")).toBeVisible();
  if (live) await shot(page, "04-progress");
  await expect(page.getByRole("link", { name: "Open the report" })).toBeVisible();
  await shot(page, "04-analysis-done");
  await page.getByRole("link", { name: "Open the report" }).click();
  await expect(page).toHaveURL(/\/reports\?id=[0-9a-f]{32}/);
  const reportId = new URL(page.url()).searchParams.get("id")!;

  // 5. Six sections; every summary citation scrolls to its target.
  for (const title of ["Scope & Documents Reviewed", "Executive Summary", "Priority Issues Matrix", "Module Breakdowns",
                       "Missing Documents Schedule", "Assumptions & Limitations"]) {
    await expect(page.getByRole("heading", { level: 2, name: new RegExp(title.replace("&", "&")) })).toBeVisible();
  }
  const cites = page.locator("#summary a[href^='#']");
  const count = await cites.count();
  expect(count).toBeGreaterThan(0);
  for (let i = 0; i < count; i++) {
    const target = (await cites.nth(i).getAttribute("href"))!;
    await expect(page.locator(target)).toHaveCount(1);
  }
  await cites.first().click();
  await expect(page.locator((await cites.first().getAttribute("href"))!)).toBeInViewport();
  await shot(page, "05-report");
  const contents = page.getByRole("navigation", { name: "Report sections" });
  await expect(contents.locator("[aria-current]")).not.toHaveText(/Scope/);
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(contents.locator("[aria-current]")).toHaveText(/Scope & Documents Reviewed/);
  await shot(page, "05-report-top", false);
  if (SHOTS) await page.locator("#modules article").first().screenshot({ path: path.join(SHOTS, `${live ? "live" : "fake"}-05-module.png`) });

  // 6. View a quote in its source.
  await page.getByRole("button", { name: "View in source" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator("mark")).toBeVisible();
  if (!live) await expect(dialog.locator("mark")).toHaveText(FEE);
  await shot(page, "06-source");
  await dialog.getByRole("button", { name: "Close" }).click();

  // 7. Reviewer actions: Verify, Flag, then Overrule (which needs a value and a reason).
  const modules = page.locator("#modules article");
  await modules.nth(0).getByRole("button", { name: "Verify" }).click();
  await expect(modules.nth(0)).toContainText("Verified by reviewer");
  await modules.nth(1).getByRole("button", { name: "Flag" }).click();
  await page.getByRole("dialog").getByLabel("What should the expert look at? (optional)").fill(FLAG_TEXT);
  await page.getByRole("dialog").getByRole("button", { name: "Flag" }).click();
  await expect(modules.nth(1)).toContainText("Flagged for expert review");
  await modules.nth(2).getByRole("button", { name: "Overrule" }).click();
  const overrule = page.getByRole("dialog");
  await expect(overrule.getByRole("button", { name: "Record overrule" })).toBeDisabled();
  await overrule.getByLabel("Corrected value (required)").fill("Green");
  await overrule.getByLabel("Reason (required)").fill(OVERRULE_REASON);
  await overrule.getByRole("button", { name: "Record overrule" }).click();
  await expect(modules.nth(2)).toContainText("Overruled by reviewer");
  await expect(modules.nth(2)).toContainText(OVERRULE_REASON);

  // 8. Triage: a protection on the first module shows in the matrix and survives a reload.
  const first = modules.first();
  const firstId = (await first.getAttribute("id"))!.replace("finding-", "");
  await first.getByLabel("Protection").selectOption("specific_indemnity");
  await first.getByLabel("Include in the disclosure letter").check();
  await first.getByLabel("Triage note (internal)").fill(TRIAGE_NOTE);
  await first.getByRole("button", { name: "Save triage" }).click();
  await expect(page.locator(`#matrix-${firstId}`)).toContainText("Specific indemnity");
  await sent("matter_created", "document_uploaded", "analysis_started", "analysis_finished", "report_viewed", "finding_reviewed");
  await page.reload();
  await expect(page.locator(`#matrix-${firstId}`)).toContainText("Specific indemnity");
  await expect(page.getByText("Recommendations by protection")).toBeVisible();
  await shot(page, "07-triaged");

  // 9. Red-flag format: only Red findings and deal breakers keep a module.
  // The radio's state comes from the fetched report, so it marks the refetch as rendered.
  await page.getByRole("radio", { name: "Red-flag report" }).click();
  await expect(page.getByRole("radio", { name: "Red-flag report" })).toHaveAttribute("aria-checked", "true");
  const flagged = page.locator("#modules article");
  const redRows = await page.locator("#matrix tbody tr").filter({ hasText: /Red/ }).count();
  await expect(flagged).toHaveCount(redRows);
  for (let i = 0; i < redRows; i++) await expect(flagged.nth(i)).toContainText("Red");
  if (!live) expect(redRows).toBe(1);
  await shot(page, "08-red-flag");
  await page.getByRole("radio", { name: "Full report" }).click();
  await expect(page.getByRole("radio", { name: "Full report" })).toHaveAttribute("aria-checked", "true");
  await expect(page.locator("#modules article")).toHaveCount(6);
  const [print] = await Promise.all([page.waitForEvent("popup"), page.getByRole("link", { name: "Print / PDF" }).click()]);
  await print.close();

  // 10. Raise a requisition from a finding: the guard blocks the buyer's assessment.
  await page.locator("#modules article").first().getByRole("button", { name: "Raise requisition" }).click();
  const raise = page.getByRole("dialog");
  await raise.getByLabel("Request").fill(BLOCKED);
  await raise.getByRole("button", { name: "Add to requisitions" }).click();
  await expect(raise.getByRole("alert")).toContainText("protection");
  await raise.getByLabel("Request").fill(QUESTION);
  await raise.getByRole("button", { name: "Add to requisitions" }).click();
  await expect(page.locator("#modules article").first()).toContainText("Requisition added to the list");

  // 11. The printable report.
  const html = await page.request.get(`${API}/reports/${reportId}/html`);
  expect(html.ok()).toBeTruthy();
  expect(await html.text()).toContain("Recommendations by protection");

  // 12. Requisitions: generate, update a status, export.
  await sent("report_printed");
  await page.goto(`/matters?id=${matterId}&tab=requisitions`);
  await page.getByRole("button", { name: "Generate from checklist" }).click();
  await expect(page.getByRole("status").filter({ hasText: "new" })).toBeVisible();
  await expect(page.getByText(QUESTION)).toBeVisible();
  const status = page.getByLabel("Status of request 1", { exact: true });
  await status.selectOption("sent");
  await expect(status).toHaveValue("sent");
  await sent("requisitions_generated");
  await page.reload();
  await expect(page.getByLabel("Status of request 1", { exact: true })).toHaveValue("sent");
  await shot(page, "09-requisitions");
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("link", { name: "Export CSV" }).click()]);
  const csv = readFileSync((await download.path())!, "utf8");
  expect(csv.split("\n")[0].trim()).toBe("No.,Domain,Workstream,Request,Reference,Priority,Status");
  expect(csv).toContain(QUESTION);
  const [list] = await Promise.all([page.waitForEvent("popup"), page.getByRole("link", { name: "Printable list" }).click()]);
  await list.close();
  expect(csv).not.toMatch(/\b(Red|Amber|Green)\b/);
  expect(csv).not.toContain("indemnity");

  // 12b. Request from Target: email, message and call checklist from the open requests only.
  await page.getByLabel("Internal note", { exact: true }).first().fill("internal-only note for the e2e check");
  await page.getByLabel("Internal note", { exact: true }).first().blur();
  await page.getByRole("button", { name: "Request from Target" }).click();
  const drawer = page.getByRole("dialog", { name: "Request from Target" });
  await expect(drawer).toBeVisible();
  await drawer.getByRole("button", { name: "All open" }).click();
  const emailPreview = drawer.getByLabel("Email preview");
  await expect(emailPreview).toContainText("Due diligence requests");
  await expect(emailPreview).toContainText("board minutes approving the termination fee terms");
  await expect(emailPreview).not.toContainText("internal-only note");
  expect(await emailPreview.textContent()).not.toMatch(/\b(Red|Amber|Green)\b/);
  await expect(drawer.getByRole("button", { name: "Copy email" })).toBeVisible();
  await expect(drawer.getByText("Sandbox: copy or open in your mail app")).toBeVisible();
  await drawer.getByRole("tab", { name: "Message" }).click();
  await expect(drawer.getByLabel("Message preview")).toContainText("Diligence follow-up");
  await drawer.getByRole("tab", { name: "Call checklist" }).click();
  await drawer.getByLabel("Discussed request 1", { exact: true }).check();
  await expect(drawer.getByLabel("Discussed request 1", { exact: true })).toBeChecked();
  await shot(page, "09b-outreach");
  await drawer.getByRole("button", { name: "Close" }).click();
  await expect(drawer).toBeHidden();

  // 12c. Deal memory: this deal's own decisions are never shown back to it.
  await page.getByRole("tab", { name: "Memory" }).click();
  await expect(page.getByText("No precedents from other deals yet")).toBeVisible();

  // 13. Nothing internal in what the browser received.
  const pages = [await page.request.get(`${API}/reports/${reportId}`), await page.request.get(`${API}/matters/${matterId}`)];
  const body = ((await Promise.all(pages.map((r) => r.text()))).join("") + (await page.content())).toLowerCase();
  for (const leak of LEAKS) expect(body, leak).not.toContain(leak);

  // Analytics: every product event arrived, each made only of IDs, counts, enums and durations.
  // The report's own text (summary, rationale, quotes, filenames) joins the sentinels.
  const report = await pages[0].json();
  const texts = [report.matter_name, ...report.executive_summary.map((s: { text: string }) => s.text),
    ...report.modules.flatMap((m: { rationale: string; recommended_action: string; facts: { quote: string; statement: string }[] }) =>
      [m.rationale, m.recommended_action, ...m.facts.flatMap((f) => [f.quote, f.statement])]),
    ...report.documents_reviewed.map((d: { filename: string }) => d.filename)];
  for (const t of texts) if (typeof t === "string" && t.length >= 12) sink.sentinels.add(t);
  await expect.poll(() => new Set(sink.events.map((e) => e.event)), { timeout: 30_000 })
    .toEqual(new Set([...Object.keys(EVENTS), "$pageview"]));
  expect(sink.problems).toEqual([]);
  expect(rescan(sink)).toEqual([]);
  expect(sink.events.filter((e) => PASSIVE.test(e.event))).toEqual([]);
  expect(sink.requests.filter((r) => /recorder|surveys|toolbar|\/flags|\/decide|array\/.+\.js/.test(r.url))).toEqual([]);
  const uploads = sink.events.filter((e) => e.event === "document_uploaded").map((e) => e.properties.doc_type).sort();
  if (!live) expect(uploads).toEqual(["merger_agreement", "post_closing_document", "shareholders_agreement"]);
  if (posthogLive) expect(sink.forwarded.length > 0 && sink.forwarded.every((s) => s >= 200 && s < 300), String(sink.forwarded)).toBe(true);
  if (SHOTS) writeFileSync(path.join(SHOTS, `${live ? "live" : "fake"}-posthog-events.json`), JSON.stringify(sink.events, null, 2));

  // 14. Close the deal.
  await page.getByRole("tab", { name: "Documents" }).click();
  await page.getByRole("button", { name: "Close deal" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Close deal" }).click();
  await expect(page.getByText("This deal is closed")).toBeVisible();
  await shot(page, "10-closed");

  // 15. Closed deals stay browsable under Past / closed.
  await page.goto("/");
  await page.getByRole("radio", { name: /Past \/ closed/ }).click();
  await expect(page.getByRole("link", { name: new RegExp(MATTER) })).toBeVisible();
  await page.getByRole("radio", { name: /Active/ }).click();
  await expect(page.getByRole("link", { name: new RegExp(MATTER) })).toHaveCount(0);
});

test("keyboard: tabs, dialogs and Escape", async ({ page }) => {
  test.skip(live, "covered by the offline run");
  await page.goto("/");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.getByLabel("Deal name").fill("Keyboard check");
  await page.getByLabel("Deal name").press("Enter");
  await expect(page).toHaveURL(/\/matters\?id=/);
  await page.getByRole("button", { name: "Close deal" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toBeHidden();
  await page.getByRole("tab", { name: "Deal profile" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByLabel("Look-back (years)")).toBeVisible();
});
