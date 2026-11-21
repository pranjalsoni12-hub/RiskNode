# DeepEval RAG results

Mean score (passes/scored at 0.7, pass rate) per metric; checks as the share of cases that pass.
Snapshots: v1 2026-11-21T13:29:45+00:00, v2 2026-11-21T13:29:46+00:00, v3 2026-11-21T13:29:47+00:00.

| | **v1** | **v2** | **v3** |
|---|---|---|---|
| Scope | all | agreement | agreement |
| Top-k | 8 | 8 | 4 |
| Model | `deploy/zai-org/glm-5.3-flash` | `deploy/zai-org/glm-5.3-flash` | `deploy/zai-org/glm-5.3-flash` |
| Judge | `deploy/zai-org/glm-5.3-flash` | `deploy/zai-org/glm-5.3-flash` | `deploy/zai-org/glm-5.3-flash` |
| Cases | 24 | 24 | 24 |
| Answer Relevancy | 0.922 (22/24 pass, 92%) | 0.949 (22/24 pass, 92%) | 0.924 (22/24 pass, 92%) |
| Faithfulness | 0.997 (24/24 pass, 100%) | 0.994 (24/24 pass, 100%) | 0.984 (24/24 pass, 100%) |
| Contextual Relevancy | 0.212 (0/24 pass, 0%) | 0.223 (0/24 pass, 0%) | 0.276 (0/24 pass, 0%) |
| Legal Correctness | 0.637 (13/24 pass, 54%) | 0.562 (11/24 pass, 46%) | 0.571 (11/24 pass, 46%) |
| Rating matches expected | 83% (n=24) | 50% (n=24) | 62% (n=24) |
| Passages from the SPA | 57% (n=23) | 100% (n=23) | 100% (n=23) |
| No ancillary-contract bleed | 100% (n=6) | 100% (n=6) | 100% (n=6) |
| Key figures present | 82% (n=18) | 58% (n=18) | 53% (n=18) |

## Method

- **Pipeline:** the real RiskNode pipeline: Qdrant hybrid retrieval, then `extract_dimension` (StrictExtract with quote verification), then `assess_dimension` with the client-side guards. Nothing is reimplemented. Each version changes retrieval only (`scope`, `top_k`); the pipeline model is pinned. Reference guidance is off.
- **Dataset:** 24 golden cases on the fictional NexaPay sample data room (`eval_dataset.jsonl`). The room is classified public for evals only. The gate and sealed splits are never read.
- **Shared outputs:** the pipeline is dimension-driven: it uses fixed retrieval queries and deal-point questions. Cases that share a document set, dimension and client side therefore share one output, and each case's question is the point that output must answer.
- **Judge:** RiskNode's own provider chain, behind a DeepEval custom model, with threshold 0.7. Legal Correctness is a GEval with fixed steps covering rating, client-side polarity, figures, cross-document bleed and absent clauses.
- **Self-judging:** when the judge and the pipeline use the same model, the model grades its own output. Two things offset that: Legal Correctness is scored against the expected answer, and the four checks need no judge. For a cross-family re-judge, set `DEEPEVAL_JUDGE_PROVIDER` / `DEEPEVAL_JUDGE_MODEL`.
- **Metric errors:** a metric that errors is not counted as a pass or a fail. Pass rate is passes over scored cases.
- **Case pass rule (dashboards):** a case passes when Answer Relevancy, Faithfulness and Legal Correctness reach the threshold and the rating matches. Contextual Relevancy is advisory, because it fails every case by construction (see Findings); `dashboard --strict` and the web toggle gate all four. `dashboard` renders the runs in the terminal; `export_dashboard_data` writes the sanitised snapshot for the `/evals` page.

## Findings

These findings come from the 2026-11-21 run, with one run per version.

- **Grounding holds in every version.** Faithfulness is 0.98 to 1.00, because every fact is a
  verified verbatim quote.
- **Agreement scope works as intended.** In v1, on average 43% of a case's passages came
  from the ancillary contracts. In v2 and v3 every passage came from the SPA. No output in any version
  presented an ancillary-contract term as an SPA term.
- **The rating gap between v1 and v2 is model variance, not retrieval.**
  - v1 matched 83% of expected ratings and v2 matched 50%.
  - For indemnification and conditions precedent, v1 and v2 received the identical SPA passages
    and still rated differently, so the rating flips at the Amber/Red boundary on the same
    evidence.
  - v1's Red on indemnification was helped by an Apex MSA passage: right answer, wrong reason.
  - Repeat each version (three runs or more) before reading rating deltas.
- **There is a systematic buy-side leniency.** 8 of v2's 12 rating misses are Amber where counsel
  expects Red: buy-side indemnification (4 cases), R&W / Knowledge (2) and Deal Protection (2).
  The other misses are buy-side Conditions Precedent rated Red against Amber (3 cases) and the
  vendor-side Conditions Precedent rated Green. The next accuracy lever is the buy-side severity
  rules in `AssessRisk` or a side guard, not retrieval.
- **Contextual Relevancy fails every case by construction.** It scores each sentence of the
  retrieved context against a narrow question. RiskNode packs whole parent sections of 3,000 to
  5,000 characters, so most sentences are off-question even when the section is the right one.
  Read the metric as relative only: v3 (k=4, fewer sections) scores highest.
- **Fewer figures reach the output as the context shrinks.** Key figures drop from 82% (v1) to 58%
  (v2) and 53% (v3), so the rationales cite fewer of the numbers counsel expects.
- **Production keeps the v2 retrieval** (agreement scope, k=8). It is the only configuration that
  never puts ancillary-contract text in front of the model.
