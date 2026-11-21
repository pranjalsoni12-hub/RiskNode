# RiskNode System Architecture

RiskNode reviews M&A transaction documents during due diligence, produces a Tier 1 law firm
format report, chases missing documents by email, and improves its own extraction program
through STaR and GEPA behind a frozen promotion gate. Rules live in `system.md`; this document
describes how the system meets them.

## 1. System Overview

```
Next.js ──> FastAPI ──> matter analysis ──> report + findings ──> Postgres (Neon)
                │              │ OTLP                              │
                │              v                                   v
                │       Langfuse + MLflow <── scores ── Learn worker: evals → STaR
                │                                                  │
                │  risk_node_optimized.json <── save() ── Gate <── GEPA <── demos
                │       (hot-reloaded)
                └─> outreach drafts ──> human approval ──> Outreach worker ──> Postmark
                                                                  ^── inbound replies
```

| Process | Role |
|---|---|
| `frontend` | Next.js product UI: matters, reports, HIL actions, outreach approval |
| `api` | FastAPI: uploads, analysis jobs, reports, feedback, artifact hot reload |
| `worker-learn` | Evaluation matrix, STaR rationalization, GEPA, promotion gate |
| `worker-outreach` | Email dispatcher and inbound processing, so a long GEPA run can't delay email |
| `mlflow` | Optimization ledger and second trace sink |

Qdrant Cloud and Langfuse are hosted. The processes share one database: Neon Postgres when
`DATABASE_URL` is set (production, §17), otherwise one SQLite file in WAL mode (local
development, tests and evals). Production runs on Cloudflare, Google Cloud Run, Neon and Qdrant
Cloud (§17).

A review is a **matter**: one target company holding many uploaded documents, plus a **deal
profile** from scoping (deal type, side, stake, process, materiality, look-back, report format,
and flags such as listed target or foreign investment).

**Frontend (Phase 5).** Next.js 15 (App Router, TypeScript, Tailwind v4) in `frontend/`.
* UI copy uses M&A terms: a matter is shown as a **deal**, and the company under review as the
  **target company**. The API paths (`/matters`), tables, routes and analytics keys keep `matter`.
* A static export (`output: "export"`, `npm run build` → `frontend/out/`), with no Node server.
  The browser calls the API directly at `NEXT_PUBLIC_API_URL`, which is fixed at build time
  (default `http://localhost:8000`). The API's CORS list (`FRONTEND_URL`) admits the site's
  origin.
* Matters and reports are one page each, `/matters?id=<id>` and `/reports?id=<id>`, which read
  the ID in the browser (`src/lib/routes.ts`), so no route needs server rendering. Images are
  unoptimized, since there is no image server.
* Types come from the API: `npm run gen:api` exports the OpenAPI document (`app/openapi.py`,
  stub services) and runs `openapi-typescript` into `src/lib/api/schema.d.ts`.
* Analysis progress is polled every 2 s from `AnalysisOut.progress`.
* The associate journey: intake with the deal profile → data room (upload, data-room index by
  domain) → transaction-agreement analysis → report with Verify/Overrule/Flag and protection
  triage → requisitions (the final RFI/DDQ). The browser never sends `training_eligible`; that
  needs the admin token, which stays server-side.
* Checks: `npm run e2e` (Playwright on the installed Chrome against `evals/fake_server.py`;
  `LIVE=1` drives a running stack; `PROD=1` builds the export and serves `out/` with
  `scripts/serve_out.mjs`, which resolves paths as Cloudflare Pages does), `npm run check:leaks`
  (no internal terms in `out/` or the generated types) and `npm run check:contrast` (WCAG on the theme tokens).

**Product analytics (PostHog).** Langfuse and MLflow stay on the backend; PostHog sees neither the
AI stack nor matter content.
* `src/instrumentation-client.ts` initialises `posthog-js` only when `NEXT_PUBLIC_POSTHOG_KEY` is
  set. Off: autocapture, session recording, heatmaps, dead and rage clicks, exceptions, web
  vitals, surveys, product tours, web experiments, feature flags and remote config, external
  scripts, referrer and campaign capture. No `identify`; anonymous `localStorage` persistence;
  Do Not Track respected. Pageviews are captured on history changes.
* `track(event, props)` (`src/lib/analytics`) is the only entry point. Its allowlist
  (`schema.ts`) types each event's properties as IDs (32-hex), counts, enums or durations; the
  TypeScript types are derived from the same runtime spec.

  | Event | Properties |
  |---|---|
  | `matter_created` | matter_id, jurisdiction, deal_type, report_format |
  | `document_uploaded` | matter_id, document_id, data_class, doc_type, scope, duration_ms |
  | `analysis_started` / `analysis_finished` | matter_id, analysis_id, documents / status, dimensions done and total, duration_ms |
  | `report_viewed` | matter_id, report_id, format, findings, red, amber, green, missing_documents |
  | `finding_reviewed` | matter_id, finding_id, action (verify, flag, overrule, triage), rating, protection |
  | `report_printed` | report_id, format |
  | `requisitions_generated` / `requisitions_exported` | matter_id, created, received, unchanged, total, duration_ms / export_format, total |

