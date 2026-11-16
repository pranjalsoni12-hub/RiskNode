import { allowedProps, type EventName, type EventProps } from "./schema";

declare global {
  interface Window {
    /** Set by src/instrumentation-client.ts once PostHog is initialised. App code reaches PostHog
     *  only through it, so no component can call posthog-js directly around the allowlist. */
    __risknodeCapture?: (event: EventName, props: Record<string, unknown>) => void;
  }
}

/** The one way the app records product analytics. A no-op until PostHog is initialised, which
 *  happens only when NEXT_PUBLIC_POSTHOG_KEY is set. Properties are checked against the
 *  allowlist here and again in `before_send`. */
export function track<E extends EventName>(event: E, props: EventProps[E]): void {
  const capture = typeof window === "undefined" ? undefined : window.__risknodeCapture;
  if (!capture) return;
  const { kept, rejected } = allowedProps(event, props);
  if (rejected.length && process.env.NODE_ENV !== "production") {
    console.warn(`analytics: dropped ${rejected.join(", ")} from ${event}`);  // keys only, never values
  }
  capture(event, kept);
}

/** Milliseconds since `start` (a performance.now() reading), for duration properties. */
export function since(start: number): number {
  return Math.round(performance.now() - start);
}
