import type { NextConfig } from "next";

// The browser only ever talks to /api on this origin; the FastAPI address stays server-side.
const API_URL = process.env.RISKNODE_API_URL ?? "http://localhost:8000";

const nextConfig: NextConfig = {
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/:path*` }];
  },
  experimental: {
    // Uploads are indexed before the API answers; a large PDF can take minutes.
    proxyTimeout: 600_000,
    // Proxied bodies are cut at 10 MB by default, which stalls the API on a truncated upload.
    // The API accepts 25 MB; allow that plus the multipart envelope.
    middlewareClientMaxBodySize: "26mb",
  },
  poweredByHeader: false,
  // Another lockfile further up the tree would otherwise be taken as the workspace root.
  outputFileTracingRoot: process.cwd(),
};

export default nextConfig;