* `before_send` is the last gate: it drops any event outside the allowlist (only `$pageview` is
  admitted from PostHog's own), rebuilds properties from the allowlist and a short list of
  PostHog system fields, reduces URLs to `/`, `/matters/<id>` or `/reports/<id>` (no query or
  fragment), and removes `$set`/`$set_once`, which carry the initial URL and referrer.
* The walkthrough intercepts every PostHog request, decodes it and fails on any non-allowlisted
  event or property, any matter text (name, filenames, quotes, rationale, summary, reviewer
  reasons) or any backend term. `POSTHOG_LIVE=1` forwards a payload to the real project only after
  it passes.
* PostHog still receives the client IP with each request. Turn on "Discard client IP data" in the
  PostHog project settings.

## 2. Product Scope Enforcement

* On upload, a deterministic classifier assigns a type. Post-closing documents and transition
  services agreements are marked `out_of_scope`, shown with a notice, and excluded.
* The target's **existing** shareholder and investor rights agreements are in scope as
  diligence documents: they count toward the checklist but are never indexed for the
  transaction-agreement analysis (`DILIGENCE_ONLY` in `ingestion/classify.py`). Drafting or
  negotiating the deal's new shareholders' agreement stays out of scope. The classifier can't
  tell an existing agreement from a draft for the deal, so every uploaded one is treated as
  existing.
* No routes, checklist items or report sections exist for post-closing work.

## 3. Ingestion and Dual-RAG (Qdrant Cloud)

Two collections, one hybrid query path.

* `reference_kb` (persistent): `Parsed_Markdown_Knowledge/`, the Khaitan transcripts and
  `RiskNode_Benchmark_GroundTruth.json`, de-duplicated by content hash. Each chunk carries
  `source`, `doc_type`, `jurisdiction` (IN / US / general) and `dimension_tags`. Ingestion is
  idempotent, so a suspended or deleted free-tier cluster is rebuilt with one command.
* `matter_chunks` (per matter, multitenant): one collection, every query filtered by
  `matter_id`, which is a tenant-optimized keyword index, with per-tenant HNSW graphs only
  (`m=0, payload_m=16`).
* **Analysis scope:** the six-dimension review searches only the matter's transaction
  agreements (`doc_type` merger, share or asset purchase agreement), by a `document_id` filter
  on the same collection (`reports.assemble.agreement_document_ids`). Ancillary contracts (an
  MSA, a facility agreement) stay indexed and feed the checklist and the gap engine, but are
  never quoted as transaction-agreement terms; they show as diligence documents. A matter with
  no recognised agreement falls back to every analysed document.
* **Cleanup:** closing or expiring a matter marks it closed in SQLite first, then deletes its
  points by filter. A startup sweep deletes the points of any matter that is not open (found
  with a facet over `matter_id`), so a failed delete never leaves vectors behind.
* **Privacy:** a `matter_chunks` payload is exactly `matter_id`, `document_id` and `chunk_id`,
  each an opaque ID. `check_payload` enforces this on every write, and `audit_no_text` scans
  the live collection. Text stays in SQLite (`documents.text`; `chunks` holds only character
  offsets), so contract wording is never stored in Qdrant Cloud.
* Every point has a dense vector (`BAAI/bge-small-en-v1.5`, 384 dimensions) and a `bm25` sparse
  vector with the IDF modifier. Each query prefetches both and fuses them server-side with
  weighted Reciprocal Rank Fusion (`k = 60`, each dense prefetch weighted 0.25 against BM25).
  * **Why these choices:** on the MAUD val split, dense retrieval alone is weak on contract
    language. Equal-weight RRF with `all-MiniLM-L6-v2` lost to BM25 alone (macro R@10 0.579 vs
    0.622). bge-small alone is no better than MiniLM (0.452 vs 0.451), but it fuses better:
    weighted RRF reaches 0.662, against 0.627 for MiniLM at the same weight.
  * The reference payload records the embedding models, so changing a model re-uploads every
    `reference_kb` point with new vectors.
* Chunking is small-to-big: small children are embedded, and the parent section (up to about
  900 words) is returned to the LLM. Children are 140 words with a 25-word overlap, capped at
  256 tokens (the original MiniLM limit, kept for precise retrieval; bge-small accepts 512).
  This corpus averages about 1.5 tokens per word, and any child still over 256 tokens is split
  further. The built corpus is 4,711 children from 831 parents (`backend/var/corpus/report.json`).
* Uploaded documents are chunked by character offset (`retrieval/chunk_document.py`): parents
  pack paragraphs up to 900 words and break at each ARTICLE heading; children use the same
  140/25 windows. Every retrieved passage is a verbatim slice of the upload, which quote
  verification and span recall rely on.
* **Queries:** each dimension has several sub-queries, one per clause family
  (`retrieval/queries.py`, from the dimension descriptions and the `keywords` in
  `build_eval_groundtruth.py`). All sub-queries' dense and BM25 prefetches are fused in one
  weighted RRF query. The single-retriever baselines use the same sub-queries, fused within one
  retriever.
* **Retrieval evaluation** (`evals/retrieval_recall.py`): each MAUD contract is indexed as a
  matter through the production path. A gold span counts as recalled at K when the top-K
  children cover at least min(50% of it, 250 characters). Developed on the val split; the
  exit check runs on the gate split against Qdrant Cloud.
  * **Gate result** (22 contracts, 10,373 chunks): macro R@10 is 0.603 for RRF, 0.597 for BM25
    and 0.497 for dense, so the exit check passes. The margin is far smaller than on val (+0.04)
    and within noise. RRF trails BM25 on interim covenants (0.38 vs 0.47) and ties it at R@20
    (0.72 vs 0.73). Retrieval quality, not fusion, is the open problem; Phase 3 should measure
    extraction against parent sections rather than assume more K helps.

Corpus fixes applied at ingestion: the Khaitan transcripts are ingested with timestamps
stripped (an earlier path bug left them out); the Howson book is extracted locally with PyMuPDF
(the other low-yield PDFs are image slides or simply short); `Create your free account_parsed.md`
and 8-K cover documents are excluded.

## 4. Multi-Hop Pipeline (DSPy)

* **Context engineering:** Write (SQLite memory), Select (RRF), Compress (facts replace raw
  text between hops), Isolate (one context per dimension, each with a token budget).
* **Dimensions:** Material Adverse Change, Indemnification & Baskets, Representations &
  Warranties, Conditions Precedent, Interim Covenants, Deal Protection.
* **Hop 1 `ExtractFacts`:** retrieved sections → bulleted facts, each with a verbatim quote and
  section reference, plus structured attributes aligned to MAUD questions.
* **Hop 2 `AssessRisk`:** facts + reference guidance (jurisdiction-filtered) → typed
  `RiskFinding`: Red/Amber/Green rating, rationale, citations, recommended diligence action,
  `clause_found`. Its `dimension` input is the name plus the dimension brief, so scope notes
  (D&O indemnity is not buyer indemnity; no post-closing indemnity is market for a public
  target) reach the rater as well as the extractor.
* **Client side:** `AssessRisk` and the summary take `client_side` from the deal profile (buy-side
  or sell-side). For a purchaser, MAE exclusions for counterparty loss or changes in law without
  a disproportionate-impact carve-back are never Green, and knowledge qualifiers are something
  to remove, never to add. `rag/side_guard.py` enforces the same rules in code after the model
  call: the MAC floor (Green to Amber, with a sentence naming the exclusions), dropping advice to
  add a knowledge qualifier, and answering a disproportionate-impact deal point "No" unless the
  retrieved text contains the words. Corrections are counted in the report's internal
  `checks_json` (`side_guards`).
* **Deal points in the report:** labels drop MAUD's answer-format suffixes (`-answer`,
  ` Answer (Y/`, `(Y/N)`); MAUD asks some points twice (Y/N and a dropdown) and the report shows
  one row per label, preferring the answer with options. The catalog and the prompts are
  unchanged.
* **Hop 3 `WriteExecutiveSummary`:** reads findings only, never raw documents, so it can't
  introduce new facts. Its digest gives each finding's rating, rationale, action and up to 8
  key-term statements (cited facts first). `CheckedSummary` wraps it with the same pattern as
  `StrictExtract`, using the summary check of section 6 as the reward.
* **Self-correction:** `StrictExtract` runs the pipeline at low temperature first and calls
  `dspy.Refine(N=3, threshold=1.0)` only when the deterministic reward fails (schema valid and
  every quote verifies). `dspy.Refine` forces `temperature=1.0` on every attempt, so it is
  never the first attempt.
  * The reward counts verified facts and valid answers over all items. An answer is valid
    when it names a catalogue question and only its listed options, with one option for
    single-choice questions.
  * A quote verifies when its normalized form is a substring of a packed passage (at least 20
    characters, no ellipses). It is stored as a verbatim slice with document offsets.
  * Whatever still fails after Refine is **dropped and counted** (`dropped_facts`,
    `dropped_answers`). Nothing unverified is stored.
* **Deal-point questions:** `rag/maud_questions.json` holds 91 MAUD questions with their
  options. It is built from the train split only (`python -m datasets.build_question_catalog`).
  `ExtractFacts` answers the questions for its dimension; Indemnification has none and extracts
  facts only.
* **Provider-aware packing** (`rag/context.py`). Before each hop-1 call the pipeline asks the
  engine for the serving provider's limits (`app/llm/budget.py`).
  * The context budget is 95% of the input budget minus the rendered prompt overhead
    (instructions, demos, questions), measured with the active adapter at 4 characters per
    token, the same estimate the engine enforces.
  * Retrieved children (top 60) are expanded to their parent when it fits and kept as the child
    otherwise. Gemini therefore packs about 25 parent sections, and Groq packs precise children
    within about 5,000 tokens.
  * Questions are batched so the answers fit the output allowance (60 tokens per question after
    a 1,200-token reserve), and are split further if the overhead would leave under 1,000 context
    tokens.
  * If a call cascades to a provider the prompt doesn't fit, the engine raises
    `ContextBudgetError(fits_tokens)`. DSPy wraps it as `LMRateLimitError`, so the pipeline finds
    it in the cause chain, re-packs to that budget and retries once.
