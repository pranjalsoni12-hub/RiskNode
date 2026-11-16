# Project: RiskNode
# Role: Technical Legal Engineer - Evals (Legora)
# Creator: Pranjal Soni
# Tagline: The only self-improving due diligence associate you actually need.

## Objective
Build a production-grade, self-improving due diligence platform that reviews M&A transaction
documents for hidden liabilities without hallucinating clauses, produces Tier 1 law firm
format reports, chases missing documents by email, and improves from evaluation feedback
under a strict promotion gate.

## Scope
RiskNode covers EXCLUSIVELY the due diligence phase of M&A transactions.
Out of scope: end-to-end M&A workflows, drafting or negotiating the transaction's new
shareholder agreement, post-closing workflows, and phone calling. The target's existing
shareholder agreements are reviewed as diligence documents.

## Tech Stack
* Frontend: Next.js (TypeScript), PostHog (product analytics only)
* Backend: FastAPI, Python 3.10+, SQLite (system of record)
* Retrieval: Qdrant Cloud, BM25 sparse + bge-small-en-v1.5 dense, fused with weighted RRF
* Ingestion: LlamaParse
* AI Orchestration: DSPy 3 (STRICTLY no LangChain or manual prompt engineering)
* LLM: free-tier provider chain over OpenAI-compatible endpoints (Google Gemini, Mistral,
  Cerebras, Groq) with cascading fallback on 429s and timeouts
* Self-Improvement: STaR rationalization, DSPy GEPA
* Outreach: dspy.ReAct agent, Postmark email
* Telemetry & Evals: OpenInference DSPyInstrumentor to Langfuse and MLflow
* Framework: Khaitan & Co M&A Deal Cycle

## Implementation Rules
1. Zero Prompt Engineering: define DSPy `Signature` classes with typed fields. Instructions
   change only through a compiled artifact.
2. Grounded RAG: every fact cites a verbatim quote from a retrieved chunk of a matter
   document. An unverifiable quote is a failure.
3. Evaluation Metric: strict metrics penalize hallucinations above all. Evaluator text
   feedback is first-class data, stored and fed to the optimizer.
4. Human-in-the-Loop: reviewers act in the product UI (Verify, Overrule, Flag). Langfuse,
   MLflow and all AI debugging tools stay internal and never reach the frontend.
5. Ground Truth Integrity: MAUD and attorney-verified labels are ground truth. Reference
   commentary, including RiskNode_Benchmark_GroundTruth.json, is never used for scoring.
6. Frozen Regression Suite: hash-locked, split by contract, never used for training.
7. Promotion Safety: an optimized program ships only by passing every safety, diversity and
   accuracy gate, and only then is `save()` called. Past versions are never overwritten.
8. Training Provenance: only public-source or explicitly consented text, approved by a
   trusted reviewer, may enter training data or few-shot examples.
9. Jurisdiction Discipline: never cite a mismatched jurisdiction as authority.
10. Outreach Safety: the agent drafts and never sends. Emails go only to registered contacts,
    after human approval, and never reveal findings, ratings, quotes or buyer strategy.
11. Provider Privacy: private data-room documents go ONLY to providers whose Terms of
    Service are verified to prohibit training on API prompts. A provider whose policy is
    unverified is ineligible. Every LLM call carries a data class; the router enforces it.
