// The UI never exposes traces, observability tools or which provider served a finding
// (system.md rule 4). Scan what ships to the browser, and the generated API types, for them.
//   npm run build && node scripts/leak_scan.mjs   (scans out/, the static site that ships)
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const TERMS = ["trace_id", "langfuse", "mlflow", "served_by", "summary_raw", "checks_json", "zai-org", "glm-", "gemini",
  "groq", "cerebras", "mistral", "deploy.com", "admin_feedback_token"];
const roots = ["out", "src/lib/api/schema.d.ts", "src/lib/api/openapi.json"];
// posthog-js's own library code, which the app never calls: its OTLP log export copies a
// record's trace_id, and its LLM-analytics helper names $ai_trace_id. Only these exact code
// shapes are exempt, so a trace_id in app code or API data still fails the scan.
const LIBRARY = [/\b\w\.trace_id&&\(\w\.traceId=\w\.trace_id\)/g, /\$ai_trace_id/g];

function* files(path) {
  if (statSync(path).isDirectory()) for (const name of readdirSync(path)) yield* files(join(path, name));
  else yield path;
}

let scanned = 0;
const hits = [];
for (const root of roots) {
  for (const file of files(root)) {
    const text = LIBRARY.reduce((t, pattern) => t.replace(pattern, ""), readFileSync(file, "utf8")).toLowerCase();
    scanned += 1;
    for (const term of TERMS) if (text.includes(term)) hits.push(`${file}: ${term}`);
  }
}
console.log(`scanned ${scanned} files`);
if (hits.length) {
  console.log(hits.join("\n"));
  process.exit(1);
}
console.log("no internal terms found");
