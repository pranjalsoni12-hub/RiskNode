import { defineConfig } from "@playwright/test";

// Offline by default: the fake API (backend/evals/fake_server.py) on :8001, called by a dev server's
// pages on :3100. LIVE=1 drives an already-running stack instead (real API on :8000, `npm run dev` on :3000).
const live = Boolean(process.env.LIVE);
const baseURL = live ? "http://localhost:3000" : "http://127.0.0.1:3100";

export default defineConfig({
  testDir: "e2e",
  timeout: live ? 15 * 60_000 : 120_000,
  expect: { timeout: live ? 10 * 60_000 : 15_000 },
  workers: 1,
  reporter: [["list"]],
  use: { baseURL, channel: "chrome", headless: true, viewport: { width: 1360, height: 900 }, acceptDownloads: true },
  webServer: live ? undefined : [
    {
      command: "../backend/.venv/bin/python -m evals.fake_server --port 8001",
      cwd: "../backend",
      // The browser calls the API cross-origin, as the static site does in production.
      env: { FRONTEND_URL: "http://127.0.0.1:3100" },
      url: "http://127.0.0.1:8001/matters",
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      // PROD=1 runs the static export (out/), where bundling differs from dev.
      command: process.env.PROD ? "npx next build && node scripts/serve_out.mjs 3100" : "npx next dev --port 3100",
      // Process env wins over .env.local: offline runs point analytics at a sink host the tests
      // answer themselves. POSTHOG_LIVE=1 keeps the real project from .env.local.
      env: {
        NEXT_PUBLIC_API_URL: "http://127.0.0.1:8001",
        ...(process.env.POSTHOG_LIVE ? {} : {
          NEXT_PUBLIC_POSTHOG_KEY: "phc_e2e_offline", NEXT_PUBLIC_POSTHOG_HOST: "https://e2e-posthog.invalid",
        }),
      },
      url: "http://127.0.0.1:3100",
      reuseExistingServer: false,
      timeout: process.env.PROD ? 400_000 : 180_000,
    },
  ],
});