* **GEPA tracking:** `RiskPipeline.forward` ends with `attach_instruction_stats`, so every
  prediction carries `instruction_tokens` for the length penalty (section 13).

## 5. LLM Provider Chain

Configured in `backend/app/llm/providers.yaml` and built in `backend/app/llm/`.

| Priority | Provider | Base URL | Default model | Throttle | Training on prompts |
|---|---|---|---|---|---|
| 1 | Deploy (pay-as-you-go) | `https://api.deploy.com/api/v1` | `zai-org/glm-5.3-flash` (low reasoning effort) | 5 requests/second | unverified (no DPA): public documents only |
| 2 | Google Gemini (AI Studio free tier) | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-3.5-flash` (pinned, see below) | 10 RPM, 250 RPD (conservative) | yes (free-tier terms) |
| 3 | Mistral | `https://api.mistral.ai/v1` | `open-mixtral-8x7b` | 1 request/second | no (opt-out verified 2026-11-04) |
| 4 | Cerebras | `https://api.cerebras.ai/v1` | `gpt-oss-120b` | 5 RPM | unknown |
| 5 | Groq | `https://api.groq.com/openai/v1` | `openai/gpt-oss-120b` | 30 RPM, 1K RPD | no (official docs) |

* **Gemini model:** the requested `gemini-1.5-flash` was shut down on 2025-09-29. Probed on
  2026-11-10 with a free-tier key: 2.5 Flash and Flash-Lite are closed to new users (404),
  `gemini-flash-latest` and `gemini-3.8-flash` were overloaded (503), and `gemini-3.5-flash`
  answered. It is pinned because GEPA must certify a fixed model, never a rolling alias. It is a
  reasoning model: it spends hidden tokens before answering, so token budgets must allow for them.
* **Gemini free-tier capacity (observed 2026-11-13):** 20 generate requests per day per model.
  One matter analysis needs at least 13 calls (6 extract, 6 assess, 1 summary, plus Refine
  retries), so the free tier supports about one analysis a day. It cannot support the val F1
  baseline (about 100 calls), and GEPA certification is impossible. The quota also reports the
  pinned `gemini-3.5-flash` as `gemini-3.6-flash`, so this ID is not a fixed model. Both block
  Gemini from being the certified model on the free tier.
* **Gemini terms:** free-tier ("Unpaid Services") prompts are used to improve Google products
  and may be read by human reviewers, so Gemini serves public documents only. The free tier may
  not serve users in the EEA, Switzerland or the UK; requests for matters from those regions
  must skip Gemini (enforced once matters carry an organisation region).
* **Mistral:** never route to Mistral "Labs" models, which train on inputs regardless of the
  account's opt-out.

* **Order** is the explicit `priority` list. Daily and monthly token caps are configured per
  provider and enforced, but don't reorder the chain.
* **`FallbackEngine`** implements DSPy 3.4's one-attempt engine contract
  (`complete(Request) -> Response`). It holds one OpenAI-compatible client per provider and is
  passed to `dspy.LM(engine=...)`, so `dspy.Refine`, adapters, caching and callbacks work
  unchanged. It doesn't use the deprecated custom `forward()` interface, which is scheduled
  for removal in DSPy 3.5.
* **Cascades on:** rate limit (429), timeout, transport failure, 5xx, billing or quota
  exhaustion, retired model, and context-window overflow.
* **Doesn't cascade on:** authentication errors (401) and invalid requests (400). Those raise,
  because they mean a broken key or a broken request and must be noticed rather than masked.
* **Shared throttling:** the API and both workers share one SQLite ledger (on Cloud Run, a file
  inside the instance, which is why the service runs at most one instance; §17). Each provider gets a
  minimum spacing between requests (Mistral 1 s, Cerebras 12 s), daily request limits, and
  daily and monthly token caps. A provider is skipped at 95% of a cap rather than waiting for
  a 429. A provider whose next slot is further away than `max_queue_wait_s` is skipped for
  that call.
* **Cooldowns:** a 429 sets a per-provider cooldown from `Retry-After` (default 60 s), so the
  chain stops calling an exhausted provider.
* **Budgets and per-minute tokens:** each provider has a prompt budget (`max_input_tokens`) and
  an output allowance that clamps each call's `max_tokens` (`max_output_tokens`).
  * Gemini: 32k in / 8k out. Mistral: 24k / 4k. Cerebras: 5k / 2.5k. Groq: 5k / 2.5k.
  * Groq also has `tpm: 8000`, a rolling 60-second window in `llm_token_window`. Each call is
    charged prompt + `max_tokens` and reserved in the same transaction as its request slot.
  * A call that doesn't fit waits for the window when the wait is within `max_queue_wait_s`
    (300 s for pinned LMs), and is skipped otherwise. 5,000 + 2,500 = 7,500 fits 95% of 8,000,
    so Groq takes one wide call per minute instead of returning 429s.
  * A prompt over a provider's budget skips that provider.
* **Region rule:** `build_lm(region=...)` drops providers whose `excluded_regions` include the
  matter's organisation region. Gemini's free tier excludes EEA, UK and CH.
* **Privacy router:** every LM is built for a data class. A `private` chain contains only
  providers with `trains_on_prompts: false`, and the engine re-checks this on every call. If no
  eligible provider is available, the call fails as rate-limited and the job retries later; it
  never falls through to an ineligible provider. This covers the pipeline, judges, STaR, GEPA
  and outreach. Today Mistral and Groq are eligible, so the private chain is Mistral then Groq.
  A provider becomes eligible only after its no-training terms are verified and recorded with a
  policy link and date in `providers.yaml`.
* **Provenance:** every call records which provider and model served it (`track_served_by`).
  Only findings served by the certified model (section 13) count for training data and gate
  comparisons. Others are labelled internally and stay visible to reviewers.

## 6. Tier 1 Due Diligence Report

| Section | Generated by |
|---|---|
| Scope & Documents Reviewed | Code, from matter data |
| Executive Summary | Hop 3. Each statement references a finding ID, and every Red finding appears |
| Priority Issues Matrix (Red-Amber-Green) | Code, not the LLM: built from findings, sorted by rating and dimension |
| Module breakdowns (the 6 dimensions) | Findings: key terms, verbatim quotes with section references, risk, recommended action |
| Missing Documents Schedule | Code-first gap detection (section 7, "Detect"), with status |
| Assumptions & Limitations | Fixed template, including "not legal advice", plus computed lines |

* **Summary check (`reports/summary_checks.py`, deterministic).** The summary is split into
  sentences, with abbreviations, section numbers and decimal amounts handled. It passes only
  when:
  * every sentence carries a `[F#]` tag that resolves to a finding of this analysis;
  * every Red finding is cited;
  * every figure in a sentence (money, percentages, durations, multiples, dates, section
    numbers) appears in the findings it cites. Figures are compared as normalized values, so
    `$76M` equals `$76,000,000` and "six-year" equals "6 years".

  When the check fails: `dspy.Refine(N=3)` runs with the check as the reward. Whatever still
  fails is dropped, and each Red finding left uncited gets a code-written line
  ("{Dimension} is rated Red: {action}."). The report counts removed sentences and marks
  generated ones. Phase 6's "summary-to-finding links" and "date and dollar regex" checks use
  this same module.
