"""RiskPipeline: the multi-hop due diligence program (architecture.md section 4).

Per dimension: hybrid retrieval -> provider-aware packing -> StrictExtract(ExtractFacts) ->
AssessRisk on verified facts and jurisdiction-matched guidance. Then CheckedSummary writes the
executive summary from the findings only, and keeps only sentences that cite a finding and whose
figures are in it. Every prediction carries `instruction_tokens` for GEPA's length penalty.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import dspy
from qdrant_client import QdrantClient, models

from app.llm import track_served_by
from app.llm.budget import Limits, budget_error, call_limits, estimate_tokens
from datasets.build_question_catalog import load_catalog
from evals.prompt_length import attach_instruction_stats
from ingestion.tag import DIMENSIONS
from rag.checked_summary import CheckedSummary
from rag.context import pack, plan_batches, prompt_overhead, render_questions
from rag.side_guard import drop_buyer_qualifier, mac_floor, unsupported_disproportionate
from rag.signatures import DIMENSION_BRIEFS, DIMENSION_NAMES, SIDES, AssessRisk
from rag.strict_extract import StrictExtract
from reports.summary_checks import SummaryFinding
from retrieval.encoder import Vectors
from retrieval.hybrid import search
from retrieval.matter_index import Hit
from retrieval.queries import DIMENSION_QUERIES

RETRIEVE_K = 60
GUIDANCE_SHARE = 0.25  # of the hop-2 budget
GUIDANCE_K = 8
KEY_TERMS = 8          # per finding, in the summary digest
KEY_TERM_CHARS = 240


@dataclass
class MatterContext:
    """What the pipeline needs from a matter: tenant-scoped retrieval, the deal jurisdiction and
    the client's side (MatterProfile.side: "buy" or "vendor")."""

    retrieve: Callable[[Sequence[Vectors], int], list[Hit]]
    encode: Callable[[str], Vectors]
    jurisdiction: str = "US"
    guidance: Callable[[Sequence[Vectors], str, str, int], list[dict]] | None = None
    progress: Callable[[str, str | None, int, int], None] | None = None   # (stage, dimension, done, total)
    side: str = "buy"

    def report(self, stage: str, dimension: str | None, done: int, total: int) -> None:
        if self.progress is not None:
            self.progress(stage, dimension, done, total)


@dataclass
class DimensionResult:
    dimension: str
    facts: list[dict] = field(default_factory=list)
    answers: list[dict] = field(default_factory=list)
    finding: dict | None = None
    dropped_facts: int = 0
    dropped_answers: int = 0
    calls: int = 0
    passages: int = 0
    input_budget: int = 0
    served_by: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list, repr=False)  # retrieved text, for the side guards
    guards: list[str] = field(default_factory=list)                 # side-guard corrections (internal)


def reference_guidance(client: QdrantClient):
    """Search reference_kb for one dimension, limited to the deal's jurisdiction and general material."""

    def guidance(queries: Sequence[Vectors], dimension: str, jurisdiction: str, limit: int) -> list[dict]:
        flt = models.Filter(must=[
            models.FieldCondition(key="dimension_tags", match=models.MatchValue(value=dimension)),
            models.FieldCondition(key="jurisdiction", match=models.MatchAny(any=[jurisdiction, "general"])),
        ])
        points = search(client, "reference_kb", queries, limit=limit, query_filter=flt,
                        with_payload=["parent_id", "parent_text", "jurisdiction", "source"])
        seen, out = set(), []
        for p in points:
            if p.payload["parent_id"] not in seen:
                seen.add(p.payload["parent_id"])
                out.append({"text": p.payload["parent_text"], "jurisdiction": p.payload["jurisdiction"], "source": p.payload["source"]})
        return out

    return guidance


def render_facts(facts: Sequence[dict]) -> str:
    if not facts:
        return "(no verified facts: the clause was not found in the documents reviewed)"
    return "\n".join(
        f"E{i} ({f['section_ref'] or 'no section ref'}): {f['statement']}\n   \"{f['quote']}\""
        for i, f in enumerate(facts, 1)
    )


