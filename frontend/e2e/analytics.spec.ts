import { expect, test } from "@playwright/test";
import { allowedProps, beforeSend, sanitizeUrl } from "../src/lib/analytics/schema";
import { inspect } from "./posthog";

// The zero-leak guard on hostile input, without a browser.
const ID = "0123456789abcdef0123456789abcdef";
const base = { token: "phc_test", distinct_id: "anon-1", $lib: "web", $session_id: "s1" };

function send(event: string, properties: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  return beforeSend({ uuid: "u1", event, properties: { ...base, ...properties }, ...extra });
}

test("custom events keep only allowlisted, valid properties", () => {
  const out = send("document_uploaded", {
    matter_id: ID, document_id: ID, data_class: "private", doc_type: "merger_agreement", scope: "in_scope", duration_ms: 1200,
    filename: "Project Falcon SPA.pdf", quote: "The Company shall pay Parent a termination fee", matter_name: "Project Falcon",
  })!;
  expect(out.properties).toEqual({
    ...base, matter_id: ID, document_id: ID, data_class: "private", doc_type: "merger_agreement", scope: "in_scope", duration_ms: 1200,
  });
  expect(inspect(out)).toEqual([]);
});

test("values outside their kind are removed", () => {
  const out = send("finding_reviewed", {
    matter_id: "Project Falcon", finding_id: ID, action: "overrule", rating: "Crimson", protection: "specific_indemnity",
  })!;
  expect(out.properties).toEqual({ ...base, finding_id: ID, action: "overrule", protection: "specific_indemnity" });
  const counts = send("requisitions_generated", { matter_id: ID, created: -1, received: 1.5, unchanged: "3", total: 4, duration_ms: 9e12 })!;
  expect(counts.properties).toEqual({ ...base, matter_id: ID, total: 4 });
});

test("unknown events are dropped", () => {
  expect(send("note_saved", { note: "Raise with the client" })).toBeNull();
  expect(send("$autocapture", { $el_text: "Project Falcon" })).toBeNull();
  expect(send("$exception", { $exception_message: "contract_55.txt failed" })).toBeNull();
  expect(beforeSend(null)).toBeNull();
});

test("pageviews keep ID routes only and lose referrers and person properties", () => {
  const out = send("$pageview", {
    $current_url: "http://localhost:3000/matters?id=0123456789abcdef0123456789abcdef&tab=documents#finding-x",
    $pathname: "/matters", $referrer: "https://mail.example.com/?q=Project+Falcon",
    $referring_domain: "mail.example.com", title: "Project Falcon", $raw_user_agent: "Mozilla/5.0",
    $initial_person_info: { r: "https://mail.example.com", u: "http://localhost:3000/?name=Falcon" },
  }, { $set: { name: "Falcon" }, $set_once: { $initial_current_url: "http://localhost:3000/?name=Falcon" } })!;
  expect(out.properties).toEqual({
    ...base, $current_url: `http://localhost:3000/matters/${ID}`, $pathname: "/matters",
  });
  expect("$set" in out || "$set_once" in out).toBe(false);
  expect(inspect(out)).toEqual([]);
});

test("URLs are reduced to known ID routes", () => {
  expect(sanitizeUrl(`http://localhost:3000/reports?id=${ID}&format=red_flag`)).toBe(`http://localhost:3000/reports/${ID}`);
  expect(sanitizeUrl(`http://localhost:3000/matters/?tab=documents&id=${ID}`)).toBe(`http://localhost:3000/matters/${ID}`);
  expect(sanitizeUrl("http://localhost:3000/matters?id=project-falcon&tab=documents")).toBe("http://localhost:3000/matters");
  expect(sanitizeUrl(`http://localhost:3000/?id=${ID}`)).toBe("http://localhost:3000/");
  expect(sanitizeUrl(`http://localhost:3000/reports/${ID}?format=red_flag`)).toBe(`http://localhost:3000/reports/${ID}`);
  expect(sanitizeUrl("http://localhost:3000/matters/project-falcon")).toBe("http://localhost:3000/other");
  expect(sanitizeUrl("http://localhost:3000/")).toBe("http://localhost:3000/");
  expect(sanitizeUrl("not a url")).toBeNull();
});

test("track's own check rejects the same inputs", () => {
  const { kept, rejected } = allowedProps("report_printed", { report_id: ID, format: "full", matter_name: "Project Falcon" });
  expect(kept).toEqual({ report_id: ID, format: "full" });
  expect(rejected).toEqual(["matter_name"]);
});
