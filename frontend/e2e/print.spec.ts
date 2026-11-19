import path from "node:path";
import { expect, test } from "@playwright/test";

// Browser printing (Cmd+P) of the interactive report: screen chrome hidden, nothing clipped, every
// Missing Documents domain expanded. Offline against the fake API; PRINT_PDF_DIR also saves PDFs.
test.skip(Boolean(process.env.LIVE), "covered by the offline run");

const API = "http://127.0.0.1:8001";
const FEE = "The Company shall pay Parent a termination fee of $10,000,000 if this Agreement is terminated";
const SPA = "SHARE PURCHASE AGREEMENT\n\nbetween the Sellers and the Purchaser.\n\n"
  + `Section 7.5 Termination Fee. ${FEE} pursuant to Section 7.4(b).\n\n`
  + "Except as set forth in Section 3.4(a) of the Company Disclosure Letter, the Company has no liabilities.\n\n"
  + "Section 5.1 Conduct of Business. The Sellers shall procure the ordinary course of business. ".repeat(20);
const TITLE = "Falcon: Acquisition of NexaPay Technologies Pvt. Ltd. (print check)";

test("the report prints without chrome, clipping or collapsed sections", async ({ page, request }) => {
  const matter = await (await request.post(`${API}/matters`, { data: { name: TITLE, jurisdiction: "IN" } })).json();
  const upload = await request.post(`${API}/matters/${matter.id}/documents`, {
    multipart: { data_class: "private", file: { name: "spa.txt", mimeType: "text/plain", buffer: Buffer.from(SPA) } },
  });
  expect(upload.ok()).toBeTruthy();
  const job = await (await request.post(`${API}/matters/${matter.id}/analyses`)).json();
  let reportId: string | null = null;
  await expect.poll(async () => {
    reportId = (await (await request.get(`${API}/analyses/${job.id}`)).json()).report_id;
    return reportId;
  }, { timeout: 30_000 }).toBeTruthy();

  await page.goto(`/reports?id=${reportId}`);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(TITLE);
  await page.emulateMedia({ media: "print" });
  await page.evaluate(() => window.dispatchEvent(new Event("beforeprint")));

  for (const hidden of [page.getByRole("navigation", { name: "Report sections" }), page.getByRole("radiogroup", { name: "Report format" }),
    page.getByRole("link", { name: "Print / PDF" }), page.getByRole("banner"), page.getByLabel(/^Reviewer actions for F/).first(),
    page.getByRole("button", { name: "View in source" }).first()]) {
    await expect(hidden).toBeHidden();
  }
  await expect(page.getByRole("heading", { level: 1 })).toBeInViewport();
  const closed = await page.locator("#missing-documents details:not([open])").count();
  expect(closed).toBe(0);
  const overflow = await page.evaluate(() => Array.from(document.querySelectorAll("table"))
    .filter((t) => t.scrollWidth > (t.parentElement?.clientWidth ?? 0) + 1)
    .map((t) => `${t.querySelector("caption, th")?.textContent}: ${t.scrollWidth} > ${t.parentElement?.clientWidth}`));
  expect(overflow).toEqual([]);

  if (process.env.PRINT_PDF_DIR) {
    await page.pdf({ path: path.join(process.env.PRINT_PDF_DIR, "report-full.pdf"), format: "A4", printBackground: true });
  }
  await page.evaluate(() => window.dispatchEvent(new Event("afterprint")));
  await page.emulateMedia({ media: "screen" });
  await expect(page.locator("#missing-documents details:not([open])").first()).toBeAttached();
});
