import { existsSync, readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import type { Page, Request } from "@playwright/test";
import { EVENTS, SYSTEM_EVENTS, SYSTEM_PROPS } from "../src/lib/analytics/schema";

// Intercepts every request the browser makes to PostHog, decodes it and checks it before it can
// leave. Offline (default) the sink answers locally; POSTHOG_LIVE=1 forwards a request to the
// real project only after it passes, and aborts it otherwise, so a leak never reaches PostHog.
export const posthogLive = Boolean(process.env.POSTHOG_LIVE);
const OFFLINE_HOST = "https://e2e-posthog.invalid";
// The live host is the one the dev server inlines from .env.local (only the host is read).
const liveHost = () => process.env.NEXT_PUBLIC_POSTHOG_HOST
  || (existsSync(".env.local") && readFileSync(".env.local", "utf8").match(/^NEXT_PUBLIC_POSTHOG_HOST=(.+)$/m)?.[1].trim())
  || "https://us.i.posthog.com";
export const POSTHOG_HOST = (posthogLive ? liveHost() : OFFLINE_HOST).replace(/\/$/, "");

const ROUTE = /^https?:\/\/[^/]+\/(?:matters\/[0-9a-f]{32}|reports\/[0-9a-f]{32})?$/;

export type Captured = { event: string; properties: Record<string, unknown>; [key: string]: unknown };

export interface Sink {
  requests: { url: string; body: string }[];
  events: Captured[];
  problems: string[];
  forwarded: number[];
  /** Strings that must never appear in anything sent; added as the walkthrough creates them. */
  sentinels: Set<string>;
}

function decode(request: Request): string {
  const buffer = request.postDataBuffer();
  if (!buffer?.length) return "";
  const compression = new URL(request.url()).searchParams.get("compression");
  const gzip = buffer[0] === 0x1f && buffer[1] === 0x8b;  // gzip-js bodies don't always say so in the URL
  if (compression === "gzip-js" || gzip) return gunzipSync(buffer).toString("utf8");
  const text = buffer.toString("utf8");
  if (compression === "base64" || text.startsWith("data=")) {
    const data = new URLSearchParams(text).get("data") ?? "";
    return Buffer.from(data, "base64").toString("utf8");
  }
  return text;
}

function eventsIn(body: string): Captured[] {
  if (!body.trim().startsWith("{") && !body.trim().startsWith("[")) return [];
  const parsed = JSON.parse(body);
  const list = Array.isArray(parsed) ? parsed : Array.isArray(parsed.batch) ? parsed.batch : parsed.event ? [parsed] : [];
  return list as Captured[];
}

/** Problems with one event against the allowlist, independent of the app's own guard. */
export function inspect(event: Captured): string[] {
  const problems: string[] = [];
  const custom = (EVENTS as Record<string, Record<string, unknown>>)[event.event];
  if (!custom && !SYSTEM_EVENTS.has(event.event)) problems.push(`event not allowlisted: ${event.event}`);
  for (const key of ["$set", "$set_once", "$unset"]) if (key in event) problems.push(`${event.event}: carries ${key}`);
  for (const [key, value] of Object.entries(event.properties ?? {})) {
    if (!(custom && key in custom) && !SYSTEM_PROPS.has(key)) problems.push(`${event.event}: property not allowlisted: ${key}`);
    if (typeof value === "object" && value !== null) problems.push(`${event.event}: nested value in ${key}`);
  }
  const url = event.properties?.$current_url;
  if (url !== undefined && (typeof url !== "string" || !ROUTE.test(url))) problems.push(`${event.event}: URL not an ID route: ${url}`);
  return problems;
}

/** Every recorded payload against every sentinel, including those learned after it was sent. */
export function rescan(sink: Sink): string[] {
  const problems: string[] = [];
  for (const { url, body } of sink.requests) {
    const haystack = `${url}\n${body}`.toLowerCase();
    for (const s of sink.sentinels) if (s && haystack.includes(s.toLowerCase())) problems.push(`matter data in payload: ${s.slice(0, 40)}`);
  }
  return problems;
}

export async function installPostHogSink(page: Page, leaks: string[]): Promise<Sink> {
  const sink: Sink = { requests: [], events: [], problems: [], forwarded: [], sentinels: new Set() };

  // Playwright marks itself as automation and posthog-js drops automated traffic. Present this
  // test browser as an ordinary one; the app's own bot filter is unchanged.
  await page.addInitScript(() => {
    const ua = navigator.userAgent.replace("HeadlessChrome", "Chrome");
    Object.defineProperty(Navigator.prototype, "webdriver", { get: () => false });
    Object.defineProperty(Navigator.prototype, "userAgent", { get: () => ua });
    Object.defineProperty(Navigator.prototype, "userAgentData", { get: () => undefined });
  });

  if (!posthogLive) {
    // Offline runs must never reach a real PostHog project.
    await page.route(/posthog\.com/, (route) => {
      sink.problems.push(`offline run tried to reach ${new URL(route.request().url()).host}`);
      return route.abort();
    });
  }

  await page.route(`${POSTHOG_HOST}/**`, async (route) => {
    const request = route.request();
    const body = decode(request);
    sink.requests.push({ url: request.url(), body });
    const haystack = `${request.url()}\n${body}`.toLowerCase();
    const problems: string[] = [];
    for (const term of leaks) if (haystack.includes(term)) problems.push(`backend term in payload: ${term}`);
    for (const s of sink.sentinels) if (s && haystack.includes(s.toLowerCase())) problems.push(`matter data in payload: ${s.slice(0, 40)}`);
    let events: Captured[] = [];
    try {
      events = eventsIn(body);
    } catch {
      problems.push(`undecodable payload to ${new URL(request.url()).pathname}`);
    }
    for (const e of events) problems.push(...inspect(e));
    sink.events.push(...events);
    sink.problems.push(...problems);

    if (problems.length) return route.abort();
    if (!posthogLive) return route.fulfill({ status: 200, contentType: "application/json", body: '{"status":1}' });
    const response = await route.fetch();
    sink.forwarded.push(response.status());
    return route.fulfill({ response });
  });
  return sink;
}
