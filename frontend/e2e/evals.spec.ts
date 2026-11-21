import path from "node:path";
import { expect, test } from "@playwright/test";

// The evaluation dashboard reads the static snapshot (public/evals-data/dashboard.json) and calls no API.
const SHOTS = process.env.SHOTS_DIR;
const LEAKS = ["trace_id", "langfuse", "mlflow", "served_by", "summary_raw", "zai-org", "glm-", "gemini", "groq", "cerebras", "mistral"];

test("the evaluations dashboard: runs, comparison, breakdown and case explorer", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Evaluations" }).click();
  await expect(page).toHaveURL(/\/evals$/);
  await expect(page.getByRole("heading", { level: 1, name: "How accurate is the review?" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Evaluations" })).toHaveAttribute("aria-current", "page");

  // Headline metrics follow the selected run; the newest run is selected first.
  const runs = page.getByRole("group", { name: "Evaluation run" });
  await expect(runs.getByRole("button", { name: /v3 · SPA only, k=4/ })).toHaveAttribute("aria-pressed", "true");
  const passing = page.getByTestId("cases-passing");
  await expect(passing).toContainText("11/24");
  await runs.getByRole("button", { name: /v1 · All docs, k=8/ }).click();
  await expect(passing).toContainText("12/24");

  // The comparison table has every run and the deltas between them.
  const table = page.getByRole("table", { name: /Mean score per metric/ });
  await expect(table.getByRole("columnheader", { name: "Δ v2−v1" })).toBeVisible();
  await expect(table.getByRole("row", { name: /Passages from the SPA/ })).toContainText("+43pp");
  await expect(page.getByRole("heading", { name: "Buy-side leniency is the next accuracy lever" })).toBeVisible();
  await expect(page.getByTestId("breakdown-buy")).toBeVisible();
  await expect(page.getByTestId("breakdown-deal_protection")).toBeVisible();

  // Failed only, then open a failing case: input, both outputs and the metric table.
  await page.getByRole("group", { name: "Show cases" }).getByRole("button", { name: "Failed only" }).click();
  const failed = page.locator('details[data-passed="false"]');
  await expect(failed).toHaveCount(12);
  await expect(page.locator('details[data-passed="true"]')).toHaveCount(0);
  const card = failed.first();
  await card.locator("summary").click();
  for (const heading of ["Input", "Actual output", "Expected output"]) await expect(card.getByRole("heading", { name: heading })).toBeVisible();
  const metrics = card.getByRole("table");
  for (const col of ["Status", "Metric", "Score", "Threshold", "Reason"]) await expect(metrics.getByRole("columnheader", { name: col })).toBeVisible();
  await expect(metrics.getByRole("rowheader", { name: "Legal Correctness" })).toBeVisible();
  await expect(metrics.getByRole("rowheader", { name: "rating_match" })).toBeVisible();

  // Strict mode gates Contextual Relevancy, which fails every case by construction.
  await page.getByRole("checkbox", { name: /Strict \(4\/4\)/ }).check();
  await expect(passing).toContainText("0/24");
  await expect(failed).toHaveCount(24);

  // The dimension filter narrows the list.
  await page.getByLabel("Dimension", { exact: true }).selectOption("deal_protection");
  await expect(page.getByText(/^\d+ of 24 cases$/)).toHaveText("4 of 24 cases");

  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, "evals.png"), fullPage: true });
  const text = (await page.locator("body").innerText()).toLowerCase();
  for (const term of LEAKS) expect(text, `page text mentions ${term}`).not.toContain(term);
});