* **Gap statuses (Phase 4; Phase 7 adds the outreach statuses):**
  * `missing`
  * `expired`: an expiring class, such as a permit, with a stated expiry date in the past.
  * `omitted_from_public_filing`: referenced by a public document, or by one stating
    omission under Item 601(a)(5). These are never eligible for outreach.

  Detection draws on three sources:
  * schedules referenced as "Section 3.4 of the Company Disclosure Letter" or "Schedule 3.4";
  * attachments named by a capital letter or roman numeral ("Schedule C (Information Security
    Standards)", "Annexure II", "Appendix B", "Exhibit A"). One is present when any in-scope
    document, including the referencing one, has a heading line for it ("SCHEDULE C – …"). Each
    missing one becomes its own requisition; a public filing's are grouped into one omitted row;
  * `checklists/standard_dd.yaml` (v2, section 7), a DRAFT that needs qualified review before
    outreach uses it. Transaction agreements satisfy checklist items only by `doc_type`, never
    by title patterns, because their tables of contents name every topic;
  * expiry dates. An item is expired only when every document matching it has expired, so a
    current permit beside an old one is not a gap.

  Every gap carries its checklist domain (`category`, `category_name`, `workstream`), and the
  schedule is grouped by domain.
* **Snapshot.** The analysis job stores a `reports` row in the same transaction as the
  findings. It holds the checked sentences with finding IDs and the gaps as of that moment.
  The report lists only documents uploaded before it; reviewer actions (Verify, Overrule,
  Flag) and triage are read live.
* **Protection (triage).** A reviewer assigns each finding the instrument that addresses it,
  following the reference materials (Khaitan's recommendation buckets, Nilaya's remedy table):
  walk-away, condition precedent or subsequent, specific representation, specific indemnity,
  price adjustment, escrow, disclosure, or none (`reports/protection.py`, table
  `finding_triage`, `PUT /findings/{id}/triage`). Ratings stay Red/Amber/Green; the matrix shows
  the protection and the report adds "Recommendations by protection".
* **Formats.** `?format=full|red_flag|hybrid`, defaulting to the matter profile. Red-flag shows
  only Red findings and walk-aways (and the summary sentences about them); hybrid keeps every
  matrix row but gives Green findings no module. A line in Assumptions says which format it is.
* **Routes.** `GET /matters/{id}/report` and `GET /reports/{id}` return JSON (the frontend
  renders from it). `GET /reports/{id}/html` returns the server-rendered, print-ready page.

**Requisitions: the final RFI/DDQ (`reports/requisitions.py`).** Built in code; no LLM writes or
sends one.
* `POST /matters/{id}/requisitions/generate` reads live documents, profile and checklist. It asks
  for missing applicable items, `detect: manual` items not yet received, missing or partial
  referenced schedules, and current versions of expired items. Pre-signing deal papers and
  closing deliverables are not requested, nor are schedules omitted from a public filing. It is
  idempotent: it upserts by key, never reopens a closed request, and marks open or sent requests
  `received` once an upload satisfies them.
* `POST /matters/{id}/requisitions` adds the associate's own request, optionally from a finding
  (high priority when the finding is Red). Requisitions go to the other side, so a guard rejects
  text with rating words, protection, price or valuation terms, or 8 words in a row copied from
  any finding's rationale, action or quotes.
* Statuses: open, sent, answered, received, not provided, closed (`PATCH /requisitions/{id}`).
  Exports (`requisitions.csv`, `requisitions/html`) carry only number, domain, workstream,
  request, reference (the US disclosure-schedule representation on US deals), priority and
  status. No finding id, internal note or assessment.
* `GET /matters/{id}/checklist` is the data-room index: each item's status (received, missing,
  expired, manual, not applicable) and the files that satisfy it.

Rating rubric: **Red** must be resolved before signing or needs price or contract protection;
**Amber** needs negotiation or further diligence; **Green** is market or needs no action.
Export is a print-ready PDF through a print stylesheet: the server-rendered page (Print / PDF),
or the interactive report printed from the browser. For the latter, `globals.css` switches to a
light print palette (checked by `check:contrast` as its own palette), screen chrome carries
`print:hidden` (site header, contents, format switcher, View in source, reviewer panels), the
matrix uses a fixed layout that wraps instead of clipping, and every collapsed domain is opened
on `beforeprint` and restored after (`usePrintExpanded`). `e2e/print.spec.ts` checks it.

## 7. Email Outreach Agent (Missing Documents)

* **Detect (code first).** The checklist lives in `checklists/standard_dd.yaml`. Gaps come from
  schedules referenced but not provided, checklist items absent from the matter (for example,
  a capitalization table) and documents past their expiry date (for example, permits).
  Agreements filed on SEC EDGAR routinely omit schedules under Reg S-K Item 601(a)(5); those
  report `omitted_from_public_filing` and never trigger outreach.
