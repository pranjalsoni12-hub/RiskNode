import posthog from "posthog-js";
import { beforeSend } from "@/lib/analytics/schema";

// Product analytics only. PostHog never sees the AI stack (traces, providers, models stay on the
// backend) and never sees matter content: every passive capture is off and `before_send` rebuilds
// each event from the allowlist in src/lib/analytics/schema.ts.
const key = process.env.NEXT_PUBLIC_POSTHOG_KEY;

if (key) {
  posthog.init(key, {
    api_host: process.env.NEXT_PUBLIC_POSTHOG_HOST || "https://us.i.posthog.com",
    capture_pageview: "history_change",
    capture_pageleave: false,
    autocapture: false,
    rageclick: false,
    capture_dead_clicks: false,
    capture_heatmaps: false,
    enable_heatmaps: false,
    capture_exceptions: false,
    capture_performance: false,
    disable_session_recording: true,
    disable_surveys: true,
    disable_product_tours: true,
    disable_conversations: true,
    disable_web_experiments: true,
    advanced_disable_flags: true,
    advanced_disable_feature_flags: true,
    disable_external_dependency_loading: true,
    save_referrer: false,
    save_campaign_params: false,
    mask_all_text: true,
    mask_all_element_attributes: true,
    person_profiles: "identified_only",
    persistence: "localStorage",
    respect_dnt: true,
    before_send: (event) => beforeSend(event),
  });
  window.__risknodeCapture = (event, props) => posthog.capture(event, props);
}
