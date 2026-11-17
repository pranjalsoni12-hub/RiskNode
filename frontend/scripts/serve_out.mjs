// Serve the static export (out/) the way Cloudflare Pages does: /matters -> matters.html,
// /dir/ -> dir/index.html, anything else -> 404.html. For PROD=1 e2e runs only.
//   node scripts/serve_out.mjs 3100
import { createReadStream, existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, resolve, sep } from "node:path";

const ROOT = resolve("out");
const PORT = Number(process.argv[2] ?? 3100);
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
  ".txt": "text/plain; charset=utf-8", ".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml",
  ".woff2": "font/woff2",
};

function file(pathname) {
  const path = resolve(ROOT, `.${decodeURIComponent(pathname)}`);
  if (path !== ROOT && !path.startsWith(ROOT + sep)) return null;
  for (const candidate of [path, `${path}.html`, join(path, "index.html")]) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return candidate;
  }
  return null;
}

createServer((req, res) => {
  let found = null;
  try {
    found = file(new URL(req.url ?? "/", "http://localhost").pathname);
  } catch {
    // a malformed path is a 404
  }
  const path = found ?? join(ROOT, "404.html");
  res.writeHead(found ? 200 : 404, { "Content-Type": TYPES[extname(path)] ?? "application/octet-stream" });
  createReadStream(path).pipe(res);
}).listen(PORT, "127.0.0.1", () => console.log(`serving ${ROOT} on http://127.0.0.1:${PORT}`));