class RiskPipeline(dspy.Module):
    def __init__(self, catalog: list[dict] | None = None):
        super().__init__()
        self.extract = StrictExtract()
        self.assess = dspy.Predict(AssessRisk)
        self.summarize = CheckedSummary()
        self.catalog = catalog if catalog is not None else load_catalog()
        self._questions = {q["id"]: q for q in self.catalog}

    # --- hop 1 ---------------------------------------------------------------------------
    def extract_dimension(self, matter: MatterContext, dimension: str) -> DimensionResult:
        questions = [q for q in self.catalog if q["dimension"] == dimension]
        queries = [matter.encode(q) for q in DIMENSION_QUERIES[dimension]]
        hits = matter.retrieve(queries, RETRIEVE_K)
        brief = f"{DIMENSION_NAMES[dimension]}: {DIMENSION_BRIEFS[dimension]}"
        result = DimensionResult(dimension)

        def overhead(batch):
            return prompt_overhead(
                self.extract.extract, dimension_brief=brief, questions=render_questions(batch), passages=""
            )

        override = None
        for attempt in range(2):
            limits = call_limits()
            if override is not None:
                limits = Limits(min(override, limits.input_tokens), limits.output_tokens)
            result.input_budget = limits.input_tokens
            try:
                outputs, packed = [], 0
                for batch, context_budget in plan_batches(questions, limits, overhead):
                    passages = pack(hits, context_budget)
                    packed = max(packed, len(passages))
                    outputs.append(self.extract(dimension_brief=brief, questions=batch, passages=passages))
                break
            except Exception as exc:  # cascaded to a smaller provider: re-pack once
                too_big = budget_error(exc)
                if too_big is None or attempt:
                    raise
                override = too_big.fits_tokens

        quotes = set()
        for out in outputs:
            for fact in out.facts:
                if (fact["document_id"], fact["start"], fact["end"]) not in quotes:
                    quotes.add((fact["document_id"], fact["start"], fact["end"]))
                    result.facts.append(fact)
            result.answers.extend(out.answers)
            result.dropped_facts += out.dropped_facts
            result.dropped_answers += out.dropped_answers
        result.calls, result.passages = len(outputs), packed
        result.evidence = [h.parent_text for h in hits]
        corrected = unsupported_disproportionate(result.answers, self._questions, result.evidence)
        result.guards += ["disproportionate_answer"] * corrected
        return result

    # --- hop 2 ---------------------------------------------------------------------------
    def assess_dimension(self, matter: MatterContext, result: DimensionResult) -> dict:
        facts_text = render_facts(result.facts)
        guidance_text = ""
        if matter.guidance is not None and result.facts:
            queries = [matter.encode(q) for q in DIMENSION_QUERIES[result.dimension]]
            room = int(GUIDANCE_SHARE * call_limits().input_tokens)
            parts, used = [], 0
            for g in matter.guidance(queries, result.dimension, matter.jurisdiction, GUIDANCE_K):
                piece = f"[{g['jurisdiction']}; {g['source']}]\n{g['text']}"
                if used + estimate_tokens(piece) > room:
                    break
                parts.append(piece)
                used += estimate_tokens(piece)
            guidance_text = "\n\n".join(parts)

        # The brief carries rating notes (e.g. public-target indemnity), so the rater sees it too.
        dimension = f"{DIMENSION_NAMES[result.dimension]}: {DIMENSION_BRIEFS[result.dimension]}"
        kwargs = dict(dimension=dimension, client_side=SIDES.get(matter.side, SIDES["buy"]),
                      jurisdiction=matter.jurisdiction, facts=facts_text)
        try:
            finding = self.assess(**kwargs, guidance=guidance_text).finding
        except Exception as exc:  # guidance pushed it past a smaller provider: drop the guidance
            if budget_error(exc) is None or not guidance_text:
                raise
            finding = self.assess(**kwargs, guidance="").finding
        known = {f"E{i}" for i in range(1, len(result.facts) + 1)}
        out = {
            "rating": finding.rating,
            "rationale": finding.rationale,
            "fact_ids": [i for i in finding.fact_ids if i in known],
            "recommended_action": finding.recommended_action,
            "clause_found": bool(finding.clause_found and result.facts),
        }
        if mac_floor(matter.side, result.dimension, out, result.facts, result.evidence):
            result.guards.append("mac_floor")
        if drop_buyer_qualifier(matter.side, out):
            result.guards.append("knowledge_qualifier")
        return out

    # --- full program --------------------------------------------------------------------
    def forward(self, matter: MatterContext, dimensions: Sequence[str] = DIMENSIONS, assess: bool = True,
                summarize: bool = True):
        results, total = [], len(dimensions)
        for done, dimension in enumerate(dimensions):
            with track_served_by() as served:
                matter.report("extracting", dimension, done, total)
                result = self.extract_dimension(matter, dimension)
                if assess:
                    matter.report("assessing", dimension, done, total)
                    result.finding = self.assess_dimension(matter, result)
            result.served_by = list(served)
            results.append(result)

        summary, summary_served = None, []
        if summarize and assess:
            matter.report("summarizing", None, total, total)
            with track_served_by() as served:
                summary = self.summarize(summary_findings(results), client_side=SIDES.get(matter.side, SIDES["buy"]))
            summary_served = list(served)
        prediction = dspy.Prediction(
            dimensions=results,
            executive_summary=summary.executive_summary if summary else "",
            summary_sentences=summary.sentences if summary else [],
            summary_dropped=summary.dropped if summary else 0,
            summary_raw=summary.raw if summary else "",
            summary_passed=summary.passed if summary else False,
            summary_served_by=summary_served,
        )
        return attach_instruction_stats(self, prediction)


def summary_findings(results: Sequence[DimensionResult]) -> list[SummaryFinding]:
    """The findings as hop 3 sees them, numbered F1.. in report order. Key terms put the cited
    facts first, so the figures the summary may use are in its prompt."""
    out = []
    for i, r in enumerate(results, 1):
        cited = [int(fid[1:]) - 1 for fid in r.finding["fact_ids"] if fid[1:].isdigit()]
        order = cited + [j for j in range(len(r.facts)) if j not in cited]
        terms = [r.facts[j]["statement"][:KEY_TERM_CHARS] for j in order if j < len(r.facts)][:KEY_TERMS]
        out.append(SummaryFinding(i, r.finding["rating"], DIMENSION_NAMES[r.dimension], r.finding["rationale"],
                                  r.finding["recommended_action"], terms))
    return out
