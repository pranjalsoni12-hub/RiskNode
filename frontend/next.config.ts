import type { NextConfig } from "next";

// Cloudflare Pages builds set CF_PAGES. Without the API URL the site would call localhost:8000.
if (process.env.CF_PAGES && !process.env.NEXT_PUBLIC_API_URL) {
  throw new Error("Set NEXT_PUBLIC_API_URL to the Cloud Run URL in the Cloudflare Pages build settings.");
}

const nextConfig: NextConfig = {
  // A static site in out/ for Cloudflare Pages. There is no Node server, so the browser calls the
  // API directly at NEXT_PUBLIC_API_URL and the API's CORS list (FRONTEND_URL) admits this origin.
  // Matters and reports are one page each that read ?id= in the browser (src/lib/routes.ts).
  output: "export",
  // No image optimizer without a server; images are served as they are in public/.
  images: { unoptimized: true },
  // Another lockfile further up the tree would otherwise be taken as the workspace root.
  outputFileTracingRoot: process.cwd(),
};

export default nextConfig;