* **Checklist v2.** About 110 items in 18 domains, built only from the reference materials in
  `M&A reference /` (each item cites its sources; the header lists the keys) plus the Indian
  forms the reviewer added (MGT-7, AOC-4, CHG-1, encumbrance certificates, GST returns; source
  `REVIEWER`). Domains follow the Khaitan legal DD report chapters plus tax, financial, FEMA,
  competition, data protection, anti-corruption and commercial, each tagged with its owning
  workstream (Howson's single integrated list). Item fields: `jurisdictions` (IN, US),
  `deal_types`, `condition` (a deal-profile flag), `lookback`, `detect` (`title` or `manual`),
  `expires`, `rep` (the US disclosure-schedule representation it supports), `stage` and
  `sources`. `load_checklist` rejects unknown fields, sources, conditions and bad regexes. An
  item applies only to the deal jurisdiction (IN or US; anything else gets both), deal type
  (from the profile, else the agreement's type) and set flags. `manual` items are never
  reported missing automatically. They become requisitions.
* **Requisitions** (section 6) are the request list Phase 7 sends; outreach drafts from them.
  The material-contracts request names the profile's threshold ("INR 50,00,000", lakh grouping
  for rupees); a profile change refreshes open generated requests, never counsel's edits.
* **Request from Target (built, before the agent).** On the Requisitions tab, counsel picks
  open requests and gets an email, a short message (WhatsApp or Slack) or a call checklist
  (`outreach/`). All three are written by code from the request text, domain, reference and
  priority only: never notes, findings, ratings, protections or triage, and requests counsel
  typed are guarded again. In sandbox mode (the default) counsel copies the text or opens it in
  their own mail app. With `OUTREACH_MODE=live`, `POSTMARK_SERVER_TOKEN` and
  `OUTREACH_FROM_ADDRESS` set, "Send via Postmark" sends one plain-text email to an address a
  person typed, after a confirmation, with an idempotency key; each send is logged in
  `outreach_log` and the requests move to `sent`. Unsetting `OUTREACH_MODE` is the kill switch.
* **Draft.** A `dspy.ReAct` agent groups gaps and writes emails using `get_gaps`,
  `get_checklist_item`, `list_contacts`, `create_draft`, `propose_reminder_schedule` and
  `get_thread_status`. It has no send tool.
* **Approve.** A reviewer sees the first email, every reminder and the recipient, and approves
  the sequence as one. Contacts are entered by a person per matter; the agent can't invent
  addresses.
* **Send.** A code-only dispatcher sends due messages with idempotency keys and an audit log.
  Reminders go at 3, 5 and 7 business days, capped at 3.
* **Stop rules.** A reply, an uploaded document that satisfies the item, matter closed, bounce,
  opt-out, or human pause.
* **Track.** Postmark inbound webhook with a per-thread `reply+<token>@` address. Replies are
  set to `needs_review` and shown to a person. Inbound text is untrusted and never reaches an
  agent with action authority.
* **Guards.** A check before approval and again before sending blocks ratings, finding text,
  quotes, valuation and buyer strategy. Default `OUTREACH_MODE=sandbox`; live sending needs an
  explicit setting and a verified domain. A kill switch stops all sending.

## 8. Observability

* All traces go through OpenInference `DSPyInstrumentor` to both Langfuse and MLflow (3.6 or
  later, SQL backend) over OTLP/HTTP. If DSPy spans lack token counts, a LiteLLM or engine-level
  span supplies them.
* Langfuse is the working view for production traces, scores and comments. MLflow also holds
  optimization runs, gate metrics and artifact versions.
* Public API responses use separate DTOs with no trace IDs. The backend maps `finding_id` to
  trace internally. Email addresses are masked in traces.

## 9. Evaluation Matrix (Async)

| Layer | Checks | Output |
|---|---|---|
| Deterministic | Pydantic schema, verbatim-quote match, citation resolves, date and dollar regex, jurisdiction check, summary-to-finding links, email guard | pass/fail + reason text |
| Probabilistic | LLM judges for Hallucination, Recall and Executive Summary brevity: fixed-version DSPy signatures, never optimized | score + textual critique |
| Retrieval | Recall@K against MAUD clause text inside the MAUD contracts (no LLM cost) | per-dimension recall |
| Extraction | End-to-end F1 of `ExtractFacts` deal-point answers against MAUD answers (`evals/extraction_f1.py`) | per-dimension P/R/F1, exact match |
| Outreach | Gap precision and recall on fixture data rooms; tool economy of the ReAct agent | per-class scores + feedback text |
| RAG + legal reasoning | DeepEval Answer Relevancy, Faithfulness, Contextual Relevancy and GEval Legal Correctness on 24 golden NexaPay cases, per retrieval config (`evals/deepeval_rag/`, §9d) | experiment snapshots, RESULTS.md, Langfuse dataset runs |

Every result is stored in SQLite with its full text and pushed to Langfuse as a score with a
`comment`. Judges are pinned to `JUDGE_MODEL`, are subject to the privacy router, and are
calibrated against MAUD labels (and, for brevity, a labelled set of good and bloated summaries)
before they can influence promotion.

### 9a. Executive Summary Verbosity Penalty (`evals/brevity.py`)

Tier 1 summaries are short. The brevity score is the minimum of two parts, so either can fail it:

* **Strict LLM judge** (`JudgeSummaryBrevity`): reads the summary and a digest of the findings
  and returns verbatim bloated spans, a 0–1 score and a critique. Spans that don't appear
  verbatim in the summary are discarded, so the judge can't penalize text that isn't there.
* **Deterministic anchor:** a word budget of 60 words plus 30 per Red and 20 per Amber finding
  (capped at 400), a filler-phrase list ("it is important to note", "comprehensive",
  "in order to", …), stacked hedges ("may potentially"), repeated 6-word phrases, and sentences
  averaging over 30 words.

Coverage is checked separately and blocks on its own (every Red present, every claim linked to
a finding), so brevity can never be bought by dropping issues. The feedback text is passed to
GEPA as `WriteExecutiveSummary` feedback.

### 9b. Outreach Agent Tool Economy (`evals/tool_economy.py`)

Scores a `dspy.ReAct` trajectory (`thought_i`, `tool_name_i`, `tool_args_i`, `observation_i`)
against the fixture's optimal call count:

| Signal | Effect |
|---|---|
| Hallucinated tool (name not in the toolset) | score 0 |
| Redundant call (same tool, same canonical arguments) | −0.15 each |
| Backtracking (a gap drafted twice, or extra drafts where one per contact would do) | −0.10 each |
| Invalid arguments (execution error from a known tool) | −0.10 each |
| Excess calls over the fixture's optimal count | −0.05 each |
| Run ended without `finish` | −0.10 |

The outreach agent sits outside the optimized artifact, so this is an outreach regression check
on fixture data rooms: mean score ≥ 0.9, zero hallucinated tools, zero duplicate drafts.

### 9c. Extraction F1 (`evals/extraction_f1.py`)

Span recall is capped by how many clauses a contract holds (about 17 deal-protection spans per
contract), so extraction is measured end to end instead.
* **Method:** each MAUD contract is indexed as a matter, and the real retrieval, packing and
  `StrictExtract(ExtractFacts)` run per (contract, dimension) on the certified model, pinned.
* **Gold:** single-choice questions give the answer text. Multi-label questions give the options
  labelled 1.
* **Scoring:** micro F1 per dimension over options, then macro F1, plus exact match per question.
* **Scope:** only questions with MAUD gold for that contract are scored. False positives on
  absent clauses belong to the clause-absent probe set.
* **Splits:** the val split is the development baseline; `gate_core` is reserved for the
  promotion gate.
* **Robustness:** results are cached per unit, so a quota stop resumes.
* **Phase 3 baseline** (val split, 20 contracts, 100 units). The model was `deploy/zai-org/glm-5.3-flash`
  with a 32k packing budget (27 passages on average), and the run took 182 calls including Refine
  retries:

  | Dimension | Questions | P | R | F1 | Exact |
  |---|---|---|---|---|---|
  | Conditions precedent | 138 | 0.825 | 0.635 | 0.718 | 0.623 |
  | Deal protection | 536 | 0.777 | 0.636 | 0.700 | 0.619 |
  | Interim covenants | 160 | 0.844 | 0.844 | 0.844 | 0.844 |
  | Material adverse change | 780 | 0.914 | 0.917 | 0.915 | 0.895 |
  | Reps & warranties | 46 | 0.848 | 0.848 | 0.848 | 0.848 |
  | **Macro F1** | | | | **0.805** | |

  Recall trails precision on conditions precedent and deal protection, the two dimensions whose
  clauses are spread across the most sections (the Phase 2 recall ceiling). 10 facts and 4 answers
  were dropped as unverifiable.

### 9d. DeepEval RAG and Legal-Reasoning Harness (`evals/deepeval_rag/`)

Measures the whole pipeline, from retrieval through to the client-side rating, across retrieval
configurations. Added 2026-11-21. Results are in `evals/deepeval_rag/RESULTS.md`.

* **Data:** `eval_dataset.jsonl` holds 24 golden cases on the NexaPay sample data room. They cover
  all six dimensions on the buy side and the vendor side, plus numerical, polarity,
  cross-document trap, unaddressed-point and missing-clause cases.
  * The room is fictional and classified `public` **for evals only** (account owner, 2026-11-21).
  * The loader refuses gate, sealed and frozen names and paths.
* **Inference (`run_inference.py`):** each document set is indexed as a matter, as an upload
  would be. The pipeline's own `extract_dimension` runs once per dimension, then
  `assess_dimension` runs per side with the side guards.
  * Only retrieval changes between versions (`--scope all|agreement`, `--top-k`). The pipeline
    model is pinned, and reference guidance is off.
  * `retrieval_context` is the passages the extraction prompt actually received, verbatim.
  * The pipeline is dimension-driven, so cases that share a dimension and side share one output.
* **Scoring (`run_deepeval.py`):** four judge metrics at threshold 0.7: Answer Relevancy,
  Faithfulness, Contextual Relevancy, and a GEval "Legal Correctness" with fixed steps (rating,
  client-side polarity, figures, cross-document bleed, absent clauses).
  * Four deterministic checks need no judge: rating match, share of passages from the SPA, trap
    phrases from ancillary contracts, and key figures.
  * A metric that errors counts as neither a pass nor a fail.
* **Judge (`judge.py`):** a DeepEval custom model over `build_pinned_lm`
  (`DEEPEVAL_JUDGE_PROVIDER`, default `deploy`, plus an optional `DEEPEVAL_JUDGE_MODEL`). The
  privacy router therefore applies unchanged.
  * It adds backoff on 429, 5xx and timeouts, and one JSON repair attempt.
  * When the judge and the pipeline use the same model, the model grades its own output. Legal
    Correctness is reference-based and the checks are deterministic to offset this.
* **Outputs:** `summarize_and_compare.py` writes `artifacts/experiment_<version>.json` (config,
  judge, timestamp, per-metric mean, pass/fail/error counts, pass rate, breakdowns by dimension and
  side). `compare_experiments.py --write` renders `RESULTS.md`.
* **Langfuse:** with the keys set, each version becomes a run of the dataset
  `risknode-rag-golden-v1`. The run replays the stored outputs and posts each metric as a score,
  with the judge's reason as its comment.
* **Environment:** DeepEval declares `click<8.4` and `rich<15`, which conflict with the production
  pins. It therefore lives in `.venv-eval` (`evals/deepeval_rag/setup_venv.sh`,
  `requirements-eval.txt`, `constraints-eval.txt`) and never enters `requirements.txt` or the image
  (`tests/test_deploy.py`). Its telemetry and dotenv autoload are switched off.
* **Dashboards (read the artifacts only; no LLM or judge call):**
  * `dashboard.py` is a Rich terminal view (`--version v3`, `--compare`, `--strict`). Passing cases
    collapse to one green line; failing cases open as red cards with the input, both outputs and a
    Status | Metric | Score | Threshold | Reason table. A purple panel holds the aggregate metrics.
  * The case pass rule lives in `views.py`: Answer Relevancy, Faithfulness and Legal Correctness reach
    0.7 and the rating matches. Contextual Relevancy is advisory unless strict, because it fails
    every case by construction.
  * `export_dashboard_data.py` writes `frontend/public/evals-data/dashboard.json` for the `/evals`
    page. The file is committed, because the row files it reads are local only. Fields are copied by
    name, so the run config, model and judge names, `served_by`, guards and the retrieved context text
    never reach the browser.
  * The export refuses non-public rows, and any text containing a term from the frontend leak scan.
    A test keeps its term list equal to `scripts/leak_scan.mjs`.
  * The page (`frontend/src/app/evals/`) is static: it calls no API. It names no provider; the setup
    is described only as a judge from the same model family as the pipeline.

## 10. Human-in-the-Loop Semantics and Data Rules

| Action | Meaning | Training use |
|---|---|---|
| Verify | Finding is correct | Positive example, if eligible |
| Overrule | Finding is wrong; corrected value and reason are required | STaR ground truth, if eligible |
| Flag | Needs expert review | Never ground truth |

`training_eligible` requires a trusted reviewer and a public or consented source. Everything
else is stored but quarantined. The upload form records whether a document is public or
private. Email text never enters training data.

There is no identity provider, so the trusted-reviewer gate is an admin token:
* A feedback request asking for `training_eligible: true` must send
  `Authorization: Bearer <ADMIN_FEEDBACK_TOKEN>`, compared in constant time. A missing or wrong
  token gets HTTP 403.
* It fails closed: with the token unset or shorter than 32 characters, nothing can be marked
  eligible.
* Findings drawn from private documents get HTTP 422, even with the token.
* Feedback without the flag is accepted anonymously, and an Overrule needs a corrected value
  and a reason.
* The token lives only in `.env`.

## 11. Database Schema

One schema (`db.SCHEMA`), written in SQL that SQLite and Postgres both accept. `db/postgres.py`
bridges the rest on Neon: `?` placeholders, REAL as DOUBLE PRECISION, a `rowid` identity column
on the two tables that break ties by it, bools bound as integers. Postgres text cannot hold NUL,
so uploads drop NUL characters before anything is stored or chunked.

* Core: `matters` (with `jurisdiction`, `org_region`), `documents` (with `doc_type`, `scope`,
  `scope_reason`), `chunks` (offsets only), `findings` (verified facts with offsets, deal-point
  answers, internal `served_by`, `certified`, dropped counts), `reports`, `eval_results`,
  `hil_events`, `job_queue`. Phase 3 created all of these except `reports` (Phase 4: checked
  summary sentences with finding IDs, removed-sentence count, gaps JSON, and an internal
  `checks_json` with the raw summary) and `eval_results`.
* Phase 5: `matters.profile_json` (the deal profile), `job_queue.progress_json` (stage and
  dimensions done), `finding_triage` (protection, include in disclosure letter, note) and
  `requisitions` (unique key per matter, domain, workstream, priority, text, reference, source,
  optional finding, status, internal note). Columns added to existing tables are in
  `db._MIGRATIONS`; `connect()` adds any that are missing, so old databases upgrade in place
  (on Postgres, once per process under an advisory lock, so instances never race).
* Scope classification on upload is deterministic (`ingestion/classify.py`, the earliest title
  match in the first 4,000 characters), so no document leaves the machine to be classified.
  Uploads are `.txt`, `.md` or `.pdf`, with PDFs read locally by PyMuPDF; a PDF with no text
  layer is rejected rather than sent for OCR.
* Deal memory: `precedents`, written in the same transaction as a Verify or Overrule
  (`hil_events`) or a triage with a protection or note, one row per finding and kind. It keeps
  the deal's name, jurisdiction, type and side, the dimension, the model's and the reviewer's
  rating, the protection, the recommended action and counsel's note: never quotes or rationale
  from the deal's documents, so another client's data room never surfaces. Never training
  data. `GET /precedents` searches it (text, dimension, excluding the current deal) for the
  workspace's Memory tab. Closed deals keep every SQL row (only their vectors are deleted), so
  their reports, requisitions, triage and precedents stay browsable under Past / closed.
* Outreach log: `outreach_log` (one row per email sent, unique idempotency key). Both tables are
  in `db.SCHEMA` as `CREATE TABLE IF NOT EXISTS`, so Neon gains them on the first start after a
  deploy.
* Learning: `training_examples`, `star_rationales`, `optimization_runs`, `prompt_nodes`,
  `gate_results`, `artifact_versions`.
* Outreach agent (Phase 7): `contacts`, `checklist_items`, `gaps`, `outreach_threads`,
  `outreach_messages`, `audit_log`.
* LLM ledger: `llm_provider_state`, `llm_usage`. Always SQLite (`app/llm/ledger.py`), never Neon.

## 12. STaR Rationalization

1. Input: a failed finding, the correct answer (from MAUD or an eligible Overrule) and the
   judge's critique.
2. `RationalizeWithHint` generates a backward-reasoning trace.
3. The trace is kept only if all checks pass: a replay without the hint reaches the correct
   answer; every quote verifies; the hint doesn't leak ("the correct answer is…"); the judge
   supports it.
4. Kept traces are stored in forward form, as if no hint existed, for few-shot demos and GEPA
   training. Verified correct forward traces are collected too.

## 13. GEPA Worker and Prompt Evolution Tree

* **Trigger:** nightly, only with at least 20 new eligible examples or critiques. One run at a
  time, with hard token budgets drawn from the shared ledger.
* **Certified model:** GEPA, the reflection LM and the gate are pinned to `CERTIFIED_MODEL`
  (default: Deploy, chosen 2026-11-13 after Gemini's free tier proved to allow 20 requests/day and Mistral's free tier needed a card) with no fallback, because a prompt evolved on a mix of
  models has no meaning. The certified model must be a versioned ID, never a rolling `-latest`
  alias, and the artifact manifest records it. If the remaining budget can't cover the run, the
  worker records "insufficient budget" and skips the night.
* **Stage 1** selects demos from the STaR pool. GEPA evolves instructions only and never
  touches demos, so few-shot examples need this separate stage.
* **Stage 2** runs `dspy.GEPA` seeded from the champion, with `track_stats=True`, a resumable
  `log_dir`, `add_format_failure_as_feedback=True` and `use_mlflow=True`.
* The metric returns `dspy.Prediction(score, feedback)` per predictor, combining deterministic
  failures, stored judge critiques and reviewer reasons.
* **Anti-bloat length penalty** (`evals/prompt_length.py`): GEPA scores each candidate's
  accuracy minus `max_penalty · min(tokens, cap) / cap`, where `tokens` is the candidate's total
  instruction length and `max_penalty = 0.5 / len(valset)`.
  * One extra correct example is worth at least `1/N`, more than any length difference
    (under `0.5/N`), so accuracy always wins and, at equal accuracy, the shorter instruction wins.
    With fractional per-example scores (F1) this holds to within `0.5/N`.
  * The penalty is identical on every example of a candidate, so a shorter candidate of equal
    accuracy dominates a longer one on every instance and pushes it off the Pareto front.
  * GEPA scores the validation set through `Evaluate`, which passes the metric no trace. So
    `RiskPipeline.forward` attaches its own `instruction_tokens` to every prediction, and the
    wrapper raises if it's missing rather than silently skipping the penalty.
  * The feedback counts rule-style lines ("Always", "Never", "Must", bullets) and asks for
    overlapping rules to be merged, which steers GEPA's reflection toward consolidated
    instructions instead of appended "constitution" rules.
  * The penalty is an optimizer preference only. The gate's accuracy criteria use unpenalized
    scores.
* GEPA compiles the bare pipeline. `dspy.Refine` wraps it only at serving time and in the gate,
  because inside GEPA it would hide failures and multiply cost.
* `detailed_results.parents` and `candidates` are written to `prompt_nodes` with global IDs, so
  lineage continues across runs. Rejected branches stay as history.

## 14. Promotion Gate

The champion and the challenger run through the serving stack on the same frozen examples.
Every gate must pass.

| Gate | Criteria (initial values) |
|---|---|
| Integrity | Suite SHA-256 matches the lock file; signature hash matches |
| Safety | 100% verbatim quotes; hallucination rate ≤ champion; clause-absent false positives ≤ champion; 100% pass on adversarial prompt-injection documents; every demo has eligible provenance |
| Diversity | Demos cover all 6 dimensions and clause-absent cases; no dimension above 40% of demos; no near-duplicate demos (cosine < 0.9); candidate is non-dominated on per-dimension scores |
| Accuracy | Macro-F1 (unpenalized) improves by at least 1 point with a paired-bootstrap 95% CI above zero; no dimension drops more than 2 points; judge Recall at most 1 point below champion |
| Brevity | Mean Executive Summary brevity ≥ champion − 0.02; over-budget rate ≤ champion; summary coverage 100% |
| Prompt length | Challenger instruction tokens ≤ 1.25 × champion, unless macro-F1 improves by at least 2 points |

* **On pass:** `program.save()` writes `artifacts/versions/risk_node_v<N>.json`, then an atomic
  `os.replace` updates `artifacts/risk_node_optimized.json`, along with a manifest of hashes,
  parent and scores.
* **On fail:** nothing ships, and the reasons go to `gate_results`.
* **Isolated artifact:** it holds only `ExtractFacts`, `AssessRisk` and `WriteExecutiveSummary`.
  Judges, STaR and the outreach agent are excluded, so optimization can't change how the
  system grades itself or how it contacts third parties.
* **Hot reload:** FastAPI polls the manifest, validates the signature hash, and swaps the
  program atomically. In-flight jobs finish on their version. A `.json` artifact holds state
  only, so a signature mismatch is refused and the current version keeps serving.
* **Rollback:** `python -m improve.promote --to vN`.

## 15. Frozen Suite and Ground Truth

* MAUD contracts are split by contract name: 100 train, 20 GEPA validation, 22 gate and 10
  sealed (manual release checks only). MAUD's own train and test files share 152 contracts, so
  they are pooled and re-split. Only `main` rows are used: 20,471 rows after dropping the
  unmapped General Information category (gate 2,950; sealed 1,343).
* Each row is aligned to character spans in its contract. MAUD excerpts join passages with
  `<omitted>` and append page notes, so passages are aligned one by one: 98% of rows align
  (exact, anchored by their first and last 120 characters, or partial). Unaligned rows still
  count for fact evaluation but not for retrieval recall.
* `gate_core.jsonl` is the fixed per-dimension sample the gate runs: 60 rows per MAUD-covered
  dimension (59 for R&W, all the gate split holds).
* Additional sets: 60 adversarial prompt-injection rows (10 injections), 120 clause-absent rows
  (20 per dimension), and, once attorney-reviewed, an indemnification seed set.
* Build and verify: `python -m datasets.build_maud` (refuses to replace a locked suite without
  `--bump-version`) and `python -m datasets.lock verify`.
* `maud_question_map.yaml` maps MAUD categories to the six dimensions.

Known data limits:

* `RiskNode_Benchmark_GroundTruth.json` is keyword-matched commentary, not labelled clauses. It
  is retrieval reference material only and is never used for scoring.
* MAUD has no indemnification labels. That dimension's accuracy gate is advisory until a
  hand-verified seed set exists; its safety gates still block.
* No public dataset validates Red/Amber/Green ratings. MAUD validates clause facts; ratings are
  validated only by attorney HIL and calibrated judges.
* The reference corpus is mostly Indian law while the contracts are US SEC filings, so
  synthesis never cites a mismatched jurisdiction as authority.

## 16. Repository Layout and Legacy Files

```
RiskNode_Workspace/
  system.md, architecture.md, .env.example
  backend/   app/ (api, llm, schemas), db/, ingestion/, retrieval/, rag/, reports/, outreach/,
             evals/, improve/, telemetry/, datasets/, checklists/, spikes/, tests/
             Dockerfile, .dockerignore, .gcloudignore, requirements.txt (runtime),
             requirements-dev.txt, constraints.txt (every transitive version, verified)
  frontend/  Next.js app
  artifacts/ risk_node_optimized.json, versions/
```

Data stays in place and is reached through `DATA_ROOT`. Superseded and kept for reference only:
`RiskNode_Workspace/ingestion.py` (Neon/pgvector), `RiskNode_Workspace/dspy_eval.py` (DSPy 2 APIs
that no longer exist), `RiskNode_Workspace/requirements.txt` (replaced by
`backend/requirements.txt`), and the scripts in the project root.

## 17. Production Deployment

The deployed stack runs on free tiers and scales to zero, so a portfolio deployment costs nothing
while idle. LLM calls are the exception: Deploy is pay-as-you-go (§5).

| Layer | Service | What runs there |
|---|---|---|
| Frontend | Cloudflare Pages | Next.js 15 App Router (`frontend/`) as a static export (`out/`) |
| Backend | Google Cloud Run | `backend/Dockerfile`: FastAPI under Uvicorn, scale to zero |
| Database | Neon serverless Postgres | Replaces the local SQLite file (`DATABASE_URL`) |
| Vector store | Qdrant Cloud | Unchanged: matter collections and the reference KB (§3) |
| Tracing | Langfuse Cloud | Unchanged, backend only (§8). MLflow is not deployed yet (Phase 6) |

**Frontend (Cloudflare).** Plain static hosting: no adapter or Worker runtime, so the archived
`@cloudflare/next-on-pages` and OpenNext are not needed.
* Pages build settings: root directory `frontend`, build command `npm run build`, output
  directory `out`.
* Build variables: `NEXT_PUBLIC_API_URL` (the Cloud Run URL) and the two
  `NEXT_PUBLIC_POSTHOG_*` values. All three are compiled into the public bundle, and none is a
  secret. A Pages build (`CF_PAGES` set) without `NEXT_PUBLIC_API_URL` fails rather than shipping
  a site that calls localhost.
* Cloudflare serves `/matters` from `matters.html`. The query string carries the ID, so no
  redirect rules are needed.
* Uploads go straight from the browser to Cloud Run (25 MB API limit, under Cloud Run's 32 MiB
  HTTP/1 request limit), so no proxy limit applies.

**Backend (Cloud Run).** The image is built from `backend/` with Cloud Build (`gcloud builds
submit`, which runs on linux/amd64). `.gcloudignore` keeps secrets, `var/` and the sealed splits
out of the source upload, and `.dockerignore` keeps them out of the build context.
* **Image:**
  * Python 3.10 base, pinned by digest.
  * Wheels only, with `constraints.txt` pinning every transitive version to the verified venv.
  * The fastembed models are baked in, and Hugging Face is set offline.
  * Runs as a non-root user with no home directory. The code and models are root-owned and
    read-only. The writable paths are `var/` (the LLM ledger) and `/tmp`, which holds the caches:
    * `DSPY_CACHEDIR=/tmp/dspy_cache`, capped at 128 MiB (`DSPY_CACHE_LIMIT`), because Cloud Run's
      `/tmp` is in memory;
    * `FASTEMBED_CACHE_PATH=/tmp/fastembed_cache`, which startup fills with symlinks to the baked
      models in `/opt/fastembed` (`link_baked_models` in `ingestion/embed.py`). An empty cache
      would fail, since the Hub is offline.
  * An allowlist `COPY`, so `datasets/frozen/`, `tests/`, `var/` and `.env` never enter it.
    `tests/test_deploy.py` checks that the allowlist still covers every module the API imports.
* **Settings:**

  | Setting | Value | Why |
  |---|---|---|
  | Port | 8000 (`PORT`) | |
  | Minimum instances | 0 | Scale to zero |
  | Maximum instances | 1 | Analyses are in-process background tasks, the LLM ledger is per instance, and it caps cost |
  | Billing | Instance-based (`--no-cpu-throttling`) | Request-based billing throttles CPU when no request is in flight, which would stall an analysis after its `202` |
  | Request timeout | 900 s | Uploads are indexed before the API answers |
  | Memory | 2 GiB | DSPy, LiteLLM and the ONNX embedders. An analysis peaked at ~627 MiB and killed a 512 MiB instance (Cloud Run's default) |

  `backend/deploy.sh` (`PROJECT=… REGION=… ./deploy.sh`) builds the image and deploys it with
  these settings. Secrets and `FRONTEND_URL` are set once on the service, and a redeploy keeps them.

* **Secrets:** from Secret Manager (`--set-secrets`), never baked into the image or set as plain
  environment variables.
  * `DATABASE_URL`
  * the provider keys
  * `QDRANT_URL` and `QDRANT_API_KEY`
  * the Langfuse keys
  * `ADMIN_FEEDBACK_TOKEN`
  * `FRONTEND_URL`
* **CORS** (`cors_origins` in `app/main.py`):
  * `FRONTEND_URL` is a comma-separated list of exact origins, defaulting to
    `http://localhost:3000`. A wildcard or a URL with a path fails at startup.
  * No credentials are allowed, and `Authorization` is not an allowed header, so a browser can
    never carry the admin token cross-origin.
  * This is the browser's only gate, since the static site calls Cloud Run directly. Set
    `FRONTEND_URL` to the Pages origin (`https://<project>.pages.dev`, plus any custom domain).
    Preview deployments get other origins and are refused unless they are listed.
* **Not covered yet:**
  * The Cloud Run URL itself is public and the API has no user authentication.
  * A static site cannot hold a secret, so a proxy secret is not an option. The next hardening
    step is user authentication on the API (for example, Cloudflare Access in front of both, with
    the API checking the Access JWT).

**Database (Neon).** `db.connect()` with no path uses `DATABASE_URL` when it is set, and falls
back to `RISKNODE_DB_PATH` otherwise.
* An explicit path is always SQLite, which covers tests and local tools. The eval exit scripts set
  the SQLite path explicitly, so eval matters never land in Neon.
* A malformed `DATABASE_URL` fails without echoing the URL, which contains the password.
* **Connections:** one psycopg pool per process (`DATABASE_POOL_SIZE`, default 5) in autocommit
  mode, so `with conn:` is a real transaction.
  * Each connection is checked before reuse, because Neon drops connections when it suspends.
  * Server-side prepared statements are off, so the direct and pooled (PgBouncer) endpoints both
    work. Use the direct URL with one instance.
* **Schema setup:** the schema is created on first connect.
* **Free plan:**
  * the compute suspends after 5 idle minutes, and the first query after that wakes it;
  * storage is capped at 1 GB, and `documents.text` holds every upload's full text;
  * compute time has a monthly allowance.
* **Existing data:** the local `backend/var/risknode.db` is not migrated. It stays the store for
  local runs that set no `DATABASE_URL`, for tests and for evals.
* **Tests against Neon:** `RISKNODE_TEST_DATABASE_URL=<postgres url> pytest` runs the whole
  suite against Postgres. Each test gets a throwaway schema that is dropped afterwards. Tests
  never read `DATABASE_URL`.

**Vector store (Qdrant Cloud).** Unused free clusters are suspended after one week and deleted
after four weeks unless reactivated.
* A long-lived deployment needs regular traffic (a scheduled weekly query) or a rebuild path.
  `ingestion/load_qdrant.py` reloads the reference KB from `var/corpus`, but matter collections
  would be lost.
* The scheduled keep-alive is not built yet.

**Data handling.** Deployed, Neon holds each matter's document text, findings and reviewer
actions, and Qdrant holds their vectors.
* Cloudflare, Google, Neon and Qdrant become processors of whatever is uploaded.
* The rule that private documents reach only providers with verified no-training terms (§5)
  covers LLM providers. Until the hosting providers' DPAs are reviewed, the hosted instance
  should take public documents only.

**Costs at the edges of "free".**
* Images likely exceed Artifact Registry's free storage, so keep a cleanup policy that retains
  only the latest few.
* Secret Manager and Cloud Build have small free allowances.
* Check current free-tier terms on each provider's pricing page before relying on them.
